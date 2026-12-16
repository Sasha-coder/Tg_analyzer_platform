import base64
import io
import json
import logging
import sqlite3
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from core import config
from features.insights import telegram_report
from core.database import Telegram_DB
from features.radar.radar_service import RadarService
from features.insights.telegram_report import TelegramError


def export(path: Path):
    messages = []
    for day in range(1, 11):                      # 1..10 декабря; 10-го — 6 сообщений, в остальные дни по 2
        for n in range(6 if day == 10 else 2):
            messages.append({"id": day * 100 + n, "type": "message", "date": f"2026-12-{day:02d}T{9 + n}:00:00",
                             "from": "Куратор" if n % 2 else "Студент", "from_id": f"user{n % 2}",
                             "text": "Сдать ДЗ до 22.12.2026" if n == 0 else "обычное сообщение"})
    path.write_text(json.dumps({"id": 1, "type": "private_supergroup", "name": "Учебная группа",
                                "messages": messages}), encoding="utf-8")


class VizReportTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = str(self.folder / "radar.db")
        with closing(Telegram_DB(self.path)) as db:
            db.initialize()
        export(self.folder / "chat.json")
        self.service = RadarService(1, self.path)
        self.service.import_file(str(self.folder / "chat.json"))
        logger = logging.getLogger("tg_radar.report")
        self.enterContext(patch.object(logger, "handlers", []))
        self.enterContext(patch.object(logger, "propagate", False))
        self.addCleanup(logger.setLevel, logger.level)
        self.addCleanup(self.close_log, logger)
        for target, value in (("REPORT_LOG_DIR", str(self.folder / "logs")), ("TELEGRAM_BOT_TOKEN", "123:SECRET"),
                              ("TELEGRAM_CHAT_ID", "-100500")):
            patcher = patch.object(config, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def close_log(logger):
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()

    def test_period_changes_numbers_and_images(self):
        week = self.service.stats(days=7)
        all_time = self.service.stats(days=30)
        self.assertEqual(week["kpi"]["total"], 6 + 6 * 2)        # 10.12 + 4..9 декабря
        self.assertEqual(all_time["kpi"]["total"], 6 + 9 * 2)
        self.assertEqual(week["kpi"]["peak_day"], {"day": "2026-12-10", "count": 6})
        self.assertEqual(week["benchmark"]["count"], 6)
        self.assertEqual(set(week["charts"]), {"days", "places", "senders", "hours"})
        for data in (week["png"], *week["charts"].values()):
            self.assertTrue(base64.b64decode(data).startswith(b"\x89PNG"))

    def test_dark_theme_renders(self):
        self.assertTrue(self.service.stats(dark=True, days=7)["png"])

    def test_missing_sender_does_not_break_charts(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE messages SET sender=NULL, chat_name=NULL")
        stats = self.service.stats(days=7)
        self.assertEqual(stats["kpi"]["top_sender"]["name"], config.UNKNOWN_SENDER)
        self.assertEqual(stats["kpi"]["top_place"]["name"], config.UNKNOWN_CHAT)
        self.assertTrue(stats["charts"]["senders"])

    def test_slow_load_cannot_overwrite_new_period(self):
        from features.insights.viz_view import VizView
        account = SimpleNamespace(radar=lambda: self.service)
        view = VizView(SimpleNamespace(theme_mode=None), account)
        view.active = True
        view.days = 30

        def delayed(*, days, dark):
            self.assertTrue(view.send_button.disabled)
            if days == 30:
                view.pick_period(7)
            return {"days": days}

        with patch.object(view, "update"), patch.object(self.service, "stats", delayed), \
                patch.object(view, "render_stats", side_effect=lambda stats: [stats["days"]]):
            view.load()
        self.assertEqual(view.stats["days"], 7)
        self.assertEqual(view.result.controls, [7])
        self.assertFalse(view.spinner.visible)
        self.assertFalse(view.send_button.disabled)

    def test_empty_account_has_no_stats(self):
        self.assertIsNone(RadarService(99, self.path).stats(days=7))

    def test_send_once_and_repeat_is_duplicate(self):
        calls = []
        sender = lambda png, caption: calls.append(caption) or 4242
        first = self.service.send_report(7, sender)
        second = self.service.send_report(7, sender)
        self.assertEqual((first["status"], first["message_id"]), ("sent", 4242))
        self.assertEqual((second["status"], second["message_id"]), ("duplicate", 4242))
        self.assertEqual(len(calls), 1)
        self.assertIn("Пик: 10.12", calls[0])
        self.assertEqual(self.service.send_report(14, sender)["status"], "sent")   # другой период — другой отчёт
        self.assertEqual(len(self.service.report_history()), 2)

    def test_failure_is_logged_then_retry_succeeds(self):
        def broken(png, caption):
            raise TelegramError("Неверный токен бота (401). Проверьте TG_BOT_TOKEN.")
        failed = self.service.send_report(7, broken)
        self.assertEqual(failed["status"], "failed")
        self.assertIn("401", failed["error"])
        retry = self.service.send_report(7, lambda png, caption: 7)
        self.assertEqual((retry["status"], retry["attempts"]), ("sent", 2))
        row = self.service.report_history()[0]
        self.assertEqual((row["status"], row["error"], row["telegram_message_id"]), ("sent", None, 7))
        log = (self.folder / "logs" / "telegram_reports.log").read_text(encoding="utf-8")
        self.assertIn("status=failed", log)
        self.assertIn("status=sent", log)

    def test_stuck_sending_can_be_retaken_but_fresh_cannot(self):
        key = "2026-12-10:7d"
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute(telegram_report.DDL)
            conn.execute("INSERT INTO report_log (owner_id, report_key, status, attempts, created_at, updated_at) "
                         "VALUES (1, ?, 'sending', 1, '2026-12-10 10:00:00', '2999-01-01 00:00:00')", (key,))
            conn.commit()
        busy = telegram_report.deliver(self.path, 1, key, b"x", "c", lambda p, c: 1)
        self.assertEqual(busy["status"], "busy")
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("UPDATE report_log SET updated_at = '2000-01-01 00:00:00'")
            conn.commit()
        self.assertEqual(telegram_report.deliver(self.path, 1, key, b"x", "c", lambda p, c: 1)["status"], "sent")

    def test_accounts_do_not_share_reports(self):
        self.service.send_report(7, lambda p, c: 1)
        self.assertEqual(RadarService(2, self.path).report_history(), [])

    def test_not_configured(self):
        with patch.object(config, "TELEGRAM_BOT_TOKEN", ""):
            result = self.service.send_report(7)
        self.assertEqual(result["status"], "failed")
        self.assertIn("TG_BOT_TOKEN", result["error"])

    def test_incomplete_response_does_not_leave_report_busy(self):
        with patch.object(telegram_report, "_call", return_value={}):
            failed = telegram_report.deliver(self.path, 1, "key", b"x", "caption")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(self.service.report_history()[0]["status"], "failed")
        retry = telegram_report.deliver(self.path, 1, "key", b"x", "caption", lambda p, c: 10)
        self.assertEqual(retry["status"], "sent")


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def http_error(code, body):
    return urllib.error.HTTPError("https://api.telegram.org/x", code, "err", {}, io.BytesIO(json.dumps(body).encode()))


class ApiTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(config, "TELEGRAM_BOT_TOKEN", "123:SECRET")
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = patch("features.insights.telegram_report.time.sleep")
        self.sleep = sleep.start()
        self.addCleanup(sleep.stop)

    def call(self, *outcomes):
        queue = list(outcomes)

        def opener(request, timeout):
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return FakeResponse(json.dumps(item).encode())
        return telegram_report._call("sendPhoto", b"", "text/plain", opener=opener)

    def test_success(self):
        self.assertEqual(self.call({"ok": True, "result": {"message_id": 5}})["message_id"], 5)

    def test_401_is_not_retried(self):
        with self.assertRaises(TelegramError) as caught:
            self.call(http_error(401, {"ok": False, "description": "Unauthorized"}))
        self.assertIn("401", str(caught.exception))
        self.sleep.assert_not_called()

    def test_bad_payload_is_a_safe_error(self):
        for value in (None, [], {"ok": True}, {"ok": False, "description": "123:SECRET"},
                      http_error(400, []), ValueError("123:SECRET")):
            with self.subTest(value=value), self.assertRaises(TelegramError) as caught:
                self.call(value)
            self.assertNotIn("SECRET", str(caught.exception))

    def test_bad_retry_delay(self):
        error = http_error(429, {"parameters": {"retry_after": "unknown"}})
        result = self.call(error, {"ok": True, "result": {"message_id": 13}})
        self.assertEqual(result["message_id"], 13)
        self.sleep.assert_called_once_with(1)

    def test_chat_not_found(self):
        with self.assertRaises(TelegramError) as caught:
            self.call(http_error(400, {"ok": False, "description": "Bad Request: chat not found"}))
        self.assertIn("TG_REPORT_CHAT_ID", str(caught.exception))

    def test_429_then_success(self):
        result = self.call(http_error(429, {"ok": False, "description": "Too Many Requests",
                                            "parameters": {"retry_after": 2}}),
                           {"ok": True, "result": {"message_id": 9}})
        self.assertEqual(result["message_id"], 9)
        self.sleep.assert_called_once_with(2)

    def test_network_down_after_retries_and_token_hidden(self):
        error = urllib.error.URLError("cannot reach https://api.telegram.org/bot123:SECRET/sendPhoto")
        with self.assertRaises(TelegramError) as caught:
            self.call(error, error, error)
        self.assertNotIn("SECRET", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
