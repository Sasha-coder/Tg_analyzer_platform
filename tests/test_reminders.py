import json
import sqlite3
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

from core.database import Telegram_DB
from main import RadarError
from features.radar.radar_service import RadarService


class ReminderTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "radar.db")
        self.export = str(Path(folder.name) / "sample.json")
        Path(self.export).write_text(json.dumps({
            "id": 101, "type": "private_supergroup", "name": "Учебная группа",
            "messages": [
                {"id": 11, "type": "message", "date": "2026-12-14T09:00:00",
                 "from": "Куратор", "from_id": "user77", "text": "Сдать ДЗ до 22.12.2026 18:00"},
                {"id": 12, "type": "message", "date": "2026-12-14T10:00:00",
                 "from": "Куратор", "from_id": "user77", "text": "Сдать ДЗ 23.12.2026 и 24.12.2026 в 12:00"},
            ],
        }), encoding="utf-8")
        clock = patch("features.radar.radar_service.datetime", wraps=datetime)
        self.now = clock.start().now
        self.addCleanup(clock.stop)
        self.now.return_value = datetime(2026, 12, 15, 9, 59, 45, 600000)
        notifications = patch("features.radar.radar_service.mac_notifications", spec=["schedule", "cancel"])
        self.mac = notifications.start()
        self.addCleanup(notifications.stop)
        with closing(Telegram_DB(self.path)) as db:
            db.initialize()
        self.radar = RadarService(1, self.path)
        self.radar.import_file(self.export)
        self.first, self.second, self.third = [item["id"] for item in self.radar.deadlines()]

    def test_exact_time_and_persistence_across_restart_and_import(self):
        saved = self.radar.set_reminder(self.first, "minute")
        self.assertEqual(saved, "2026-12-15 10:00:45")
        self.radar.import_file(self.export)
        with closing(Telegram_DB(self.path, 1)) as db:
            db.initialize()
            self.assertEqual(len(db.get_deadlines()[0]), 5)  # формат CLI
        reopened = RadarService(1, self.path)
        item, = reopened.reminders()
        self.assertFalse(item["due"])
        self.assertEqual(item["remind_at"], saved)
        self.assertEqual(item["place"], "Учебная группа")
        self.assertEqual(item["date"], "2026-12-22 18:00")
        self.assertEqual(reopened.message(item["message_ref"])["text"], item["text"])
        self.assertEqual(reopened.day_summary()["deadlines"][0]["remind_at"], saved)
        self.assertEqual(reopened.deadlines()[0]["message_ref"], item["message_ref"])
        self.now.return_value = datetime(2026, 12, 15, 10, 0, 45)
        self.assertTrue(reopened.reminders()[0]["due"])
        self.now.return_value = datetime(2026, 12, 26)
        self.assertTrue(reopened.reminders()[0]["due"])
        self.assertTrue(reopened.cancel_reminder(self.first, saved))
        self.assertEqual(reopened.reminders(), [])
        self.assertIsNone(reopened.deadlines(include_past=True)[0]["remind_at"])

    def test_presets_custom_order_and_stale_cancel(self):
        first = self.radar.set_reminder(self.first, "hour")
        self.assertEqual(first, "2026-12-22 17:00:00")
        new = self.radar.set_reminder(self.first, "day")
        self.assertEqual(new, "2026-12-21 18:00:00")
        self.assertFalse(self.radar.cancel_reminder(self.first, first))
        custom = self.radar.set_reminder(self.third, "custom", "19.12.2026 17:05")
        self.assertEqual(custom, "2026-12-19 17:05:00")
        self.assertEqual([item["id"] for item in self.radar.reminders()], [self.third, self.first])
        self.assertTrue(self.radar.cancel_reminder(self.first, new))
        self.assertFalse(self.radar.cancel_reminder(self.first, new))
        self.assertEqual(len(self.radar.deadlines()), 3)

    def test_invalid_time_does_not_replace_valid_setting(self):
        saved = self.radar.set_reminder(self.first, "hour")
        for value in ("", "15.12.2026 9:58", "16.12.2026 9:00", "31.11.2026 10:00",
                      "15.12.2026 09:00", "22.12.2026 18:00", "22.12.2026 18:01", "16.12.2026 00:01 "):
            with self.subTest(value=value), self.assertRaises(RadarError):
                self.radar.set_reminder(self.first, "custom", value)
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.first, "invalid")
        self.now.return_value = datetime(2026, 12, 22, 17, 59)
        for choice in ("minute", "hour", "day"):
            with self.subTest(choice=choice), self.assertRaises(RadarError):
                self.radar.set_reminder(self.first, choice)
        self.now.return_value = datetime(2026, 12, 22, 18, 30)
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.first, "minute")
        self.assertEqual(self.radar.reminders()[0]["remind_at"], saved)

    def test_same_chat_in_another_account_is_independent(self):
        saved = self.radar.set_reminder(self.first, "hour")
        other = RadarService(2, self.path)
        self.assertEqual(other.reminders(), [])
        other.import_file(self.export)
        self.assertEqual(other.reminders(), [])
        with self.assertRaises(RadarError):
            other.set_reminder(self.first, "day")
        self.assertFalse(other.cancel_reminder(self.first, saved))
        self.assertEqual(other.done(self.first), 0)
        self.assertEqual(self.radar.reminders()[0]["remind_at"], saved)

    def test_done_clears_all_dates_of_one_post_only(self):
        for ref in (self.first, self.second, self.third):
            self.radar.set_reminder(ref, "minute")
        self.assertEqual(self.radar.done(self.second), 2)
        self.assertEqual([item["id"] for item in self.radar.reminders()], [self.first])
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.third, "minute")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(remind_at) FROM deadlines WHERE is_done = 1").fetchone()[0], 0)

    def test_existing_web_archive_migrates_without_losing_marks(self):
        self.radar.done(self.first)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE old_deadlines AS SELECT id, message_ref, date, kind, raw, is_done FROM deadlines;
                DROP TABLE deadlines;
                ALTER TABLE old_deadlines RENAME TO deadlines;
            """)
        with closing(Telegram_DB(self.path)) as db:
            db.initialize()
            db.initialize()
        self.assertEqual([d["id"] for d in self.radar.deadlines()], [self.second, self.third])
        self.assertEqual(self.radar.reminders(), [])
        self.radar.set_reminder(self.second, "minute")
        self.assertEqual(self.radar.reminders()[0]["id"], self.second)

    def test_existing_local_reminder_stays_local_after_migration(self):
        when = self.radar.set_reminder(self.first, "hour")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE old_deadlines AS
                  SELECT id, message_ref, date, kind, raw, is_done, remind_at FROM deadlines;
                DROP TABLE deadlines;
                ALTER TABLE old_deadlines RENAME TO deadlines;
            """)
        with closing(Telegram_DB(self.path)) as db:
            db.initialize()
            db.initialize()
        item, = self.radar.reminders()
        self.assertEqual((item["remind_at"], item["mac_key"], item["mac_label"]), (when, None, ""))
        self.radar.cancel_reminder(self.first, when)
        self.mac.schedule.assert_not_called()
        self.mac.cancel.assert_not_called()

    def test_mac_reschedule_replaces_request_without_sending_chat_text(self):
        original = self.radar.set_reminder(self.first, "minute", mac=True)
        key = self.radar.reminders()[0]["mac_key"]
        self.assertEqual(UUID(hex=key).version, 4)
        self.mac.schedule.assert_called_once_with(
            key, datetime(2026, 12, 15, 10, 0, 45), datetime(2026, 12, 22, 18), "")
        self.radar = RadarService(1, self.path)
        changed = self.radar.set_reminder(self.first, "hour", mac=True, label="  Отчёт по аналитике  ")
        self.mac.schedule.assert_called_with(
            key, datetime(2026, 12, 22, 17), datetime(2026, 12, 22, 18), "Отчёт по аналитике")
        self.assertEqual(len(self.radar.reminders()), 1)
        for item in (self.radar.day_summary()["deadlines"][0], self.radar.deadlines()[0]):
            self.assertEqual((item["mac_key"], item["mac_label"]), (key, "Отчёт по аналитике"))
        self.assertFalse(self.radar.cancel_reminder(self.first, original))
        self.mac.cancel.assert_not_called()
        self.assertTrue(self.radar.cancel_reminder(self.first, changed))
        self.mac.cancel.assert_called_once_with([key])
        self.radar.set_reminder(self.first, "minute", mac=True)
        self.assertNotEqual(key, self.radar.reminders()[0]["mac_key"])

    def test_mac_label_limit_switch_to_local_and_unique_key_per_database(self):
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.first, "minute", mac=True, label="Я" * 81)
        self.mac.schedule.assert_not_called()
        self.radar.set_reminder(self.first, "minute", mac=True, label="Я" * 80)
        original = self.radar.reminders()[0]["mac_key"]
        another_path = str(Path(self.path).with_name("other.db"))
        with closing(Telegram_DB(another_path)) as db:
            db.initialize()
        other = RadarService(1, another_path)
        other.import_file(self.export)
        other.set_reminder(self.first, "minute", mac=True)
        self.assertNotEqual(original, other.reminders()[0]["mac_key"])
        self.radar.set_reminder(self.first, "hour", label="Скрыть подпись")
        self.mac.cancel.assert_called_once_with([original])
        item, = self.radar.reminders()
        self.assertEqual((item["mac_key"], item["mac_label"]), (None, ""))
        self.radar.done(self.first)
        self.assertEqual(self.mac.cancel.call_count, 1)

    def test_done_cancels_only_own_mac_requests_from_selected_message(self):
        for ref in (self.first, self.second, self.third):
            self.radar.set_reminder(ref, "minute", mac=True)
        keys = [item["mac_key"] for item in self.radar.reminders()]
        other = RadarService(2, self.path)
        other.import_file(self.export)
        other.set_reminder(other.deadlines()[1]["id"], "hour", mac=True)
        self.assertEqual(other.done(self.second), 0)
        self.assertFalse(other.cancel_reminder(self.first, self.radar.reminders()[0]["remind_at"]))
        self.mac.cancel.assert_not_called()
        self.assertEqual(self.radar.done(self.third), 2)
        self.mac.cancel.assert_called_once_with(keys[1:])
        self.assertEqual(self.radar.reminders()[0]["mac_key"], keys[0])
        self.assertEqual(len(other.reminders()), 1)

    def test_system_rejection_preserves_previous_reminder_and_completion_state(self):
        self.radar.set_reminder(self.second, "hour", mac=True, label="Отчёт")
        before = self.radar.reminders()
        self.mac.schedule.side_effect = RadarError("Не удалось запланировать")
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.first, "day", mac=True)
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.second, "minute", mac=True)
        self.assertEqual(self.radar.reminders(), before)
        self.mac.cancel.side_effect = RadarError("Не удалось отменить")
        with self.assertRaises(RadarError):
            self.radar.set_reminder(self.second, "minute")
        with self.assertRaises(RadarError):
            self.radar.cancel_reminder(self.second, before[0]["remind_at"])
        with self.assertRaises(RadarError):
            self.radar.done(self.third)
        self.assertEqual(self.radar.reminders(), before)
        self.assertEqual(len(self.radar.deadlines()), 3)
