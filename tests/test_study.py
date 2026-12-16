import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import neural_study as study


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

    def test_work_chat(self):
        with patch.object(study.ai, "generate", return_value={"summary": "В четверг", "sources": [1]}):
            db = sqlite3.connect(self.radar.db_path)
            self.addCleanup(db.close)
            with db:
                db.execute("INSERT INTO messages VALUES(4,1,7,'Команда','Релиз','2026-03-10 09:00:00',"
                           "'В четверг запускаем новую версию.',NULL)")
            answer, refs = study.ask(self.radar, "Когда запускаем новую версию?", [])
            self.assertEqual(answer, "В четверг")
            self.assertEqual(refs[0][1], "Команда / Релиз")
