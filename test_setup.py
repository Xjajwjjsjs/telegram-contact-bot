"""First-run and portability checks using an isolated inbox and synthetic updates."""
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from contact import Contact
from storage import Store
from test_contact import Fake, OWNER, A, B, BOT, KEY
import service


def start(uid, nonce, chat_type="private", **extra):
    return {"message": {"chat": {"id": uid, "type": chat_type},
                        "from": {"id": uid}, "text": "/start " + nonce, **extra}}


class SetupTest(unittest.TestCase):
    def setUp(self):
        self.script = runpy.run_path(str(Path(__file__).with_name("activate")))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.config = self.dir / "config.json"
        self.api = Fake()
        self.api.identify = lambda: (
            {"id": BOT, "username": "DemoBookBot", "first_name": "A & B"},
            {"url": "", "pending_update_count": 0})

    def test_only_unique_private_pairing(self):
        pair = self.script["paired_user"]
        items = [start(A, "unused"), start(B, "link", "group"),
                 start(A, "link", forward_origin={"type": "user"}),
                 start(B, "link", **{"from": {"id": B, "is_bot": True}})]
        with self.assertRaises(ValueError):
            pair(items, "link")
        items.append(start(OWNER, "link"))
        self.assertEqual(pair(items, "link"), OWNER)
        with self.assertRaises(ValueError):
            pair(items + [start(B, "link")], "link")

    def test_first_run_foreground(self):
        launch = self.script["main"]
        api = self.api

        def request(method, **params):
            if method == "getUpdates":
                self.assertNotIn("offset", params)
                return [start(A, "random visitor"), start(OWNER, "pair")]
            return Fake.call(api, method, **params)

        api.call = request
        with patch.dict(launch.__globals__, Telegram=lambda _: api), \
                patch("sys.argv", ["activate", "--data-dir", str(self.dir)]), \
                patch("sys.stdin.isatty", return_value=True), \
                patch("getpass.getpass", side_effect=[KEY, ""]), \
                patch("secrets.token_urlsafe", return_value="pair"), \
                patch("builtins.input", side_effect=["", "start"]), \
                patch("builtins.print") as output, patch("subprocess.run") as system, \
                patch("service.main", return_value=0) as run:
            self.assertEqual(launch(), 0)
            self.assertNotIn(KEY, str(output.call_args_list))
            self.assertIn("DemoBookBot?start=pair", str(output.call_args_list))
            self.assertEqual(json.loads(self.config.read_text())["owner"], OWNER)
            self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
            self.assertEqual(launch(), 0)
            self.assertEqual(run.call_count, 2)
            run.assert_called_with(self.dir)
            system.assert_not_called()
        self.assertEqual(len(api.of("setMyCommands")), 2)

    def test_expired_code_rejected(self):
        with patch("getpass.getpass", return_value=""), patch("time.monotonic", side_effect=[1, 182]), \
                patch("builtins.print"), patch("builtins.input", return_value=""):
            with self.assertRaisesRegex(ValueError, "过期"):
                self.script["admin"](self.api, "DemoBot", False)

    def test_webhook_does_not_consume_or_delete_updates(self):
        with patch("getpass.getpass", return_value=""):
            with self.assertRaises(ValueError):
                self.script["admin"](self.api, "DemoBot", True)
        self.assertFalse(self.api.calls)

    def test_explicit_admin_confirmation(self):
        with patch("getpass.getpass", side_effect=["123", "124"]):
            with self.assertRaises(ValueError):
                self.script["admin"](self.api, "DemoBot", True)
        with patch("getpass.getpass", side_effect=["123", "123"]):
            self.assertEqual(self.script["admin"](self.api, "DemoBot", True), 123)

    def test_no_silent_rebinding(self):
        config = {"owner": OWNER, "token": KEY, "bot_id": BOT + 1}
        self.script["save"](self.config, config)
        launch = self.script["activate"]
        with patch.dict(launch.__globals__, Telegram=lambda _: self.api), \
                patch("getpass.getpass", return_value=""), self.assertRaises(ValueError):
            launch(self.config)
        self.assertEqual(json.loads(self.config.read_text()), config)
        self.assertFalse(self.api.calls)

    def test_bot_title_and_addressed_command(self):
        db = Store(":memory:", BOT, OWNER)
        self.addCleanup(db.db.close)
        app = Contact(self.api, db, OWNER, username="CustomBot", title="<Book> & Tea")
        app.dispatch({"update_id": 1, "message": {"chat": {"id": A, "type": "private"},
                      "from": {"id": A}, "message_id": 2, "text": "/start@custombot"}})
        self.assertIn("&lt;Book&gt; &amp; Tea", self.api.sent()[-1]["text"])
        self.assertFalse(self.api.of("copyMessage"))

    def test_service_uses_configured_bot(self):
        with patch("service.Telegram", return_value=self.api), patch("service.poll") as poll:
            service.serve(self.dir, {"owner": OWNER, "bot_id": BOT, "token": KEY})
            app = poll.call_args.args[1]
            self.assertEqual(app.username, "demobookbot")
            self.assertEqual(app.title, "A &amp; B")
            self.assertEqual(app.owner, OWNER)


if __name__ == "__main__":
    unittest.main()
