"""Искусственные подписки и временная БД. Сетевые вызовы заменены заглушками."""
import base64
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid
import requests

from core.app_db import Users
from core import config
from core.database import Telegram_DB
from features.alerts import push_delivery as push


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def subscription(provider="web.push.apple.com"):
    point = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {"endpoint": "https://" + provider + "/" + uuid4().hex,
            "keys": {"auth": encode(uuid4().bytes), "p256dh": encode(point)}}


def response(status):
    res = requests.Response()
    res.status_code = status
    res._content = b""
    return res


class WebPushTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "radar.db")
        self.vapid = Path(folder.name) / "test.pem"
        self.users = Users(self.path)
        with closing(Telegram_DB(self.path)) as db:
            db.initialize()
        push.initialize(self.path)
        clock = patch.object(push, "datetime", wraps=datetime)
        self.now = clock.start().now
        self.addCleanup(clock.stop)
        self.now.return_value = datetime(2032, 1, 21, 12, 0)
        self.rev = uuid4().hex
        self.apple = subscription()
        with self.users.connect() as db:
            for uid, session in [(1, "first"), (2, "other")]:
                db.execute("INSERT INTO users (id, login, password_hash, salt, created_at) VALUES (?, ?, '', '', '')",
                           (uid, session))
                db.execute("INSERT INTO sessions VALUES (?, ?, ?)",
                           (session, uid, int(self.now().timestamp()) + 3600))
            db.execute("INSERT INTO messages (id, owner_id, text) VALUES (10, 1, 'Личные данные')")
            db.execute("""INSERT INTO deadlines (id, message_ref, date, remind_at, push_id)
                          VALUES (1, 10, '2032-01-21 12:30', '2032-01-21 12:00:00', ?)""", (self.rev,))
        push.subscribe(self.path, "first", self.apple)
        transport = patch.object(requests.Session, "request", return_value=response(201))
        self.http = transport.start()
        self.addCleanup(transport.stop)
        key = Vapid()
        key.generate_keys()
        key.save_key(str(self.vapid))

    def dispatch(self):
        push.dispatch_due(self.path, self.vapid, "mailto:admin@example.org")

    def test_phone_confirmation_is_private_and_does_not_consume_a_reminder(self):
        for sub in (self.apple, subscription("fcm.googleapis.com/fcm/send")):
            with self.subTest(provider=sub["endpoint"].split("/")[2]):
                self.assertTrue(push.confirm_phone(sub, self.vapid, "https://github.com"))
                call = self.http.call_args
                self.assertEqual(call.args[1], sub["endpoint"])
                self.assertFalse(call.kwargs["allow_redirects"])
                self.assertNotIn(b'"test"', call.kwargs["data"])
        self.assertEqual(self.http.call_count, 2)
        self.dispatch()
        self.assertEqual(self.http.call_count, 3)
        self.http.return_value = response(410)
        self.assertFalse(push.confirm_phone(self.apple, self.vapid, "https://github.com"))
        self.http.side_effect = requests.Timeout()
        self.assertFalse(push.confirm_phone(self.apple, self.vapid, "https://github.com"))

    def test_device_ownership_permissions_and_validation(self):
        endpoint = self.apple["endpoint"]
        push.subscribe(self.path, "first", self.apple)
        self.assertEqual(push.count_devices(self.path, 1), 1)
        for invalid in ("http://web.push.apple.com/" + uuid4().hex, endpoint + "#fragment",
                        "https://example.org/", "https://web.push.apple.com@localhost/" + uuid4().hex):
            with self.assertRaises(ValueError):
                push.subscribe(self.path, "first", {**self.apple, "endpoint": invalid})
        for keys in (None, {}, {"p256dh": encode(b"\x04" + bytes(64)), "auth": encode(bytes(16))},
                     {**self.apple["keys"], "auth": "abc"}):
            with self.assertRaises(ValueError):
                push.subscribe(self.path, "first", {**self.apple, "keys": keys})
        push.subscribe(self.path, "other", self.apple)
        self.assertEqual(push.count_devices(self.path, 1), 0)
        self.assertFalse(push.unsubscribe_device(self.path, endpoint, encode(uuid4().bytes)))
        self.assertEqual(push.count_devices(self.path, 2), 1)
        self.assertTrue(push.unsubscribe_device(self.path, endpoint, self.apple["keys"]["auth"]))
        self.assertEqual(push.count_devices(self.path, 2), 0)

    def test_encrypted_single_send_per_device_and_restart(self):
        for provider in ("fcm.googleapis.com/fcm/send", "updates.push.services.mozilla.com/wpush/v2"):
            push.subscribe(self.path, "first", subscription(provider))
        push.subscribe(self.path, "other", subscription())
        self.dispatch()
        push.initialize(self.path)
        self.dispatch()
        self.assertEqual(self.http.call_count, 3)
        for call in self.http.call_args_list:
            self.assertFalse(call.kwargs["allow_redirects"])
            self.assertEqual(call.kwargs["headers"]["content-encoding"], "aes128gcm")
            self.assertEqual(call.kwargs["headers"]["ttl"], "600")
            self.assertNotIn(self.rev.encode(), call.kwargs["data"])
        new_revision = uuid4().hex
        with self.users.connect() as db:
            db.execute("UPDATE deadlines SET push_id = ?", (new_revision,))
        with patch.object(push, "webpush", return_value=response(201)) as send:
            self.dispatch()
            self.assertEqual(send.call_count, 3)
            self.assertEqual(json.loads(send.call_args.kwargs["data"]), {"id": 1, "revision": new_revision})

    def test_cancelled_completed_early_past_and_stale(self):
        for done, signal, delta in [(1, self.rev, 0), (0, None, 0), (0, self.rev, -1), (0, self.rev, 601)]:
            with self.users.connect() as db:
                db.execute("UPDATE deadlines SET is_done = ?, push_id = ?, remind_at = ?",
                           (done, signal, (self.now() - timedelta(seconds=delta)).strftime(config.DATETIME_FORMAT)))
            self.dispatch()
        with self.users.connect() as db:
            db.execute("UPDATE deadlines SET remind_at = '2032-01-21 11:59:00', date = '2032-01-21 12:00'")
        self.dispatch()
        self.http.assert_not_called()

    def test_logout_and_expired_session(self):
        push.subscribe(self.path, "other", subscription())
        with self.users.connect() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = 'first'")
            db.execute("UPDATE sessions SET expires_at = 0")
        for session in ("first", "other"):
            with self.assertRaises(ValueError):
                push.subscribe(self.path, session, self.apple)
        self.assertEqual(push.count_devices(self.path, 1), 0)
        self.assertEqual(push.count_devices(self.path, 2), 0)
        self.dispatch()
        self.http.assert_not_called()

    def test_retry_transient_failure_and_remove_invalid_subscription(self):
        self.http.side_effect = [response(503), requests.Timeout(), response(410)]
        for tries in (1, 2, 3):
            self.dispatch()
            self.dispatch()
            self.assertEqual(self.http.call_count, tries)
            self.now.return_value += timedelta(seconds=31)
        self.assertEqual(push.count_devices(self.path, 1), 0)

    def test_windows_ttl_limited_by_deadline_and_gone_subscription(self):
        edge = subscription("a1.notify.windows.com")
        edge["endpoint"] = "https://a1.notify.windows.com/w/?token=" + uuid4().hex
        push.subscribe(self.path, "first", edge)
        with self.users.connect() as db:
            db.execute("UPDATE deadlines SET date = '2032-01-21 12:01'")
        self.http.return_value = response(404)
        self.dispatch()
        self.assertEqual(self.http.call_count, 2)
        for call in self.http.call_args_list:
            self.assertEqual(call.kwargs["headers"]["ttl"], "60")
            self.assertEqual(call.kwargs["headers"]["topic"], self.rev)
        self.assertEqual(push.count_devices(self.path, 1), 0)

    def test_cancel_during_retry_delay(self):
        self.http.return_value = response(429)
        self.dispatch()
        self.now.return_value += timedelta(seconds=40)
        self.dispatch()
        with self.users.connect() as db:
            db.execute("UPDATE deadlines SET push_id = NULL, remind_at = NULL")
        self.now.return_value += timedelta(seconds=30)
        self.dispatch()
        self.http.assert_called_once()
