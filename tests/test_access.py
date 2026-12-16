import io
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import config
import init_db
from core.app_db import Users
from core.database import Telegram_DB
from main import RadarError
from features.radar.radar_service import RadarService


class AccessTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.path = str(self.folder / "radar.db")
        self.users = Users(self.path)
        db = Telegram_DB(self.path)
        try:
            db.initialize()
        finally:
            db.close()
        self.alice, _ = self.users.register("alice", "password")
        self.bob, _ = self.users.register("bob", "password")
        self.alice_radar = RadarService(self.alice["id"], self.path)
        self.bob_radar = RadarService(self.bob["id"], self.path)
        settings = patch.multiple(config, MY_USER_ID=42, MY_USERNAME="@tg_test", MY_NAMES=[])
        settings.start()
        self.addCleanup(settings.stop)

    def export(self, filename, chat, entries):
        path = self.folder / filename
        path.write_text(json.dumps({
            "id": 100, "name": chat, "type": "private_supergroup",
            "messages": [
                {"id": message_id, "type": "message", "date": date, "from": sender,
                 "from_id": sender_id, "text": text}
                for message_id, date, sender, sender_id, text in entries
            ],
        }), encoding="utf-8")
        return str(path)

    def test_import_reads_and_writes_are_scoped_by_owner(self):
        alice_export = self.export("alice.json", "Alice chat", [
            (1, "2024-12-01T10:00:00", "Alice sender", "user77", "@tg_test Сдать ДЗ до 10.12?"),
        ])
        bob_text = r"Сдать ДЗ до 11.12. Файл x_y лежит в C:\ДЗ. Готово 50%"
        bob_export = self.export("bob.json", "Bob chat", [
            (1, "2024-12-01T10:00:00", "Bob sender", "user77", bob_text),
            (2, "2024-12-01T11:00:00", "Me", "user42", "Ответ в архиве Боба"),
        ])
        with ThreadPoolExecutor(max_workers=2) as pool:
            alice_result = pool.submit(self.alice_radar.import_file, alice_export)
            bob_result = pool.submit(self.bob_radar.import_file, bob_export)
            self.assertIn("Alice chat", alice_result.result())
            self.assertIn("Bob chat", bob_result.result())
            self.assertNotIn("Bob chat", alice_result.result())

        self.alice_radar.import_file(alice_export)
        self.assertEqual(self.alice_radar.totals()["messages"], 1)
        self.assertEqual(self.bob_radar.totals()["messages"], 2)
        alice_message = self.alice_radar.important(1)[0]
        self.assertIsNone(self.bob_radar.message(alice_message["id"]))
        self.assertEqual(self.bob_radar.search("@tg_test"), [])
        self.assertEqual(self.alice_radar.search("%"), [])
        for literal in ("%", "_", "\\"):
            self.assertEqual([result["text"] for result in self.bob_radar.search(literal)], [bob_text])
        self.assertEqual(self.bob_radar.day_summary()["places"][0]["place"], "Bob chat")
        self.assertEqual(self.alice_radar.senders()[0]["name"], "Alice sender")
        self.assertEqual(len(self.alice_radar.unanswered()), 1)
        self.assertEqual(self.bob_radar.unanswered(), [])
        self.assertTrue(self.alice_radar.stats()["png"].startswith("iVBOR"))
        self.assertTrue(self.bob_radar.stats(dark=True)["png"].startswith("iVBOR"))
        self.assertIsNone(RadarService(0, self.path).totals())

        deadline = self.alice_radar.deadlines(include_past=True)[0]
        self.assertEqual(self.bob_radar.done(deadline["id"]), 0)
        self.assertEqual(self.alice_radar.done(deadline["id"]), 1)
        self.assertEqual(self.alice_radar.deadlines(include_past=True), [])
        self.assertEqual(len(self.bob_radar.deadlines(include_past=True)), 1)

        bob_message = self.bob_radar.important(1)[0]
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE messages SET score = 999 WHERE id = ?", (bob_message["id"],))
        with patch("main.importlib.reload"):
            self.alice_radar.rescore()
        self.assertEqual(self.bob_radar.message(bob_message["id"])["score"], 999)
        self.assertEqual(self.alice_radar.deadlines(include_past=True), [])

    def test_malformed_import_rolls_back(self):
        malformed = self.export("bad.json", "Chat", [
            (1, "2024-12-01T10:00:00", "Sender", "user77", "Сдать ДЗ до 10.12"),
            (2, "invalid-date", "Sender", "user77", "Сдать ДЗ до 11.12"),
        ])
        with self.assertRaises(RadarError):
            self.alice_radar.import_file(malformed)
        self.assertIsNone(self.alice_radar.totals())

    def test_local_archive_transfer_and_reset(self):
        source = self.export("cli.json", "CLI chat", [
            (1, "2024-12-01T10:00:00", "Sender", "user77", "Сдать ДЗ до 10.12"),
        ])
        cli = RadarService(0, self.path)
        cli.import_file(source)
        deadline = cli.deadlines(include_past=True)[0]
        cli.done(deadline["id"])
        with patch.object(config, "DB_PATH", self.path), redirect_stdout(io.StringIO()):
            with patch("sys.argv", ["init_db.py", "--assign-to", "alice"]):
                self.assertEqual(init_db.main(), 0)
                self.assertIsNone(cli.totals())
                self.assertEqual(self.alice_radar.totals()["messages"], 1)
                self.assertEqual(self.alice_radar.deadlines(include_past=True), [])
                cli.import_file(source)
                self.assertEqual(init_db.main(), 1)
                self.assertEqual(cli.totals()["messages"], 1)
            with patch("sys.argv", ["init_db.py", "--reset-cli"]), patch("builtins.input", return_value="y"):
                self.assertEqual(init_db.main(), 0)
        self.assertIsNone(cli.totals())
        self.assertEqual(self.alice_radar.totals()["messages"], 1)
        self.assertIsNone(self.bob_radar.totals())

    def test_sessions_require_a_token_and_can_be_revoked(self):
        token = self.users.create_session(self.alice)
        second_token = self.users.create_session(self.alice)
        bob_token = self.users.create_session(self.bob)
        self.assertIsNone(self.users.get_session(self.alice["id"]))
        self.assertEqual(self.users.get_session(token)["id"], self.alice["id"])
        self.assertEqual(self.users.change_password(self.users.get_session(token), token, "password", "new-pass"), "")
        self.assertIsNone(self.users.get_session(second_token))
        self.assertIsNotNone(self.users.get_session(bob_token))
        self.assertIsNotNone(self.users.get_session(token))
        self.assertIsNone(self.users.create_session(self.alice))
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("UPDATE sessions SET expires_at = 0 WHERE user_id = ?", (self.bob["id"],))
        self.assertIsNone(self.users.get_session(bob_token))
        self.users.revoke_session(token)
        self.assertIsNone(self.users.get_session(token))

    def test_legacy_migration_preserves_ids_and_marks_without_granting_access(self):
        path = str(self.folder / "legacy.db")
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id INTEGER, chat_name TEXT, chat_type TEXT,
                    topic TEXT, message_id INTEGER, sender TEXT, sender_id TEXT, date TEXT, text TEXT,
                    reply_to INTEGER, media TEXT, is_mine INTEGER DEFAULT 0, is_admin INTEGER DEFAULT 0,
                    is_pinned INTEGER DEFAULT 0, score INTEGER, reasons TEXT, is_question INTEGER DEFAULT 0,
                    answered INTEGER DEFAULT 0, UNIQUE (chat_id, message_id)
                );
                CREATE TABLE deadlines (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, message_ref INTEGER REFERENCES messages(id),
                    date TEXT, kind TEXT, raw TEXT, is_done INTEGER DEFAULT 0, UNIQUE (message_ref, date)
                );
                INSERT INTO messages (id, chat_id, message_id, date, text, score)
                VALUES (9, 100, 1, '2024-12-01 10:00:00', 'Legacy message', 7);
                INSERT INTO deadlines (id, message_ref, date, kind, is_done)
                VALUES (12, 9, '2024-12-05 23:59', 'deadline', 1);
            """)
        db = Telegram_DB(path)
        try:
            db.initialize()
            db.initialize()
            self.assertEqual(db.get_message(9)["text"], "Legacy message")
            self.assertEqual(db.conn.execute("SELECT id, is_done FROM deadlines").fetchone()[:], (12, 1))
            self.assertEqual(db.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        finally:
            db.close()
        self.assertIsNone(RadarService(self.alice["id"], path).message(9))


if __name__ == "__main__":
    unittest.main()
