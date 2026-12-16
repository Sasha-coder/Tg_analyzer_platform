"""Native transport contract. Never launch an app or request a permission here."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from features.alerts import mac_notifications as mac
from main import RadarError


class MacBridgeTests(unittest.TestCase):
    def setUp(self):
        for target in (patch.object(mac, "_PORT", None), patch.object(mac.sys, "platform", "darwin"),
                       patch.object(mac, "installed", return_value=True)):
            target.start()
            self.addCleanup(target.stop)
        self.called = []
        self.response = {"status": "new"}

        def bridge(command, **kwargs):
            self.assertNotIn("shell", kwargs)
            self.assertEqual(command[0], "/usr/bin/open")
            self.assertTrue(kwargs["check"])
            self.assertNotIn("Название", str(command))
            src, dst = (Path(command[command.index(flag) + 1]) for flag in ("--stdin", "--stdout"))
            self.assertEqual(src.parent, dst.parent)
            self.assertTrue(dst.is_file())
            if os.name == "posix":
                self.assertEqual(src.parent.stat().st_mode & 0o077, 0)
                self.assertEqual(dst.stat().st_mode & 0o077, 0)
            self.called.append(json.loads(src.read_bytes()))
            dst.write_text(json.dumps(self.response))

        proc = patch.object(mac.subprocess, "run", side_effect=bridge)
        self.run_mock = proc.start()
        self.addCleanup(proc.stop)
        self.when = datetime(2032, 1, 7, 9, 15, 5)
        self.due = datetime(2032, 1, 9, 10)
        self.key = "a2" * 16

    def test_explicit_local_mode_and_permissions(self):
        self.assertFalse(mac.enabled())
        with self.assertRaises(RadarError):
            mac.authorize()
        with self.assertRaises(RadarError):
            mac.schedule(self.key, self.when, self.due, "")
        with self.assertRaises(RadarError):
            mac.cancel([self.key])
        with self.assertRaises(ValueError):
            mac.enable_local(18552)
        self.assertEqual(self.called, [])
        mac.enable_local(18553)
        self.assertTrue(mac.demo())
        for state in ("new", "denied", "silent", "unavailable"):
            self.response = {"status": state}
            with self.assertRaises(RadarError):
                mac.authorize()
        self.response = {"status": "ready", "sound": False}
        self.assertFalse(mac.authorize()["sound"])
        self.assertEqual(self.called, [{"action": "authorize"}] * 5)

    def test_confirmed_schedule_and_specific_cancellation(self):
        mac.enable_local(8550)
        self.assertFalse(mac.demo())
        self.response = {"status": "scheduled", "id": "radar." + self.key, "at": int(self.when.timestamp())}
        mac.schedule(self.key, self.when, self.due, "Название")
        self.assertEqual(self.called[0], {"action": "schedule", "port": 8550, "keys": [self.key],
                                         "at": int(self.when.timestamp()), "deadline": int(self.due.timestamp()),
                                         "label": "Название"})
        self.response = {"status": "removed"}
        mac.cancel([])
        mac.cancel([self.key])
        self.assertEqual(self.called[1:], [{"action": "cancel", "keys": [self.key]}])

    def test_mismatch_unavailable_or_timeout_not_reported_as_success(self):
        mac.enable_local(18553)
        for response in ({"status": "scheduled", "at": int(self.when.timestamp()), "id": "wrong"},
                         {"status": "scheduled", "id": "radar." + self.key, "at": 1},
                         {"status": "denied"}, {"status": "unconfirmed"}, {}):
            self.response = response
            with self.assertRaises(RadarError):
                mac.schedule(self.key, self.when, self.due, "")
        self.run_mock.side_effect = subprocess.TimeoutExpired("open", 7)
        with self.assertRaises(RadarError):
            mac.cancel([self.key])
        with self.assertRaises(RadarError):
            mac.authorize()
