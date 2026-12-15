"""Offline tests. Never reads real credentials or contacts Telegram."""
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from contact import Contact, MEDIA
from storage import Store
from telegram_api import Telegram, TelegramError, telegram_icons
import service

OWNER, A, B, BOT = 101, 202, 303, 404
KEY = "123456:" + "X" * 35


class Fake:
    def __init__(self):
        self.calls = []
        self.errors = {}
        self.seq = 500

    def call(self, method, **args):
        self.calls.append((method, args))
        if self.errors.get(method):
            raise TelegramError(self.errors[method].pop(0))
        if method == "getChat":
            return {"id": args["chat_id"], "type": "private", "first_name": "<b>test</b>"}
        if method == "getForumTopicIconStickers":
            return [{"emoji": "✍️", "custom_emoji_id": "11"}, {"emoji": "📬", "custom_emoji_id": "22"}]
        if method in ("sendMessage", "copyMessage"):
            self.seq += 1
            return {"message_id": self.seq}
        return True

    def of(self, method):
        return [args for name, args in self.calls if name == method]

    def sent(self):
        return self.of("sendMessage")


class ContactTest(unittest.TestCase):
    def setUp(self):
        self.api = Fake()
        self.store = Store(":memory:", BOT, OWNER)
        self.addCleanup(self.store.db.close)
        self.app = Contact(self.api, self.store, OWNER, {"write": "12", "home": "34"})
        self.seq = 100

    def msg(self, uid, text="hello", ref=None, **kw):
        self.seq += 1
        msg = {"from": {"id": uid, "first_name": "Visitor\u202e\nTEST"},
               "chat": {"type": "private", "id": uid}, "message_id": self.seq, "text": text}
        if ref:
            msg["reply_to_message"] = {"message_id": ref}
        if text is None:
            del msg["text"]
        msg.update(kw)
        event = {"update_id": self.seq, "message": msg}
        self.app.dispatch(event)
        return event

    def tap(self, uid, data, mid, text=""):
        self.seq += 1
        self.app.dispatch({"update_id": self.seq, "callback_query": {
            "id": str(self.seq), "from": {"id": uid}, "data": data,
            "message": {"message_id": mid, "text": text, "chat": {"type": "private", "id": uid}}}})

    def test_two_way_interleaved_and_same_source_id(self):
        self.msg(A, message_id=12)
        self.msg(B, message_id=12)
        self.msg(OWNER, ref=self.store.user(A)["anchor"])
        self.msg(OWNER, ref=self.store.user(B)["anchor"])
        self.assertEqual([k["chat_id"] for k in self.api.of("copyMessage")], [OWNER, OWNER, A, B])
        self.assertEqual(self.api.of("copyMessage")[-2]["reply_parameters"]["message_id"], 12)
        self.assertEqual(self.store.user(A)["state"], "replied")

    def test_no_implicit_recipient(self):
        self.msg(A)
        self.msg(OWNER, "a note")
        self.msg(OWNER, ref=123456)
        self.assertEqual(len(self.api.of("copyMessage")), 1)

    def test_wrong_context_ignored(self):
        self.msg(A, chat={"id": -33, "type": "group"})
        self.msg(B, **{"from": {"id": B, "is_bot": True}})
        self.msg(OWNER, chat={"id": B, "type": "private"})
        self.app.dispatch({"update_id": 9, "edited_message": {}})
        self.assertFalse(self.api.calls)

    def test_never_saves_payload_or_name(self):
        self.msg(A, "a distinct message body")
        dump = "\n".join(self.store.db.iterdump())
        self.assertNotIn("a distinct", dump)
        self.assertNotIn("Visitor", dump)
        self.assertNotIn("\u202e", str(self.api.calls))

    def test_menu_and_progress(self):
        self.msg(A, "/start")
        card = self.api.sent()[-1]
        rows = card["reply_markup"]["inline_keyboard"]
        self.assertEqual([k["style"] for k in rows[0]], ["primary", "success"])
        self.assertIn('emoji-id="34"', card["text"])
        self.assertEqual(rows[0][0]["icon_custom_emoji_id"], "12")
        self.tap(A, "privacy", 12)
        self.assertIn("隐私说明", self.api.of("editMessageText")[-1]["text"])
        self.tap(A, "write", 12)
        self.assertTrue(self.api.sent()[-1]["reply_markup"]["force_reply"])
        self.msg(A)
        self.msg(A, "/status")
        self.assertIn("等待回复", self.api.sent()[-1]["text"])
        self.msg(B, "/status")
        self.assertNotIn("#0001", self.api.sent()[-1]["text"])

    def test_visitor_has_no_admin_actions(self):
        self.msg(A)
        self.api.calls.clear()
        for action in ["block:1", "send0:1", "view:1", "list:open:0", "allow:1", "icons"]:
            self.tap(B, action, 501)
        self.assertEqual(self.store.user(A)["state"], "open")
        self.assertFalse(self.api.sent())
        self.assertFalse(self.api.of("copyMessage"))

    def test_routed_prompt_and_stale_reply(self):
        self.msg(A)
        self.tap(OWNER, "reply:1", 501)
        prompt = self.api.seq
        self.msg(A)
        self.msg(B)
        self.msg(OWNER, ref=prompt)
        result = self.api.of("copyMessage")[-1]
        self.assertEqual(result["chat_id"], A)
        self.assertEqual(result["reply_parameters"]["message_id"], 101)
        self.assertEqual(self.store.user(A)["state"], "open")
        self.tap(OWNER, "done:1", 501)
        self.assertEqual(self.store.user(A)["state"], "open")

    def test_blacklist_and_restore(self):
        self.msg(A)
        self.tap(OWNER, "view:1", 501)
        self.assertIn("&lt;b&gt;", self.api.sent()[-1]["text"])
        self.assertIn("danger", str(self.api.sent()[-1]["reply_markup"]))
        self.tap(OWNER, "deny:1", self.api.seq)
        self.assertEqual(self.store.user(A)["state"], "open")
        self.tap(OWNER, "block:1", self.api.seq)
        self.assertEqual(self.store.user(A)["state"], "blocked")
        self.msg(A)
        self.msg(OWNER, ref=501)
        self.assertEqual(len(self.api.of("copyMessage")), 1)
        self.tap(OWNER, "view:1", self.api.seq)
        self.tap(OWNER, "allow:1", self.api.seq)
        self.msg(A)
        self.assertEqual(self.store.user(A)["state"], "open")
        self.assertEqual(len(self.api.of("copyMessage")), 2)

    def test_mismatched_card(self):
        self.msg(A)
        self.msg(B)
        self.tap(OWNER, "block:2", 501)
        self.assertEqual(self.store.user(B)["state"], "open")

    def test_quick_reply_selected_once(self):
        self.msg(A)
        self.tap(OWNER, "quick:1", 501)
        self.tap(OWNER, "preview1:1", self.api.seq)
        mid = self.api.seq
        self.assertFalse([m for m in self.api.sent() if "reply_parameters" in m])
        self.tap(OWNER, "send1:1", mid)
        self.tap(OWNER, "send1:1", mid)
        sent = [m for m in self.api.sent() if "reply_parameters" in m]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["chat_id"], A)

    def test_menu_pagination(self):
        for uid in range(11, 19):
            self.msg(uid)
        self.msg(OWNER, "/inbox")
        first = self.api.sent()[-1]
        self.assertIn("下一页", str(first))
        self.tap(OWNER, "list:open:1", self.api.seq, "私人收件箱  ·  待回复")
        self.assertIn("上一页", str(self.api.of("editMessageText")[-1]))

    def test_media_and_album_continuation(self):
        for kind in MEDIA:
            if kind == "text":
                self.msg(A)
            else:
                self.msg(A, None, **{kind: "fixture"})
        self.assertEqual(len(self.api.of("copyMessage")), len(MEDIA))
        self.msg(OWNER, None, ref=501, media_group_id="collection", photo=[])
        self.msg(OWNER, None, media_group_id="collection", photo=[])
        self.assertEqual([o["chat_id"] for o in self.api.of("copyMessage")[-2:]], [A, A])
        self.msg(A, None, location={})
        self.assertIn("不能转送", self.api.sent()[-1]["text"])

    def test_icons_custom_and_fallback(self):
        self.assertEqual(telegram_icons(self.api)["write"], "11")
        self.msg(OWNER, "/emoji write ✨", entities=[{"type": "custom_emoji", "custom_emoji_id": "678"}])
        self.assertEqual(self.store.icons()["write"], "678")
        self.api.errors["sendMessage"] = [400]
        self.msg(A, "/start")
        original, fallback = self.api.sent()[-2:]
        self.assertIn("678", str(original))
        self.assertNotIn("custom_emoji", str(fallback))
        self.assertNotIn("tg-emoji", str(fallback))
        self.assertIn("primary", str(fallback))
        self.msg(OWNER, "/emoji reset")
        self.assertFalse(self.store.icons())

    def test_rate_limit_recovers(self):
        with patch("contact.time.monotonic", return_value=100):
            for _ in range(35):
                self.msg(A)
            self.msg(B)
        self.assertEqual(len(self.api.of("copyMessage")), 15)
        self.assertEqual(len([x for x in self.api.sent() if "密集" in x["text"]]), 1)
        with patch("contact.time.monotonic", return_value=132):
            self.msg(A)
        self.assertEqual(len(self.api.of("copyMessage")), 16)

    def test_event_is_never_delivered_twice(self):
        event = self.msg(A)
        self.app.dispatch(event)
        self.assertEqual(len(self.api.of("copyMessage")), 1)

    def test_unknown_delivery_is_not_replayed_or_acknowledged(self):
        self.api.errors["copyMessage"] = [0]
        with self.assertLogs(level="WARNING"):
            event = self.msg(A)
        self.app.dispatch(event)
        self.assertEqual(len(self.api.of("copyMessage")), 1)
        self.assertIsNone(self.store.user(A)["last_in"])
        self.assertEqual(self.store.uncertain(), 1)
        self.assertIn("未能确认", self.api.sent()[-1]["text"])

    def test_recipient_forbidden(self):
        self.msg(A)
        self.api.errors["copyMessage"] = [403]
        with self.assertLogs(level="WARNING"):
            self.msg(OWNER, ref=501)
        self.assertEqual(self.store.user(A)["state"], "open")
        self.assertIn("未送出", self.api.sent()[-1]["text"])

    def test_expiration_and_persistent_block(self):
        self.msg(A)
        self.msg(B)
        self.store.mark(2, "blocked")
        start = self.store.user(A)["last_in"]
        with patch("storage.time.time", return_value=start + 31 * 86400):
            self.store.claim(991)
            self.assertIsNone(self.store.resolve(501))
            self.assertIsNotNone(self.store.user(A))
        with patch("storage.time.time", return_value=start + 91 * 86400):
            self.store.claim(992)
            self.assertIsNone(self.store.user(A))
            self.assertEqual(self.store.user(B)["state"], "blocked")
            self.assertGreater(self.store.ensure(A)["id"], 2)

    def test_closed_conversation_reopens(self):
        self.msg(A)
        self.tap(OWNER, "view:1", self.store.user(A)["anchor"])
        self.tap(OWNER, "done:1", self.api.seq)
        self.assertEqual(self.store.user(A)["state"], "done")
        self.msg(A)
        self.assertEqual(self.store.user(A)["state"], "open")

    def test_persistent_routing_and_crash_fence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "database"
            db = Store(path, BOT, OWNER)
            db.claim(7)
            db.received(db.ensure(A)["id"], 17, 98)
            db.db.close()
            db = Store(path, BOT, OWNER)
            self.assertFalse(db.claim(7))
            self.assertEqual(db.uncertain(), 1)
            self.assertEqual(db.resolve(98)["uid"], A)
            db.db.close()
            with self.assertRaises(ValueError):
                Store(path, BOT, B)


