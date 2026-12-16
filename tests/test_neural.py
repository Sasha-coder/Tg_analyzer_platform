import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import neural_analysis as ai


class NeuralTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.radar = SimpleNamespace(db_path=str(Path(temp.name) / "test.db"), owner_id=1)
        db = sqlite3.connect(self.radar.db_path)
        self.addCleanup(db.close)
        with db:
            db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, owner_id, chat_id, chat_name, date, text)")
            db.executemany("INSERT INTO messages(owner_id,chat_id,chat_name,date,text) VALUES(?,?,'Чат',?,?)", [
                (1, 5, "2026-02-01 00:00:00", "А"),
                (2, 5, "2026-02-01 10:00:00", "Чужое"),
                (1, 6, "2026-02-01 14:15:00", "Б"),
                (1, 5, "2026-02-02 23:59:59", "В"),
                (1, 5, "2026-02-03 00:00:00", "Г"),
                (1, 7, "2026-02-03 00:00:00", "  "),
            ])

    def test_owner_single_date_and_same_name(self):
        self.assertEqual(len(ai.archive(self.radar)), 2)
        parts = ai.batches(self.radar, "01.02.2026", "")
        self.assertEqual([(k, [r[2] for r in rows]) for k, rows in parts], [(5, ["А"]), (6, ["Б"])])

    def test_inclusive_range_and_chunks(self):
        parts = ai.batches(self.radar, "01.02.2026", "02.02.2026", "5", limit=20)
        self.assertEqual([rows[0][2] for _, rows in parts], ["А", "В"])
        with patch.object(ai, "MAX_CALLS", 1), self.assertRaises(ai.AnalysisError):
            ai.batches(self.radar, "01.02.2026", "")

    def test_invalid_or_empty_period(self):
        for start, end in [("31.02.2026", ""), ("02.02.2026", "01.02.2026"), ("01.01.2026", "")]:
            with self.assertRaises(ai.AnalysisError):
                ai.batches(self.radar, start, end)

    @patch.object(ai, "credentials", return_value=("test-key", "test-folder"))
    @patch.object(ai.requests, "post")
    def test_api_validation(self, post, credentials):
        response = post.return_value
        response.status_code = 200
        task = dict(source=1, title="Сдать", explanation="Сдать отчёт", minutes=90, deadline="завтра")
        rows = [[1, "2026-02-01 12:00:00", "Сдать отчёт"]]

        def send():
            text = json.dumps(dict(summary="Отчёт", tasks=[task]))
            response.json.return_value = {"result": {"alternatives": [{"message": {"text": text}}]}}
            return ai.complete(rows)

        self.assertEqual(send()["tasks"][0]["deadline"], "")
        self.assertNotIn("test-key", str(post.call_args.kwargs["json"]))
        for key, bad in [("source", 2), ("minutes", -1), ("minutes", True), ("title", "")]:
            with patch.dict(task, {key: bad}), self.assertRaises(ai.AnalysisError):
                send()
        for code in (403, 429, 500):
            response.status_code = code
            with self.assertRaises(ai.AnalysisError):
                send()
