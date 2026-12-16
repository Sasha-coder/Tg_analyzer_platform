import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import config
from core.database import Telegram_DB
from main import RadarError, TG_Radar
from features.radar.tg_import import Telegram_Export_Parser


def message(message_id, date, sender, sender_id, text):
    return {"id": message_id, "type": "message", "date": date, "from": sender, "from_id": sender_id, "text": text}


FULL_EXPORT = {
    "about": "Here is the data you requested.",
    "personal_information": {"user_id": 555, "first_name": "Иван", "username": "@ivan_test"},
    "contacts": {"about": "", "list": []},
    "chats": {"about": "", "list": [
        {"type": "saved_messages", "id": 555,
         "messages": [message(1, "2026-12-01T10:00:00", "Иван", "user555", "заметка себе")]},
        {"name": "Пётр", "type": "personal_chat", "id": 777, "messages": [
            message(10, "2026-12-10T10:00:00", "Пётр", "user777", "Иван, скинешь отчёт до 20.12?"),
            message(11, "2026-12-10T10:05:00", "Иван", "user555",
                    [{"type": "plain", "text": "Да, "}, {"type": "bold", "text": "скину"}]),
        ]},
        {"name": None, "type": "personal_chat", "id": 778,
         "messages": [message(1, "2026-12-11T09:00:00", None, "user778", "привет")]},
        {"name": "SomeBot", "type": "bot_chat", "id": 999,
         "messages": [message(1, "2026-12-11T09:00:00", "SomeBot", "user999", "Ваш код 1234")]},
        {"name": "Пустой чат", "type": "private_group", "id": 1234},
        {"name": "Учёба", "type": "private_supergroup", "id": 4000,
         "messages": [message(5, "2026-12-12T12:00:00", "Староста", "user1", "Сдать ДЗ до 18.12")]},
    ]},
    "left_chats": {"about": "", "list": [
        {"name": "Старая группа", "type": "private_supergroup", "id": 4242,
         "messages": [message(1, "2026-11-01T09:00:00", "Кто-то", "user2", "дедлайн 25.11")]},
    ]},
}


class FullExportTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.db_path = str(self.folder / "radar.db")
        db = Telegram_DB(self.db_path, owner_id=1)
        try:
            db.initialize()
        finally:
            db.close()
        # MY_USER_ID в config.py принадлежит другому человеку — полный экспорт должен брать id из файла
        settings = patch.multiple(config, MY_USER_ID=42, WATCH_CHATS=[], WATCH_ALL_PERSONAL=True)
        settings.start()
        self.addCleanup(settings.stop)

    def write(self, name, data):
        path = self.folder / name
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def radar(self):
        radar = TG_Radar(1, self.db_path)
        self.addCleanup(radar.db.close)
        return radar

    def test_parser_picks_chats_and_owner_from_full_export(self):
        parser = Telegram_Export_Parser(config.MY_USER_ID)
        chats = parser.parse(self.write("result.json", FULL_EXPORT))
        names = [name for _, name, _, _ in chats]
        self.assertEqual(parser.kind, "full")
        self.assertEqual(names, ["Пётр", config.DELETED_ACCOUNT, "Учёба", "Старая группа"])
        self.assertEqual(set(parser.skipped), {"Избранное", "Пустой чат", "SomeBot"})
        self.assertEqual(parser.my_id, "user555")
        peter = chats[0][2]
        self.assertEqual([m["is_mine"] for m in peter], [0, 1])
        self.assertEqual(peter[1]["text"], "Да, скину")

    def test_full_export_import_and_reimport(self):
        radar = self.radar()
        path = self.write("result.json", FULL_EXPORT)
        log = radar.import_file(path)
        self.assertIn("Полный экспорт аккаунта: чатов для анализа 4", log)
        self.assertNotIn("MY_USER_ID", log)
        count = radar.db.conn.execute("SELECT COUNT(*) FROM messages WHERE owner_id = 1").fetchone()[0]
        mine = radar.db.conn.execute("SELECT COUNT(*) FROM messages WHERE is_mine = 1").fetchone()[0]
        self.assertEqual((count, mine), (5, 1))
        self.assertIn("новых: 0", radar.import_file(path))

    def test_single_chat_after_full_export_has_no_duplicates(self):
        radar = self.radar()
        radar.import_file(self.write("full.json", FULL_EXPORT))
        study = FULL_EXPORT["chats"]["list"][5]
        log = radar.import_file(self.write("chat.json", study))
        self.assertIn("новых: 0", log)

    def test_reject_incomplete_single_chat(self):
        radar = self.radar()
        chat = FULL_EXPORT["chats"]["list"][5]
        msg = chat["messages"][0]
        for invalid in [dict(chat, messages=[]), dict(chat, messages=[{"type": "service", "id": 2}]),
                        dict(chat, id=None), dict(chat, messages=[dict(msg, id=None)]),
                        dict(chat, messages=[dict(msg, date="2026-1-2T10:00:00")])]:
            with self.subTest(chat=invalid), self.assertRaises(RadarError):
                radar.import_file(self.write("chat.json", invalid))
        self.assertEqual(radar.db.conn.execute("SELECT count(*) FROM messages").fetchone()[0], 0)

    def test_unpadded_hour_sorts_before_ten(self):
        radar = self.radar()
        chat = dict(FULL_EXPORT["chats"]["list"][5], messages=[
            message(1, "2026-12-10T9:00:00", "А", "user1", "Утро"),
            message(2, "2026-12-10T10:00:00", "Б", "user2", "Ответ"),
        ])
        radar.import_file(self.write("chat.json", chat))
        times = radar.db.conn.execute("SELECT date FROM messages ORDER BY date")
        self.assertEqual([row[0] for row in times], ["2026-12-10 09:00:00", "2026-12-10 10:00:00"])

    def test_out_of_range_date_is_an_input_error(self):
        radar = self.radar()
        with self.assertRaises(ValueError):
            radar.parse_day("01.01.99999999999", "2026-12-01")

    def test_errors_are_explained(self):
        radar = self.radar()
        with self.assertRaisesRegex(RadarError, "Это не экспорт Telegram"):
            radar.import_file(self.write("other.json", {"foo": 1}))
        empty = {"personal_information": {"user_id": 555}, "chats": {"list": [{"type": "saved_messages", "id": 555}]}}
        with self.assertRaisesRegex(RadarError, "В полном экспорте нет чатов с сообщениями"):
            radar.import_file(self.write("empty.json", empty))


if __name__ == "__main__":
    unittest.main()