class LaunchTest(unittest.TestCase):
    def test_identity_fence(self):
        api = Telegram(KEY)
        with patch.object(api, "call", return_value={"id": 123457, "username": "other_bot", "is_bot": True}) as spy:
            with self.assertRaises(ValueError):
                api.identify()
            spy.assert_called_once_with("getMe")
        other = {"id": 123456, "username": "new_contact_bot", "is_bot": True}
        with patch.object(api, "call", side_effect=[other, {"url": ""}]):
            self.assertEqual(api.identify()[0], other)

    def test_existing_webhook_blocks_service(self):
        with patch.object(Telegram, "identify", return_value=({"id": BOT}, {"url": "set"})):
            with self.assertRaises(ValueError):
                service.serve(None, {"owner": OWNER, "token": KEY, "bot_id": BOT})

    @patch("telegram_api.time.sleep")
    def test_retry_only_after_explicit_refusal(self, sleep):
        api = Telegram(KEY)
        with patch.object(api, "_request", side_effect=[TelegramError(429, 2), True]) as request:
            self.assertTrue(api.call("sendMessage"))
            self.assertEqual(request.call_count, 2)
            sleep.assert_called_once()
        for code in (0, 500, 403):
            with patch.object(api, "_request", side_effect=TelegramError(code)) as request:
                with self.assertRaises(TelegramError):
                    api.call("copyMessage")
                self.assertEqual(request.call_count, 1)

    def test_poller_conflict_and_offset(self):
        api = Fake()
        events = [{"update_id": 173}]
        with patch.object(api, "call", side_effect=[events, TelegramError(409)]) as poll:
            with patch("service.ready"), patch("contact.Contact.dispatch") as dispatch:
                with self.assertRaises(TelegramError):
                    store = Store(":memory:", BOT, OWNER)
                    self.addCleanup(store.db.close)
                    service.poll(api, Contact(api, store, OWNER))
            dispatch.assert_called_once_with(events[0])
            self.assertNotIn("offset", poll.call_args_list[0].kwargs)
            self.assertEqual(poll.call_args_list[1].kwargs["offset"], 174)


