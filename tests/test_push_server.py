"""Integration with the team account, real SQLite and Flet's ASGI app. No external traffic."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import context
from app_db import Users
from main import RadarError
import push_server
if __package__:
    from .test_push_delivery import subscription
else:
    from test_push_delivery import subscription


class DeviceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = str(Path(tmp.name) / "data.db")
        users = Users(self.path)
        swap = patch.object(context, "users", users)
        swap.start()
        self.addCleanup(swap.stop)
        context.prepare_database.cache_clear()
        self.addCleanup(context.prepare_database.cache_clear)
        self.key = Path(tmp.name) / "keys" / "test.pem"
        self.origin = "https://radar.example.org"
        app = push_server.create_app(lambda page: None, self.origin, self.key, run_queue=False)
        self.link = push_server.active
        self.client = TestClient(app, base_url=self.origin)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        user, _ = users.register("reader", "demo-only")
        self.account = context.Account(users.create_session(user))
        self.sub = subscription()
        with users.connect() as db:
            db.execute("INSERT INTO messages(id,owner_id,chat_name,text) VALUES(3,?,'Курс','ДЗ')", (user["id"],))
            db.execute("INSERT INTO deadlines(id,message_ref,date) VALUES(4,3,?)",
                       ((datetime.now()+timedelta(days=2)).strftime("%Y-%m-%d %H:%M"),))

    def pair(self, code, origin=None):
        return self.client.post("/notify/subscribe", headers={"origin": origin or self.origin},
                                json={"code": code, "subscription": self.sub}).status_code

    def test_device_page_key_scope_and_existing_app(self):
        self.assertIn("TG Radar", self.client.get("/notify/").text)
        self.assertIn("showNotification", self.client.get("/notify/sw.js").text)
        self.assertEqual(self.client.get("/notify/manifest.webmanifest").json()["display"], "standalone")
        response = self.client.get("/notify/key")
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), {"origin": self.origin, "publicKey": push_server.load_key(self.key)})
        self.assertIn("flet-route-url-strategy", self.client.get("/").text)
        with self.assertRaises(ValueError):
            push_server.DeviceLink("http://radar.example.org", self.path, self.key)

    def test_pair_once_and_schedule_change_cancel_complete(self):
        service = self.account.radar()
        with self.assertRaises(RadarError):
            service.set_reminder(4, "quick", push=True)
        code = self.link.issue(self.account)
        self.assertEqual(self.pair(code, "https://example.net"), 403)
        self.assertEqual(self.pair(code), 200)
        self.assertEqual(self.pair(code), 403)
        self.assertEqual(self.link.devices(self.account), 1)
        now = datetime.now().replace(microsecond=0)
        when = service.set_reminder(4, "quick", push=True)
        self.assertIn((datetime.fromisoformat(when) - now).total_seconds(), (15, 16))
        first = service.reminders()[0]["push_id"]
        self.assertEqual(len(first), 32)
        later = service.set_reminder(4, "minute", push=True)
        self.assertNotEqual(first, service.reminders()[0]["push_id"])
        self.assertFalse(service.cancel_reminder(4, when))
        self.assertTrue(service.cancel_reminder(4, later))
        service.set_reminder(4, "quick", push=True)
        service.done(4)
        self.assertEqual(service.reminders(), [])
        with context.users.connect() as db:
            self.assertIsNone(db.execute("SELECT push_id FROM deadlines WHERE id=4").fetchone()[0])

    def test_replacement_expiry_logout_and_local_only(self):
        code = self.link.issue(self.account)
        new = self.link.issue(self.account)
        self.assertEqual(self.pair(code), 403)
        with patch("push_server.monotonic", return_value=self.link.codes[new][1]):
            self.assertEqual(self.pair(new), 403)
        code = self.link.issue(self.account)
        context.users.revoke_session(self.account.token)
        self.assertEqual(self.pair(code), 400)
        self.assertEqual(self.link.codes, {})

    def test_unsubscribe_and_rate_limit(self):
        self.assertEqual(self.pair(self.link.issue(self.account)), 200)
        self.assertEqual(self.client.post("/notify/unsubscribe", headers={"origin": self.origin},
                         json={"endpoint": self.sub["endpoint"], "auth": self.sub["keys"]["auth"]}).status_code, 200)
        self.assertEqual(self.link.devices(self.account), 0)
        for _ in range(29):
            self.assertEqual(self.pair("0000000000"), 403)
        self.assertEqual(self.pair("0000000000"), 429)
