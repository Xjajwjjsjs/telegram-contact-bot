"""Replay is chronological, synthetic, aggregate-only and independent of Telegram."""
import json
import unittest
from unittest.mock import patch

from replay import replay
from test_guard import AD, MEDIUM, OK, T0


class ReplayTests(unittest.TestCase):
    def test_no_transport_or_disk_database(self):
        rows = [{"at": T0, "person": 11, "kind": "command"},
                {"at": T0+5, "person": 11, "message": {"text": OK}, "label": "normal", "business": True},
                {"at": T0+6, "person": 11, "kind": "reply"},
                {"at": T0+10, "person": 12, "message": {"text": AD}, "label": "ad"},
                {"at": T0+11, "person": 12, "message": {"text": "在吗"}, "label": "neutral"},
                {"at": T0+20, "person": 13, "message": {"text": MEDIUM}, "label": "ad"}]
        import sqlite3
        connect = sqlite3.connect

        def memory(path, *args, **kw):
            self.assertEqual(path, ":memory:")
            return connect(path, *args, **kw)
        with patch("sqlite3.connect", side_effect=memory), \
                patch("telegram_api.Telegram.call", side_effect=AssertionError), \
                patch("socket.socket", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError):
            full = replay(iter(rows), T0+10)
            part = replay(rows[:3], T0+10)
        self.assertEqual(full["train"], part["train"])
        self.assertEqual(full["train"]["score"]["false_intervention_pct"], 0)
        self.assertIsNone(full["train"]["score"]["identified_pct"])
        self.assertEqual(full["validation"]["score"]["identified_pct"], 100)
        self.assertEqual(full["validation"]["score"]["isolated_pct"], 50)
        self.assertEqual(full["validation"]["gate"]["counts"]["neutral"]["hold"], 1)
        self.assertIsNone(full["validation"]["score"]["false_hold_pct"])
        for text in (AD, MEDIUM, OK):
            self.assertNotIn(text, json.dumps(full, ensure_ascii=False))

    def test_reject_out_of_order(self):
        with self.assertRaises(ValueError):
            replay([{"at": T0, "person": 1, "kind": "reply"},
                    {"at": T0 - 1, "person": 1, "kind": "command"}], T0)
