import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import requests

from features.ai import yandex_gpt as gpt


class YandexGPTTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.enterContext(patch.object(gpt, "KEY_FILE", home / "key.bin"))
        self.enterContext(patch.object(gpt, "SETTINGS", home / "server.json"))
        self.enterContext(patch.dict(os.environ, {"YANDEX_API_KEY": "", "YANDEX_FOLDER_ID": ""}))
        self.first = SimpleNamespace(owner_id=1, db_path=str(home / "test.db"))
        self.second = SimpleNamespace(owner_id=2, db_path=self.first.db_path)
        with closing(sqlite3.connect(self.first.db_path)) as db, db:
            db.execute("CREATE TABLE users(id INTEGER PRIMARY KEY)")
            db.execute("INSERT INTO users VALUES(1),(2)")
        self.pair = ("personal-secret-value-for-testing", "folder-one")
        self.server = ("server-secret-value-for-testing", "folder-two")
        gpt.SETTINGS.write_text(json.dumps(dict(zip(["api_key", "folder_id"], self.server, strict=True))))
        self.post = self.enterContext(patch.object(gpt.requests, "post"))
        self.response = self.post.return_value
        self.response.status_code = 200
        self.alt = {"status": "ALTERNATIVE_STATUS_FINAL", "message": {"text": '{"summary":"OK"}'}}
        self.response.json.return_value = {"result": {"alternatives": [self.alt]}}

    def test_isolation_replacement_and_removal(self):
        gpt.save(self.first, *self.pair)
        self.assertEqual(gpt.personal_folder(self.first), self.pair[1])
        self.assertIsNone(gpt.personal_folder(self.second))
        self.assertNotIn(self.pair[0].encode(), Path(self.first.db_path).read_bytes())
        for radar, pair in [(self.first, self.pair), (self.second, self.server)]:
            gpt.generate("prompt", "test", radar=radar)
            sent = self.post.call_args.kwargs
            self.assertEqual(sent["headers"]["Authorization"], "Api-Key " + pair[0])
            self.assertIn(pair[1], sent["json"]["modelUri"])
            self.assertNotIn(pair[0], str(sent["json"]))
            self.assertFalse(sent["allow_redirects"])
        gpt.save(self.first, self.pair[0], "new-folder")
        self.assertEqual(gpt.credentials(self.first), (self.pair[0], "new-folder"))
        gpt.remove(self.first)
        self.assertEqual(gpt.credentials(self.first), self.server)

    def test_damaged_secret_never_falls_back_to_server(self):
        gpt.save(self.first, *self.pair)
        with closing(sqlite3.connect(self.first.db_path)) as db, db:
            db.execute("UPDATE yandex_connections SET folder='other-folder'")
        with self.assertRaises(gpt.AnalysisError):
            gpt.generate("prompt", "test", radar=self.first)
        gpt.KEY_FILE.unlink()
        with self.assertRaises(gpt.AnalysisError):
            gpt.credentials(self.first)
        self.post.assert_not_called()

    def test_input_and_missing_config(self):
        for key, folder in [("", "folder"), ("a"*30, ""), ("a"*30, "../test"), ("b"*23+"\nX", "folder"),
                            ("aje"+"1"*17, "folder")]:
            with self.assertRaises(gpt.AnalysisError):
                gpt.validate(key, folder)
        gpt.SETTINGS.unlink()
        with self.assertRaisesRegex(gpt.AnalysisError, "Профиль"):
            gpt.credentials(self.first)
        self.post.assert_not_called()

    def test_transport_and_http_failures_are_safe(self):
        for error in [requests.Timeout, requests.ConnectionError, requests.exceptions.SSLError,
                      requests.RequestException, requests.exceptions.InvalidHeader]:
            self.post.side_effect = error(self.pair[0])
            with self.subTest(error=error), self.assertRaises(gpt.AnalysisError) as caught:
                gpt.check(self.pair)
            self.assertNotIn(self.pair[0], str(caught.exception))
        self.post.side_effect = None
        for code in (301, 400, 401, 402, 403, 404, 408, 413, 422, 429, 500, 502, 503, 504):
            self.response.status_code = code
            self.response.text = self.pair[0]
            with self.subTest(code=code), self.assertRaises(gpt.AnalysisError) as caught:
                gpt.check(self.pair)
            self.assertNotIn(self.pair[0], str(caught.exception))

    def test_invalid_or_incomplete_responses(self):
        for status in ("CONTENT_FILTER", "TRUNCATED_FINAL", "PARTIAL", "TOOL_CALLS", "UNKNOWN"):
            self.alt["status"] = "ALTERNATIVE_STATUS_" + status
            with self.assertRaises(gpt.AnalysisError):
                gpt.check(self.pair)
        for data in [None, [], {}, {"result": {"alternatives": []}},
                     {"result": {"alternatives": [None]}},
                     {"result": {"alternatives": [{"message": {"text": "invalid"}}]}}]:
            self.response.json.return_value = data
            with self.assertRaises(gpt.AnalysisError):
                gpt.check(self.pair)