class ActivationTest(unittest.TestCase):
    def simulate(self, choice):
        script = runpy.run_path(str(Path(__file__).with_name("activate")))
        launch = script["activate"]
        api = Fake()
        api.identify = lambda: ({"id": BOT, "username": "custom_bot"}, {"url": "set", "pending_update_count": 4})

        def mock_call(method, **kw):
            if method == "getWebhookInfo":
                return {"url": ""}
            return Fake.call(api, method, **kw)

        api.call = mock_call
        commands = []
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "config"
            def ctl(*args, **kw):
                commands.append(args[0])
                return 0
            with patch.dict(launch.__globals__, Telegram=lambda _: api, admin=lambda *args: OWNER,
                            install_unit=lambda: None, systemctl=ctl), patch("getpass.getpass", return_value=KEY), \
                 patch("builtins.input", return_value=choice), patch("builtins.print"):
                launch(conf, system=True)
            if choice == "start":
                self.assertEqual(conf.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(conf.read_text())["owner"], OWNER)
            else:
                self.assertFalse(conf.exists())
        return api, commands

    def test_stop_before_takeover(self):
        api, commands = self.simulate("")
        self.assertFalse(commands)
        self.assertFalse(api.of("deleteWebhook"))
        self.assertFalse(api.of("setMyCommands"))

    def test_preserve_pending_updates(self):
        api, commands = self.simulate("start")
        self.assertEqual(api.of("deleteWebhook"), [{"drop_pending_updates": False}])
        self.assertEqual(len(api.of("setMyCommands")), 2)
        self.assertLess(commands.index("start"), commands.index("enable"))
        self.assertFalse(api.of("sendMessage"))


if __name__ == "__main__":
    unittest.main()
