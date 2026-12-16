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
        with self.assertRaises(study.ai.AnalysisError):
            study.task_help(self.radar, issue, "review", "  ")
        with self.assertRaises(study.ai.AnalysisError):
            study.task_help(self.radar, issue, "review", "Доклад")
        model.return_value = {"summary": "Есть текст", "gaps": "Нет вывода", "advice": "Добавить вывод"}
        self.assertIn("Добавить вывод", study.task_help(self.radar, issue, "review", "Доклад"))
        self.assertEqual(model.call_args.args[1]["draft"], "Доклад")
        study.task_help(self.radar, issue, "explain", "Не отправлять")
        self.assertNotIn("draft", model.call_args.args[1])

    def test_knowledge_is_per_subject_and_private(self):
        threads = study.ai.archive(self.radar)
        main, extra = study.subjects(threads + [(7, "Курс", "FAQ", "", "", None),
                                               (8, "Личное", None, "", "", "personal_chat")])
        self.assertEqual(extra, [(7, "FAQ"), (8, None)])
        self.assertEqual(len(main), 2)
        key, rows = study.knowledge_parts(self.radar, threads, [(5, "Экономика")])[0]
        facts = [{"source": 1, "category": "Экзамены", "text": "Устный экзамен"},
                 {"source": 2, "category": "Экзамены", "text": "Без источника"},
                 {"source": 1, "category": "Другое", "text": "Лишнее"}]
        study.save_facts(self.radar, rows, facts)
        study.save_facts(self.radar, rows, facts, scanned=True)
        self.assertEqual(study.knowledge(self.radar, key), {
            "Экзамены": [(["Устный экзамен"], rows[0][1], rows[0][2])]})
        self.assertEqual(study.knowledge(self.radar, (6, "Python")), {})
        self.assertEqual(study.knowledge(self.other, key), {})
        self.assertFalse(study.knowledge_parts(self.radar, threads, [key]))
        self.assertTrue(study.knowledge_parts(self.radar, threads, [key], force=True))
