"""Integration with the team account, real SQLite and Flet's ASGI app. No external traffic."""
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
import requests

from core import context
from core.app_db import Users
from main import RadarError
from features.alerts.phone_pairing import PhonePairing, SITE
from features.alerts import push_delivery
from features.alerts import push_server

if __package__:
    from .test_push_delivery import encode, response, subscription
else:
    from test_push_delivery import encode, response, subscription


def sealed(code, subscription):
    # Сторона телефона. Совпадают только код с экрана и открытый алгоритм.
    key = hashlib.sha256(("key:" + code).encode()).digest()
    aad = hashlib.sha256(("id:" + code).encode()).hexdigest().encode()
    iv = secrets.token_bytes(12)
    return encode(iv + AESGCM(key).encrypt(iv, json.dumps(subscription).encode(), aad))


def reply(body, status=200):
    result = response(status)
    result._content = json.dumps(body).encode()
    result._content_consumed = True
    return result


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
        with patch("features.alerts.push_server.monotonic", return_value=self.link.codes[new][1]):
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

    @patch("features.alerts.push_delivery.confirm_phone", return_value=True)
    @patch("requests.post")
    def test_phone_pair_from_localhost_once(self, post, confirm):
        link = push_server.DeviceLink("http://127.0.0.1:8550", self.path, self.key)
        pair = PhonePairing(link, self.account)
        post.assert_not_called()
        self.assertRegex(pair.code, r"^[0-9A-HJKMNP-TV-Z]{16}$")
        post.side_effect = [reply({"ok": True}), reply({"box": None}),
                            reply({"box": sealed(pair.code, self.sub)})]
        pair.start()
        self.assertIsNone(pair.poll())
        self.assertEqual(link.devices(self.account), 0)
        self.assertTrue(pair.poll())
        self.assertEqual(link.devices(self.account), 1)
        with self.assertRaises(TimeoutError):
            pair.poll()
        confirm.assert_called_once_with(self.sub, str(self.key), link.subject)
        start, wait, collect = post.call_args_list
        self.assertEqual(start.args, (SITE + "/api/pair/start",))
        self.assertEqual(wait.args, (SITE + "/api/pair/poll",))
        self.assertEqual(wait, collect)
        self.assertEqual(start.kwargs["json"], {
            "id": hashlib.sha256(("id:" + pair.code).encode()).hexdigest(),
            "publicKey": link.public_key,
            "secretHash": hashlib.sha256(wait.kwargs["json"]["secret"].encode()).hexdigest(),
        })
        self.assertEqual(set(wait.kwargs["json"]), {"id", "secret"})
        for request in post.call_args_list:
            self.assertFalse(request.kwargs["allow_redirects"])
            self.assertNotIn(pair.code, str(request))
            self.assertNotIn(self.account.token, str(request))

    @patch("features.alerts.push_delivery.webpush", return_value=response(201))
    @patch("requests.post")
    def test_android_confirmation_then_due_reminder(self, post, send):
        pair = PhonePairing(self.link, self.account)
        android = subscription("fcm.googleapis.com/fcm/send")
        post.side_effect = [reply({"ok": True}), reply({"box": sealed(pair.code, android)})]
        pair.start()
        self.assertTrue(pair.poll())
        self.assertEqual(json.loads(send.call_args.kwargs["data"]), {"kind": "test"})
        when = self.account.radar().set_reminder(4, "quick", push=True)
        with patch("features.alerts.push_delivery.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime.fromisoformat(when)
            for _ in range(2):
                push_delivery.dispatch_due(self.path, str(self.key), self.link.subject)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.kwargs["subscription_info"], android)
        reminder = json.loads(send.call_args.kwargs["data"])
        self.assertEqual(reminder, {"id": 4, "revision": self.account.radar().reminders()[0]["push_id"]})

    @patch("requests.post")
    def test_phone_superseded_expired_closed_and_logout(self, post):
        old, fresh = (PhonePairing(self.link, self.account) for _ in range(2))
        with self.assertRaises(TimeoutError):
            old.poll()
        old.close()
        with patch("features.alerts.phone_pairing.monotonic", return_value=fresh.expires):
            with self.assertRaises(TimeoutError):
                fresh.poll()
        fresh.close()
        with self.assertRaises(TimeoutError):
            fresh.poll()
        post.assert_not_called()
        pair = PhonePairing(self.link, self.account)

        def logout(*args, **kwargs):
            context.users.revoke_session(self.account.token)
            return reply({"box": sealed(pair.code, self.sub)})

        post.side_effect = logout
        with self.assertRaises(context.SessionExpired):
            pair.poll()
        with self.assertRaises(context.SessionExpired):
            PhonePairing(self.link, self.account)

    @patch("features.alerts.push_delivery.confirm_phone")
    @patch("requests.post")
    def test_phone_rejects_bad_box_or_endpoint_and_redirect(self, post, confirm):
        pair = PhonePairing(self.link, self.account)
        post.return_value = reply({"ok": True}, 307)
        with self.assertRaises(requests.RequestException):
            pair.start()
        post.return_value = reply({"box": sealed("different code", self.sub)})
        with self.assertRaises(InvalidTag):
            pair.poll()
        pair = PhonePairing(self.link, self.account)
        post.return_value = reply({"box": sealed(pair.code, subscription("example.net"))})
        with self.assertRaises(ValueError):
            pair.poll()
        confirm.assert_not_called()
        self.assertEqual(self.link.devices(self.account), 0)
