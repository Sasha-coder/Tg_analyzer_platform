import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from icalendar import Calendar
from core.database import Telegram_DB
from features.calendar import export
from features.calendar.panel import select
from features.folders.store import Folders
from features.radar.radar_service import RadarService
from features.settings import preferences
from main import RadarError, TG_Radar

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo.json"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.db"
        db = Telegram_DB(self.path)
        db.initialize()
        db.initialize()
        db.close()
        self.a = RadarService(1, self.path)
        self.b = RadarService(2, self.path)
        self.folders = Folders(SimpleNamespace(radar=lambda: self.a))
        self.a.import_file(DEMO)
        self.folder = self.folders.change("create", name=" Учёба ")
        self.selected = self.a.filtered(self.folder)

    def test_move_idempotent(self):
        for _ in range(2):
            self.folders.change("move", self.folder, chat=11)
        self.assertEqual(self.selected.totals()["messages"], 2)
        self.assertEqual(len(self.selected.senders()), 1)
        self.assertEqual(self.selected.day_summary()["total"], 1)
        self.assertEqual(len(self.selected.deadlines(True, True)), 2)
        self.assertEqual(self.selected.search("заявку"), [])
        self.assertEqual(self.selected.important(365, -10)[0]["place"], "Маркетинг")
        self.assertFalse(self.selected.unanswered())
        self.assertEqual(self.a.filtered(0).totals()["chats"], 2)
        self.folders.change("move", 0, chat=11)
        self.assertIsNone(self.selected.totals())

    def test_filter_before_limit(self):
        preferences.save(self.a, {"LIST_LIMIT": 1})
        self.folders.change("move", self.folder, chat=11)
        self.assertEqual(len(self.selected.search("а")), 1)
        self.assertTrue(self.selected.search("а")[0]["place"] == "Маркетинг")

    def test_non_destructive_delete(self):
        self.folders.change("move", self.folder, chat=11)
        self.folders.change("rename", self.folder, name="Курс")
        self.assertEqual(self.folders.snapshot()[0][self.folder], "Курс")
        self.folders.change("delete", self.folder)
        self.assertIsNone(self.selected.totals())
        self.assertEqual(self.a.filtered(0).totals()["messages"], 4)
        with self.assertRaises(RadarError):
            self.folders.change("move", self.folder, chat=11)

    def test_empty_and_duplicate_names(self):
        for name in (" ", "УЧЁБА", "Все чаты", "x" * 43):
            with self.assertRaises(RadarError):
                self.folders.change("create", name=name)

    def test_other_owner(self):
        self.b.import_file(DEMO)
        other = Folders(SimpleNamespace(radar=lambda: self.b))
        for action in ("delete", "rename", "move"):
            with self.assertRaises(RadarError):
                other.change(action, self.folder, name="Папка", chat=11)
        self.assertIsNone(self.b.filtered(self.folder).totals())
        self.assertEqual(other.snapshot()[0], {})
        with self.assertRaises(RadarError):
            self.folders.change("move", self.folder, chat=404)

    def test_concurrent_import(self):
        with ThreadPoolExecutor(4) as pool:
            result = list(pool.map(self.b.import_file, [DEMO] * 4))
        self.assertEqual(sum("новых сообщений: 4" in line for line in result), 1)
        self.assertEqual(len(self.b.deadlines(True, True)), 4)
        self.assertEqual(self.b.totals()["messages"], 4)

    def test_rollback_after_insert(self):
        with patch.object(TG_Radar, "score_messages", side_effect=ValueError):
            with self.assertRaises(RadarError):
                self.b.import_file(DEMO)
        self.assertIsNone(self.b.totals())

    def test_bad_json_and_author(self):
        bad = self.path.with_suffix(".json")
        data = json.loads(DEMO.read_text(encoding="utf-8"))
        data["chats"]["list"][0]["messages"][0]["from"] = ["wrong"]
        for text in ("{", json.dumps(data)):
            bad.write_text(text, encoding="utf-8")
            with self.assertRaises(RadarError):
                self.b.import_file(bad)
            self.assertIsNone(self.b.totals())

    def test_folder_is_read_only(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.selected.import_file(DEMO)

    def test_transactional_preferences(self):
        preferences.save(self.a, {"IMPORTANT_SCORE": 17})
        with patch.object(TG_Radar, "score_messages", side_effect=ValueError):
            with self.assertRaises(ValueError):
                preferences.save(self.a, {"IMPORTANT_SCORE": 2})
        self.assertEqual(self.a.options().IMPORTANT_SCORE, 17)
        self.assertEqual(self.b.options().IMPORTANT_SCORE, 5)
        for values in ({"DB_PATH": "other"}, {"KEYWORDS": {"[": 2}}, {"URGENT_DAYS": 10}, {"LIST_LIMIT": 0}):
            with self.assertRaises(RadarError):
                preferences.save(self.a, values)

    def test_setting_before_import(self):
        preferences.save(self.b, {"WATCH_CHATS": ["Маркет"], "DEFAULT_DEADLINE_HOUR": 7})
        self.b.import_file(DEMO)
        self.assertEqual(self.b.totals()["chats"], 1)
        self.assertEqual(self.a.totals()["chats"], 3)

    def test_assignment_and_calendar(self):
        rows = self.a.deadlines(True, True)
        item = select(rows, "deadline", "МАРКЕТИНГ")[0]
        self.assertEqual(item["date"], "2026-09-23 23:59")
        self.assertIn("Первое задание", self.a.message(item["message_ref"])["text"])
        week = select(rows, "deadline", period="next", today=date(2026, 12, 16))
        self.assertEqual(len(week), 1)
        self.assertEqual(len(select(rows, "event", day="2026-12-22")), 1)
        self.assertNotIn("Оргкомитет", export.summary(week))
        event = Calendar.from_ical(export.ical(week)).walk("VEVENT")[0]
        self.assertEqual(event.decoded("dtstart").hour, 13)
        self.assertNotIn("заявку", str(event))

    def test_download_once(self):
        server = FastAPI()
        export.install(server)
        url = export.issue(b"ok")
        with TestClient(server) as client:
            self.assertEqual(client.get(url).content, b"ok")
            self.assertEqual(client.get(url).status_code, 410)

    def test_slider_uses_final_event(self):
        from features.settings.view import slider
        result=[]
        _, control=slider("Баллы",11,-10,30,lambda e:result.append(e.control.value))
        control.on_change_end(SimpleNamespace(data="-1",control=control))
        self.assertEqual(result,[-1])
