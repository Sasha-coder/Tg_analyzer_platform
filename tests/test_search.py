import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.database import Telegram_DB
from features.folders.store import Folders
from features.radar.radar_service import RadarService
from features.radar.radar_view import RadarView
from features.search.panel import SearchPanel, excerpt, highlight
from features.search.query import Search
from features.settings import preferences
from main import RadarError

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo.json"


class SearchIntegration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "data.db"
        db = Telegram_DB(path)
        db.initialize()
        db.close()
        self.service = RadarService(1, path)
        self.other = RadarService(2, path)
        self.service.import_file(DEMO)
        self.account = SimpleNamespace(radar=lambda: self.service)
        self.folders = Folders(self.account)

    def find(self, text="", **filters):
        return self.service.find_posts(Search(text, **filters))

    def test_owner_and_literal_symbols(self):
        self.assertEqual(self.other.find_posts(Search()), [])
        for text in ("%", "_", "\\", "' OR 1=1 --"):
            self.assertEqual(self.find(text), [])
        self.other.import_file(DEMO)
        self.assertEqual(len(self.find()), 4)
        self.assertEqual(self.other.find_posts(Search("#1")), [])

    def test_chat_topic_and_post_words(self):
        with self.service.radar() as r, r.db.transaction():
            r.db.conn.execute(
                "UPDATE messages SET topic='Маркетинговый анализ',chat_name='Курс',text='Домашнее задание' WHERE id=1"
            )
        rows = self.find("ДЗ маркетингового анализа")
        self.assertEqual([r["id"] for r in rows], [1])
        self.assertEqual(self.find("КУРС куратор домашнее")[0]["id"], 1)
        self.assertEqual(self.find("задание, курс")[0]["id"], 1)

    def test_dates_and_post_id(self):
        self.assertEqual(len(self.find("23.09")), 1)
        self.assertEqual(len(self.find("23.09.2026")), 1)
        self.assertEqual(len(self.find("16.12")), 3)
        self.assertEqual(self.find("#1")[0]["deadline"], "2026-09-23 23:59")
        self.assertEqual(len(self.find("23.09", end="15.09.2026", start="15.09.2026")), 1)
        self.assertEqual(self.find("23.09", start="16.09.2026"), [])

    def test_invalid_dates_and_sort(self):
        for q in (
            Search("31.02"),
            Search(start="31.09.2026"),
            Search(start="2026-12-16", end="2026-09-30"),
            Search(order="DROP TABLE"),
            Search(kind="bad"),
            Search("#" + "1" * 30),
            Search(page=-1),
            Search("а " * 17),
        ):
            with self.subTest(q=q), self.assertRaises(RadarError):
                self.service.find_posts(q)
        self.assertEqual(self.service.totals()["messages"], 4)

    def test_folder_is_applied_before_query_and_page(self):
        f = self.folders.change("create", name="Курс")
        scoped = self.service.filtered(f)
        self.assertEqual(scoped.find_posts(Search()), [])
        self.folders.change("move", f, chat=11)
        self.assertEqual(scoped.find_posts(Search(chat=13)), [])
        self.assertEqual(scoped.find_posts(Search("встреча"))[0]["total"], 1)
        self.assertEqual(len(self.service.filtered(0).find_posts(Search())), 2)
        preferences.save(self.service, {"LIST_LIMIT": 1})
        self.assertEqual(scoped.find_posts(Search(kind="deadline"))[0]["id"], 1)
        self.folders.change("delete", f)
        self.assertEqual(scoped.find_posts(Search()), [])

    def test_filter_only_and_author(self):
        self.assertEqual(len(self.find(kind="event")), 2)
        self.assertEqual(len(self.find(kind="deadline")), 2)
        self.assertEqual(len(self.find(kind="question")), 0)
        self.assertEqual(len(self.find(author="КУРАТ", chat=11, kind="event")), 1)
        self.assertEqual(self.find("встреча", kind="deadline"), [])

    def test_important_tab_and_settings(self):
        preferences.save(self.service, {"IMPORTANT_SCORE": -10})
        self.assertEqual(len(self.find(important=True)), 4)
        self.assertEqual(len(self.service.important(365, with_deadline=True)), 2)
        self.assertEqual(len(self.service.important(365, with_deadline=False)), 4)
        preferences.save(self.service, {"IMPORTANT_SCORE": 30})
        self.assertEqual(self.find(important=True), [])

    def test_pagination_and_same_timestamp(self):
        preferences.save(self.service, {"LIST_LIMIT": 1})
        rows = [self.find(page=i)[0] for i in range(4)]
        self.assertEqual(len({r["id"] for r in rows}), 4)
        self.assertEqual([r["total"] for r in rows], [4] * 4)
        self.assertEqual(self.find(page=4), [])
        self.assertEqual(self.find(order="old")[0]["id"], rows[-1]["id"])
        self.assertEqual(self.find(order="score")[0]["score"], max(r["score"] for r in rows))

    def test_first_assignment_and_changes(self):
        with self.service.radar() as r, r.db.transaction():
            r.db.conn.execute(
                "UPDATE messages SET date='2026-09-01 12:00:00',text='Задание перенесено' WHERE id=2"
            )
        self.assertEqual(self.find("первое задание")[0]["id"], 1)
        self.assertEqual(self.find("первое задание", order="old")[0]["id"], 2)
        self.assertEqual(self.find(kind="change")[0]["id"], 2)

    def test_many_dates_one_post_and_completed(self):
        with self.service.radar() as r, r.db.transaction():
            r.db.conn.execute(
                "INSERT INTO deadlines(message_ref,date,kind,raw) VALUES(1,'2026-09-24 23:59','deadline','24.09')"
            )
        hits = self.find("#1", kind="deadline")
        self.assertEqual(len(hits), 1)
        self.assertEqual(len(self.service.message(1)["deadlines"]), 2)
        self.service.done(self.service.deadlines(True, True)[0]["id"])
        self.assertEqual(self.find("#1")[0]["open_dates"], 0)
        self.assertFalse(any(x["message_ref"] == 1 for x in self.service.deadlines(True, True)))

    def test_all_remaining_tabs_build(self):
        view = RadarView(SimpleNamespace(route="/dashboard/radar", width=1220), self.account)
        self.assertNotIn("Поиск", view.TABS)
        self.assertEqual(len(view.TABS), 6)
        with patch("features.radar.radar_view.error_state", side_effect=AssertionError):
            for i in range(6):
                with self.subTest(i=i):
                    self.assertIsNotNone(view.build_tab(i))

    def test_excerpt_and_literal_highlight(self):
        text = excerpt("я " * 200 + "переНос на 14 мая", "перенос")
        self.assertIn("переНос", text)
        self.assertLess(len(text), 180)
        self.assertTrue(highlight("[a]", "[a]").spans)

    def test_stale_search_does_not_update_newer_query(self):
        panel = SearchPanel.__new__(SearchPanel)
        panel.version = 2
        panel.view = Mock()
        panel.layer = Mock()
        asyncio.run(panel.load(1, Search("old"), None, 0))
        panel.view.account.radar.assert_not_called()
        panel.layer.update.assert_not_called()
