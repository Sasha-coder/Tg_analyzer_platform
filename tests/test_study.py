import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from features.ai import neural_study as study


class StudyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.radar = SimpleNamespace(db_path=str(Path(tmp.name) / "study.db"), owner_id=1)
        self.other = SimpleNamespace(db_path=self.radar.db_path, owner_id=2)
        db = sqlite3.connect(self.radar.db_path)
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, owner_id, chat_id, chat_name, topic, date, text, chat_type)")
            db.executemany("INSERT INTO messages VALUES(?,?,?,'Курс',?,?,?,NULL)", [
                (1, 1, 5, "Экономика", "2026-01-21 12:00:00", "Экзамен пройдёт устно. Нужен доклад."),
                (2, 1, 6, "Python", "2026-02-02 18:00:00", "Завтра сдаём код проекта."),
                (3, 2, 5, "Экономика", "2026-03-05 13:15:00", "Чужой экзамен"),
            ])
            for name in ("sender", "message_id", "reply_to", "is_mine"):
                db.execute(f"ALTER TABLE messages ADD COLUMN {name}")
        self.db = db

    @patch.object(study.ai, "generate")
    def test_chat_sources(self, model):
        model.return_value = {"summary": "Устно", "sources": [1, 1, 8, True, 0]}
        answer, refs = study.ask(self.radar, "Как пройдёт экзамен?", [])
        self.assertEqual(answer, "Устно")
        self.assertEqual(len(refs), 1)
        self.assertIn("устно", refs[0][-1])
        self.assertNotIn("Чужой", str(model.call_args))
        model.return_value = {"summary": "Вымысел", "sources": [233]}
        answer, refs = study.ask(self.radar, "Когда?", [("Экзамен?", "Устно")])
        self.assertFalse(refs)
        self.assertNotIn("Вымысел", answer)
        self.assertEqual(model.call_args.args[1]["history"][0][0], "Экзамен?")

    @patch.object(study.ai, "generate")
    def test_task_help_and_plan(self, model):
        rows = study.ai.batches(self.radar, "21.01.2026", "")[0][1]
        issue, = study.ai.save_tasks(self.radar, rows, [{"source": 1, "title": "Сделать доклад"}])
        model.return_value = {"summary": "План", "steps": ["Подготовить", "Проверить"]}
        steps = study.task_help(self.radar, issue, "steps")
        self.assertEqual(study.plans(self.radar), {})
        study.create_plan(self.radar, issue, steps)
        study.tick(self.radar, issue, 0, True)
        study.create_plan(self.radar, issue, ["Другая версия"])
        self.assertEqual(study.plans(self.radar)[issue], [("Подготовить", True), ("Проверить", False)])
        self.assertFalse(study.plans(self.other))
        with self.assertRaises(study.ai.AnalysisError):
            study.task_help(self.other, issue, "explain")
        model.return_value = {"summary": "Подготовить доклад"}
        self.assertEqual(study.task_help(self.radar, issue, "explain"), "Подготовить доклад")
        self.assertEqual(set(study.ACTIONS), {"explain", "steps"})
        self.assertTrue(all(call.kwargs["radar"] is self.radar for call in model.call_args_list))

    def test_same_text_on_different_dates_keeps_both_sources(self):
        with self.db:
            self.db.execute("""INSERT INTO messages(owner_id,chat_id,chat_name,topic,date,text)
                               SELECT owner_id,chat_id,chat_name,topic,'2026-02-14 08:00:00',text
                               FROM messages WHERE id=1""")
        rows = study.search(self.radar, "Когда упоминали экзамен?")
        self.assertEqual([r[0][:10] for r in rows], ["2026-02-14", "2026-01-21"])

    def test_work_chat(self):
        with patch.object(study.ai, "generate", return_value={"summary": "В четверг", "sources": [1]}):
            db = sqlite3.connect(self.radar.db_path)
            self.addCleanup(db.close)
            with db:
                db.execute("INSERT INTO messages(id,owner_id,chat_id,chat_name,topic,date,text) "
                           "VALUES(4,1,7,'Команда','Релиз','2026-03-10 09:00:00',"
                           "'В четверг запускаем новую версию.')")
            answer, refs = study.ask(self.radar, "Когда запускаем новую версию?", [])
            self.assertEqual(answer, "В четверг")
            self.assertEqual(refs[0][1], "Команда / Релиз")

    def test_find_by_sender_date_alias_and_reply(self):
        with self.db:
            self.db.executemany("""INSERT INTO messages(owner_id,chat_id,chat_name,topic,
                    sender,date,text,message_id,reply_to) VALUES(1,7,'Команда',?,?,?,?,?,?)""", [
                ("План", "Марина", "2026-03-10 18:00:00", "Кто займётся закупкой?", 101, None),
                ("План", "Олег", "2026-03-12 08:00:00", "Беру на себя.", 102, 101),
                ("Иное", "Дима", "2026-03-15 08:00:00", "Лишний ответ", 103, 101),
                ("Проект", "Олег", "2026-03-16 08:00:00", "Запускаем в пятницу.", 104, None),
                ("Контакты", "Лена", "2026-03-17 08:00:00", "Созвонимся во вторник.", 105, None),
                ("Курс", "Анна", "2026-03-18 08:00:00", "Домашнее задание в файле.", 106, None),
            ])
        for question, expected in [
                ("Что написала Марина?", "Кто займётся закупкой?"),
                ("Что обсуждали 10 марта?", "Кто займётся закупкой?"),
                ("Что было 12.03.2026?", "Беру на себя."),
                ("Когда релиз?", "Запускаем в пятницу."),
                ("Когда встреча?", "Созвонимся во вторник."),
                ("Какое ДЗ?", "Домашнее задание в файле.")]:
            with self.subTest(question=question):
                self.assertEqual(study.search(self.radar, question)[0][-1], expected)
        rows = study.search(self.radar, "Кто взял на себя закупку?")
        self.assertIn("Беру на себя.", [r[-1] for r in rows[:2]])
        self.assertNotIn("Лишний ответ", str(rows))

    @patch.object(study.ai, "generate")
    def test_expand_empty_search(self, model):
        model.side_effect = [{"summary": "Материалы", "keywords": ["доклад"]},
                             {"summary": "Нужен доклад", "sources": ["1"]}]
        answer, refs = study.ask(self.radar, "Как подготовиться к выступлению?", [])
        self.assertEqual(answer, "Нужен доклад")
        self.assertTrue(all(call.kwargs["radar"] is self.radar for call in model.call_args_list))
        self.assertIn("доклад", refs[0][-1])
        self.assertNotIn("Чужой", str(model.call_args_list))

    @patch.object(study.ai, "generate")
    def test_retry_uses_additional_evidence(self, model):
        model.side_effect = [{"summary": "Неясно", "sources": [], "keywords": ["проект"]},
                             {"summary": "Нужен код", "sources": ["1", 1, 200]}]
        answer, refs = study.ask(self.radar, "Что нужно подготовить кроме доклада?", [])
        self.assertEqual(answer, "Нужен код")
        self.assertEqual(len(refs), 1)
        self.assertIn("код проекта", refs[0][-1])
