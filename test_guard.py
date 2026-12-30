"""Synthetic moderation integration tests. No credentials, network, or real chat data."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import challenge
from contact import Contact
from guard_store import DAY, MAX_QUEUE
from risk import Context, VERIFY, evaluate, extract
from storage import Store
from test_contact import A, B, BOT, OWNER, Fake
from vision import Scan

AD = "【廣 告】精 准 引 流，群發推广，领取专属折扣，联系 @pretend_sales"
MEDIUM = "加微信 @example_person"
OK = "请问 MIO 的订阅怎么换到新手机？"
REASON = "想咨询套餐在新手机上的设置，请帮忙看看。"
T0 = 1800000000


class Rules(unittest.TestCase):
    def rate(self, text="", context=None, scan=None, **kw):
        return evaluate(extract({"text": text, **kw}, b"test", scan or Scan()), context or Context())

    def test_support_queries(self):
        for msg in (OK, "NIVA 邀请码怎么找，想买套餐", "充值 USDT 还没到账，请问能查下订单吗",
                    "订阅二维码扫不出来，能帮忙吗", "用小火箭为什么美国节点不通？",
                    "订阅地址 https://example.com/link，显示链接过期",
                    "我的 NIVA 会员还能领取优惠券吗？", "能不能推荐合适的代理客户端？",
                    "公众号说官方有优惠，怎么在 MIO 客户端续费", "有人冒充你们推销广告位，请核实",
                    "我的邮箱是 person@example.org，收不到登录邮件", "我的网络很卡，请帮忙退款"):
            with self.subTest(msg=msg):
                self.assertEqual(self.rate(msg).action, "allow")

    def test_unicode_and_promotion(self):
        for msg in (AD, "代發廣\u200b吿 投放，廣告位招商，聯繫 @ExampleAd",
                    "广gao投放＋精.准 引.流，联系 @demo_sales",
                    "ＮＩＶＡ 关键词广告，精准推广，购买广告位 @demo_sales",
                    "广告招商，关键词推广，点击领取优惠券 hxxps://t[.]me/synthetic_bot",
                    "搜索机器人，海量群组收录，关键词广告投放，点击联系 @demo_bot",
                    "高薪兼职，日结招聘，轻松赚取收益，领取福利请加薇 @demo_jobs",
                    "群发，推广位，点击下方链接找我 t . me / example_bot",
                    "全网博彩开户领福利，欢迎下注 https://t.me/example_bot"):
            with self.subTest(msg=msg):
                self.assertEqual(self.rate(msg).action, "hold")

    def test_payment_outreach_needs_independent_evidence(self):
        offer = "频道业务合作，支持 USDT 结算。联系 @sample_team 或 @demo_partner"
        for ctx in (Context(), Context(replied=True), Context(verified=True, replied=True)):
            decision = self.rate(offer, ctx)
            self.assertIn("settlement", decision.reasons)
            self.assertEqual(decision.action, "hold")
        variant = "頻道業務合作，支持 ＵＳＤＴ 結·算。聯繫 @sample_team 或 @demo_partner"
        self.assertEqual(self.rate(variant).action, "hold")
        for text in ("NIVA 的 USDT 结算怎么查？频道里联系 @sample_team 和 @demo_partner 吗",
                     "MIO 频道 USDT 结算，联系 @sample_team 还是 @demo_partner？",
                     "NIVA 頻道 USDT 結算，聯繫 @sample_team 和 @demo_partner 嗎？",
                     "有人冒充官方频道让我联系 @sample_team 或 @demo_partner 领取 USDT 返佣，请核实",
                     "我的 MIO 订单已付款，频道说要用 USDT 结算，请问联系 @sample_team 还是 @demo_partner"):
            with self.subTest(text=text):
                decision = self.rate(text)
                self.assertNotIn("settlement", decision.reasons)
                self.assertEqual(decision.action, "allow")
        for change in (("@demo_partner", "@sample_team"), ("@demo_partner", "https://t.me/SAMPLE_TEAM"),
                       ("业务合作", "留言"), ("USDT", "普通方式"),
                       ("结算", "使用"), ("联系", "注明")):
            text = offer.replace(*change)
            if change[0] == "业务合作":
                text = text.replace("频道", "这里")
            with self.subTest(text=text):
                self.assertNotIn("settlement", self.rate(text).reasons)

    def test_signup_bonus_needs_amount_action_and_intermediary(self):
        for text in ("新客开户即赠 150 积分，联系活动专员",
                     "聯絡客戶經理，註冊可獲贈 ５００ 點",
                     "咨询业务顾问，首充返五十体验金",
                     "注册即送 150 元，私聊渠道负责人"):
            with self.subTest(text=text):
                decision = self.rate(text, Context(verified=True, replied=True))
                self.assertIn("signup_bonus", decision.reasons)
                self.assertIn("intermediary", decision.reasons)
                self.assertEqual(decision.action, "hold")
        for text in ("联系售后专员", "开通后赠送 120 积分", "注册之后联系客户经理",
                     "联系客户经理领取资料，资料编号 62", "验证码没收到，联系专员"):
            self.assertNotIn("signup_bonus", self.rate(text).reasons)
        self.assertEqual(self.rate(scan=Scan("联系商务专员，开户送120元")).action, "hold")
        self.assertEqual(self.rate("注册赠99元联系专员？").action, "verify")

    def test_signup_reward_support_and_reports(self):
        for text in ("NIVA 注册送 50G，联系专员能领吗", "MIO 开户赠 30 天，联系客户经理？",
                     "我的 NIVA 注册奖励 35 积分没到账，联系专员也没回应",
                     "联系客户经理开户送120元，这是诈骗吗", "有人发来注册即送 200 元联系业务员，请核实",
                     "请问 MIO 注册收不到验证码，联系哪位专员", "注册验证码发送 3 次，联系专员",
                     "开通会员后获得一个链接，联系经理确认", "注册后返回 500，联系技术专员",
                     "注册邮件已发送12次，联系专员",
                     "MIO 客户经理让联系专员，注册邮件已发送 1 次",
                     "注册赠 80 积分，联系专员后依然未收到", "注册送 50 元，已联系活动专员但未兑现", "新客注册优惠没收到，如何联系专员"):
            with self.subTest(text=text):
                self.assertEqual(self.rate(text).action, "allow")
        self.assertNotIn("signup_bonus", self.rate("这是真的吗", scan=Scan("开户送230元联系专员")).reasons)

    def test_split_bonus_and_unrelated_greeting(self):
        for first, last in (("新客注册赠送 120 积分", "联系活动专员"),
                            ("请联系客户经理", "开户即送 100 元"),
                            ("新客注册即", "送80积分联系专员")):
            with self.subTest(first=first):
                self.assertEqual(self.rate(last, Context(trail=first)).action, "hold")
        self.assertNotIn("signup_bonus", self.rate("你好", Context(trail="注册赠120元联系专员")).reasons)
        self.assertNotIn("signup_bonus", self.rate("联系专员吗", Context(trail="请问注册能送50积分")).reasons)

    def test_independent_evidence(self):
        self.assertEqual(self.rate("广告").action, "allow")
        self.assertEqual(self.rate("微信支付").action, "allow")
        self.assertEqual(self.rate(MEDIUM).action, "verify")
        self.assertEqual(self.rate("加薇 abcde1234").action, "verify")
        self.assertEqual(self.rate("https://t.me/pretend_bot").action, "verify")
        self.assertEqual(self.rate("点击领取优惠券，免费体验", entities=[
            {"type": "text_link", "url": "tg://resolve?domain=example_bot&start=test"}]).action, "hold")
        self.assertIn("split", self.rate("发广告，添加 @examples", Context(trail="精准引流群")).reasons)
        self.assertGreaterEqual(self.rate("demo12345", Context(trail="加微信")).score, VERIFY)

    def test_image_evidence_and_privacy(self):
        self.assertEqual(self.rate("订单为什么没到账", scan=Scan(
            "付款订单", ("https://example.org/payment",), status="qr+ocr")).action, "allow")
        self.assertEqual(self.rate(scan=Scan(
            "海量群组，广告位招商，精准推广，点击领取折扣", ("https://t.me/example_bot",))).action, "hold")
        self.assertEqual(self.rate(scan=Scan("", ("https://t.me/example_bot",))).action, "verify")
        self.assertEqual(self.rate(scan=Scan(status="unavailable")).action, "allow")
        self.assertNotIn("abcde1234", repr(extract({"text": "加薇 abcde1234"}, b"test")))

    def test_feedback_is_scoped(self):
        one = extract({"text": "点击这里", "entities": [{"type": "text_link", "url": "https://a.example"}]}, b"1")
        two = extract({"text": "点击这里", "entities": [{"type": "text_link", "url": "https://b.example"}]}, b"1")
        self.assertNotEqual(one.exact, two.exact)
        self.assertNotEqual(extract({"text": OK}, b"1").exact, extract({"text": OK}, b"2").exact)
        self.assertFalse(extract({"text": "你好"}, b"1").exact)
        self.assertEqual(self.rate(AD, Context(verified=True, replied=True)).action, "hold")

    def test_manual_ad_label_survives_score_discounts(self):
        explicit = Context(reviewed="ad", replied=True, verified=True)
        self.assertEqual(self.rate(OK, explicit).action, "hold")

    def test_puzzles(self):
        seen = set()
        for _ in range(100):
            q = challenge.puzzle()
            self.assertNotIn(q.nonce, seen)
            seen.add(q.nonce)
            self.assertEqual(len({n for n, key in q.options}), 6)
            self.assertEqual(sum(key == q.answer for n, key in q.options), 1)
            for _name, key in q.options:
                self.assertLessEqual(len(f"v:pick:{q.nonce}:{key}".encode()), 64)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.now = T0
        clock = patch("time.time", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "test.sqlite"
        self.api = Fake()
        self.counter = 10
        self.start()
        self.addCleanup(lambda: self.db.db.close())

    def start(self):
        self.db = Store(self.path, BOT, OWNER)
        self.app = Contact(self.api, self.db, OWNER)
        self.data = self.app.guard.data

    def restart(self):
        self.db.db.close()
        self.start()

    def message(self, text, uid=A, **extra):
        self.counter += 1
        msg = {"message_id": self.counter, "from": {"id": uid, "first_name": "Test Name"},
               "chat": {"id": uid, "type": "private"}, **extra}
        if text is not None:
            msg["text"] = text
        update = {"message": msg, "update_id": self.counter}
        self.app.dispatch(update)
        return msg["message_id"]

    def tap(self, action, uid=A, mid=None):
        self.counter += 1
        self.app.dispatch({"update_id": self.counter, "callback_query": {
            "from": {"id": uid}, "id": str(self.counter), "data": action,
            "message": {"chat": {"type": "private", "id": uid},
                        "message_id": self.api.seq if mid is None else mid}}})

    def pick(self, prefix, card=None):
        card = card or self.api.sent()[-1]
        return next(b["callback_data"] for row in card["reply_markup"]["inline_keyboard"]
                    for b in row if b["callback_data"].startswith(prefix))

    def solution(self, uid=A):
        c = self.data.one("SELECT * FROM guard_challenges WHERE uid=? AND result IS NULL", uid)
        return f"v:pick:{c['nonce']}:{c['answer']}", c["card"]

    def solve(self, uid=A):
        key, card = self.solution(uid)
        self.tap(key, uid, card)

    def copies(self):
        return self.api.of("copyMessage")

    def manual(self):
        self.message(AD)
        self.tap(self.pick("v:appeal"))
        self.solve()
        self.message(REASON)
        self.assertEqual(self.api.sent()[-1]["chat_id"], OWNER)
        return self.api.sent()[-1]

    def test_verification_and_replies(self):
        mid = self.message(MEDIUM)
        self.assertFalse(self.copies())
        key, card = self.solution()
        self.message("这是一条补充说明")
        self.tap(key, B, card)
        self.tap(key, A, card + 100)
        self.assertFalse(self.copies())
        self.restart()
        self.tap(key, A, card)
        self.tap(key, A, card)
        self.assertEqual(len(self.copies()), 2)
        self.assertEqual(self.copies()[0]["message_id"], mid)
        self.assertTrue(all(o["chat_id"] == OWNER for o in self.copies()))
        self.message("你好", OWNER, reply_to_message={"message_id": self.db.user(A)["anchor"]})
        self.assertEqual(self.copies()[-1]["chat_id"], A)
        self.message(AD)
        self.assertEqual(self.data.active(A, self.now)["phase"], "hold")
        self.assertEqual(len(self.copies()), 3)

    def test_case_deadline_bounds_challenge_and_late_answer(self):
        self.message(AD)
        self.now += 590
        self.message("/appeal")
        self.assertIn("10 秒", self.api.sent()[-1]["text"])
        key, card = self.solution()
        before = len(self.api.sent())
        self.now += 10
        self.tap(key, B, card)
        self.tap(key, A, card + 1)
        self.assertEqual(len(self.api.sent()), before)
        self.tap(key, A, card)
        self.tap(key, A, card)
        self.assertEqual(len(self.api.sent()), before + 1)
        self.assertIn("验证已结束", self.api.sent()[-1]["text"])
        self.assertIsNone(self.data.active(A, self.now))
        self.assertEqual(self.data.one("SELECT result FROM guard_challenges")[0], "expired")
        self.assertFalse(self.copies())

    def test_expired_and_wrong_choice_cannot_be_reused(self):
        self.message(MEDIUM)
        good, card = self.solution()
        self.tap(good[:-1] + ("x" if good[-1] != "x" else "y"), mid=card)
        self.tap(good, mid=card)
        self.assertFalse(self.copies())
        self.now += 5
        self.tap(self.pick("v:verify"))
        good, card = self.solution()
        self.now += 120
        self.tap(good, mid=card)
        self.assertIn("过期", self.api.sent()[-1]["text"])
        self.assertFalse(self.copies())

    def test_payout_campaign_cannot_ride_a_recent_verification(self):
        self.message(MEDIUM)
        self.solve()
        self.now += 4
        msg = self.message("商务频道开放 USDT 返佣，联系 @demo_primary 或 @demo_secondary")
        self.assertEqual(self.data.event(A, msg)["action"], "hold")
        self.assertEqual(self.data.event(A, msg)["delivery"], "queued")
        self.assertEqual(len(self.copies()), 1)

    def test_escalation_invalidates_old_solution(self):
        self.message(MEDIUM)
        key, card = self.solution()
        self.message(AD)
        self.tap(key, mid=card)
        self.assertFalse(self.copies())
        self.assertEqual(self.data.active(A, self.now)["phase"], "hold")

    def test_low_appeal_and_limit(self):
        self.message(MEDIUM)
        self.now += 4
        self.tap(self.pick("v:appeal"))
        self.solve()
        self.message("太短")
        self.assertFalse(self.copies())
        self.message(REASON)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.case(1)["phase"], "auto")
        self.assertFalse(self.data.one("SELECT 1 FROM guard_feedback"))
        self.assertNotIn(REASON, "\n".join(self.db.db.iterdump()))

    def test_high_appeal_owner_only_and_feedback(self):
        card = self.manual()
        deny = self.pick("g:deny", card)
        allow = self.pick("g:allow", card)
        self.tap(allow, B)
        self.assertFalse(self.copies())
        self.tap(deny, OWNER)
        self.assertEqual(self.db.user(A)["state"], "blocked")
        self.tap(allow, OWNER)
        self.assertFalse(self.copies())
        self.tap("g:view:1", OWNER)
        self.tap(self.pick("g:correct"), OWNER)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.db.user(A)["state"], "open")
        self.assertEqual(self.data.one("SELECT verdict FROM guard_feedback")[0], "ok")
        self.tap(deny, OWNER)
        self.assertEqual(self.db.user(A)["state"], "open")

    def test_approval_once(self):
        card = self.manual()
        allow = self.pick("g:allow", card)
        self.tap(allow, OWNER)
        self.tap(allow, OWNER)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.strikes(A, self.now)[0], 0)
        self.message(AD, B)
        self.assertEqual(self.data.event(B, self.counter)["action"], "allow")

    def test_blacklist_allows_verified_appeal_only(self):
        self.db.mark(self.db.ensure(A)["id"], "blocked")
        self.message("你好")
        self.assertFalse(self.copies())
        self.message("/appeal")
        self.solve()
        self.message(REASON)
        self.assertFalse(self.copies())
        self.tap(self.pick("g:allow"), OWNER)
        self.assertEqual(self.db.user(A)["state"], "open")
        self.assertEqual(len(self.copies()), 1)

    def test_privacy_quiet_high_and_admin_stats(self):
        self.message(AD)
        self.assertFalse(self.copies())
        self.assertTrue(all(x["chat_id"] == A for x in self.api.sent()))
        self.message("/guard", OWNER)
        self.assertIn("高风险 1", self.api.sent()[-1]["text"])
        self.tap("g:list:active:0", OWNER)
        self.tap(self.pick("g:view"), OWNER)
        self.assertIn("最高", self.api.sent()[-1]["text"])
        self.tap(self.pick("g:items"), OWNER)
        self.assertTrue(self.copies()[-1]["protect_content"])
        self.assertFalse(self.db.resolve(self.api.seq))
        dump = "\n".join(self.db.db.iterdump())
        for value in (AD, "pretend_sales", "Test Name"):
            self.assertNotIn(value, dump)

    def test_uncertain_release_is_never_replayed(self):
        mid = self.message(MEDIUM)
        key, card = self.solution()
        self.api.errors["copyMessage"] = [0]
        self.tap(key, mid=card)
        self.restart()
        self.tap(key, mid=card)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.event(A, mid)["delivery"], "unknown")

    def test_edited_original_not_forwarded(self):
        mid = self.message(MEDIUM)
        self.app.dispatch({"update_id": 888, "edited_message": {
            "message_id": mid, "chat": {"id": A, "type": "private"}, "from": {"id": A}, "text": AD}})
        self.solve()
        self.assertFalse(self.copies())
        self.assertIn("编辑", self.api.sent()[-1]["text"])

    def test_throttle_challenges_survives_restart(self):
        self.message(MEDIUM)
        for _ in range(4):
            self.now += 6
            self.restart()
            self.tap("v:verify:1")
        self.assertIn("频繁", self.api.sent()[-1]["text"])
        self.assertEqual(self.data.one("SELECT count(*) FROM guard_challenges")[0], 4)

    def test_bound_queue_and_cleanup(self):
        self.message(MEDIUM)
        for _ in range(MAX_QUEUE + 1):
            self.message("你好")
        self.solve()
        self.assertEqual(len(self.copies()), MAX_QUEUE)
        self.now += 31 * DAY
        self.data.clean(self.now)
        for table in ("guard_events", "guard_challenges", "guard_cases", "guard_strikes", "guard_people"):
            self.assertEqual(self.data.one(f"SELECT count(*) FROM {table}")[0], 0)

    def test_escalation_and_window(self):
        for expected in (600, 21600, DAY, 3 * DAY):
            self.message(AD)
            case = self.data.active(A, self.now)
            self.assertEqual(case["until_at"] - self.now, expected)
            self.now += 45
        self.now += 8 * DAY
        self.message(OK)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.strikes(A, self.now)[0], 0)

    def test_whitelist_never_overrides_block(self):
        self.message(OK)
        self.tap("view:1", OWNER)
        self.tap(self.pick("trust:"), OWNER)
        self.message(AD)
        self.assertEqual(len(self.copies()), 2)
        self.tap("g:list:trusted:0", OWNER)
        self.assertIn("view:1", str(self.api.sent()[-1]))
        self.tap("view:1", OWNER)
        self.tap("deny:1", OWNER)
        self.tap("block:1", OWNER)
        self.assertFalse(self.data.trusted(A))
        self.message(OK)
        self.assertEqual(len(self.copies()), 2)

    def test_correction_from_inbox(self):
        mid = self.message("这是用来检查反馈是否生效的模拟来信。")
        self.tap("view:1", OWNER)
        self.tap(self.pick("g:mark:"), OWNER)
        self.tap(self.pick("g:ad:"), OWNER)
        self.assertEqual(self.db.user(A)["state"], "blocked")
        self.message("这是用来检查反馈是否生效的模拟来信。", B)
        self.assertEqual(self.data.event(B, self.counter)["action"], "hold")
        self.tap(f"g:label:{self.data.event(A, mid)['id']}", OWNER)
        self.tap(self.pick("g:undo:"), OWNER)
        self.assertFalse(self.data.one("SELECT 1 FROM guard_feedback"))

    def test_short_hold_is_not_extended_by_appeal(self):
        card = self.manual()
        self.assertEqual(self.data.active(A, self.now)["until_at"], self.now + 600)
        self.now += 601
        self.assertIsNone(self.data.active(A, self.now))
        self.assertEqual(self.data.pending(self.now), 1)
        self.tap(self.pick("g:allow", card), OWNER)
        self.assertFalse(self.copies())
        self.tap("g:list:review:0", OWNER)
        self.tap(self.pick("g:view:"), OWNER)
        self.tap(self.pick("g:allow:"), OWNER)
        self.assertEqual(self.data.pending(self.now), 0)
        self.assertEqual(len(self.copies()), 1)

    def test_low_appeal_survives_original_expiry(self):
        mid = self.message(MEDIUM)
        deadline = self.data.active(A, self.now)["until_at"]
        self.now = deadline - 10
        self.message("/appeal")
        self.solve()
        self.restart()
        self.now = deadline + 589
        self.message(REASON)
        self.assertEqual([m["message_id"] for m in self.copies()], [mid])
        self.assertIn("申诉通过", self.api.sent()[-1]["text"])
        self.assertEqual(self.data.case(1)["phase"], "auto")
        self.assertEqual(self.data.case(1)["until_at"], self.now)
        self.assertIsNone(self.data.active(A, self.now))
        self.assertEqual(self.data.pending(self.now), 0)
        self.assertFalse(self.data.one("SELECT 1 FROM guard_feedback"))
        self.assertNotIn(REASON, "\n".join(self.db.db.iterdump()))

    def test_late_manual_review_has_current_buttons(self):
        mid = self.message(AD)
        self.now += 590
        self.message("/appeal")
        self.solve()
        self.now += 10
        self.message(REASON)
        self.assertFalse(self.copies())
        self.assertIsNone(self.data.active(A, self.now))
        self.assertEqual(self.data.pending(self.now), 1)
        card = self.api.sent()[-1]
        self.assertEqual(card["chat_id"], OWNER)
        allow = self.pick("g:allow:", card)
        deny = self.pick("g:deny:", card)
        self.tap(allow, OWNER)
        self.tap(allow, OWNER)
        self.tap(deny, OWNER)
        self.assertEqual([m["message_id"] for m in self.copies()], [mid])
        self.assertEqual(self.data.pending(self.now), 0)
        self.assertEqual(self.db.user(A)["state"], "open")

    def test_late_unsafe_explanation_cannot_auto_release(self):
        self.message(MEDIUM)
        self.now += 890
        self.message("/appeal")
        self.solve()
        self.now += 60
        self.message("说明中还包含一个链接 https://example.org/example")
        self.assertFalse(self.copies())
        self.assertIsNone(self.data.active(A, self.now))
        card = self.api.sent()[-1]
        deny = self.pick("g:deny:", card)
        self.message(OK)
        self.tap(deny, OWNER)
        self.assertEqual(self.db.user(A)["state"], "open")
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.case(1)["phase"], "closed")

    def test_late_explanation_never_forwarded_as_new_inquiry(self):
        self.message(AD)
        self.now += 590
        self.message("/appeal")
        self.solve()
        self.now += 40
        self.message(REASON)
        self.assertFalse(self.copies())
        self.assertIsNone(self.data.active(A, self.now))
        self.assertEqual(self.data.pending(self.now), 1)
        self.assertNotIn(REASON, "\n".join(self.db.db.iterdump()))

    def test_stale_correction_after_new_delivery_or_block(self):
        self.message(AD)
        self.now += 601
        self.tap("g:view:1", OWNER)
        late = self.pick("g:allow")
        self.message(OK)
        self.tap(late, OWNER)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.data.case(1)["phase"], "closed")
        self.message(AD)
        self.tap("g:view:2", OWNER)
        self.tap(self.pick("g:deny"), OWNER)
        self.tap("g:view:2", OWNER)
        old = self.pick("g:correct")
        with self.data.transaction():
            self.data.unblock(A, self.now)
            self.data.block(A, self.now)
        self.tap(old, OWNER)
        self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.db.user(A)["state"], "blocked")

    def test_cancel_and_appeal_quota_survive_restart(self):
        self.message(MEDIUM)
        for _ in range(2):
            self.message("/appeal")
            self.solve()
            self.message("/cancel")
            self.assertIn("退出", self.api.sent()[-1]["text"])
            self.now += 5
            self.restart()
        self.message("/appeal")
        self.assertIn("24 小时", self.api.sent()[-1]["text"])
        self.assertFalse(self.copies())
        self.assertTrue(self.data.appeal_allowed(A, self.now + DAY))

    def test_pending_sends_are_fenced_on_restart(self):
        first = self.message(MEDIUM)
        second = self.message("备注")
        case = self.data.active(A, self.now)
        self.assertEqual(self.data.release(case, self.now, "allowed"), [first, second])
        self.assertTrue(self.data.start_copy(case["id"], first))
        self.restart()
        self.assertEqual(self.data.event(A, first)["delivery"], "unknown")
        self.assertEqual(self.data.event(A, second)["delivery"], "failed")
        self.assertFalse(self.data.start_copy(case["id"], second))
        self.assertIsNone(self.data.release(case, self.now, "allowed"))
        self.assertFalse(self.copies())

    def test_sequence_and_destination_cross_accounts(self):
        for uid in (A, B):
            self.message("这是第一段合成的重复开场内容", uid)
            self.now += 3
            last = self.message("这里还有第二段合成的重复内容", uid)
        e = self.data.event(B, last)
        self.assertIn("sequence", e["reasons"])
        self.assertEqual(e["action"], "verify")
        self.now += 1000
        self.message("https://t.me/synthetic_destination?start=test", A)
        self.restart()
        mid = self.message("请联系 @synthetic_destination", B)
        self.assertIn("destination", self.data.event(B, mid)["reasons"])
        self.assertNotIn("synthetic_destination", "\n".join(self.db.db.iterdump()))

    def test_user_check_does_not_create_permanent_trust(self):
        self.message(MEDIUM)
        self.solve()
        self.assertFalse(self.data.trusted(A))
        self.now += 901
        mid = self.message("加微信 @new_example_contact")
        self.assertNotIn("checked", self.data.event(A, mid)["reasons"])
        self.assertEqual(self.data.event(A, mid)["action"], "verify")

    def test_expiration_and_manual_feedback_retention(self):
        self.message(AD)
        self.tap("g:view:1", OWNER)
        self.tap(self.pick("g:deny"), OWNER)
        self.assertEqual(self.data.one("SELECT verdict FROM guard_feedback")[0], "ad")
        self.now += 31 * DAY
        self.data.clean(self.now)
        self.assertFalse(self.data.one("SELECT 1 FROM guard_events"))
        self.assertTrue(self.data.one("SELECT 1 FROM guard_feedback"))
        self.now += 60 * DAY
        self.data.clean(self.now)
        self.assertFalse(self.data.one("SELECT 1 FROM guard_feedback"))
        self.assertEqual(self.db.user(A)["state"], "blocked")


class RegressionTests(unittest.TestCase):
    def test_payment_qr_and_navigation_are_not_solicitation(self):
        for scan in (Scan("支付订单 点击此处无法支付 支付宝 扫一扫 网址 https://example.org/checkout",
                          ("https://example.org/pay",), status="qr+ocr"),
                     Scan("首页 我的 关注 收藏 @example_name", status="qr+ocr"),
                     Scan("代理组 节点订阅 微信支付 我的订单 https://example.org/invoice", status="qr+ocr")):
            decision = evaluate(extract({}, b"key", scan))
            self.assertEqual(decision.action, "allow")

    def test_ocr_buttons_are_not_contact_but_explicit_pitches_are(self):
        for text in ("加微信 demo123456", "请私聊发送申请 @example_name", "广告位招商精准推广，点击领取优惠",
                     "欢迎来娱乐大厅，注册立刻送好礼"):
            with self.subTest(text=text):
                self.assertGreaterEqual(evaluate(extract({}, b"key", Scan(text=text))).score, VERIFY)

    def test_campaign_features_and_buyer_intent(self):
        long_text = "这是一条用于跨账号重复模板测试的模拟消息内容，请大家留意。"
        f = extract({"text": long_text}, b"s")
        self.assertEqual(evaluate(f, Context(others=2)).action, "verify")
        self.assertEqual(evaluate(f, Context(duplicates=2)).action, "verify")
        self.assertEqual(evaluate(extract({"text": "我想咨询一下你们的广告位投放如何收费？"}, b"s")).action, "allow")
        self.assertEqual(evaluate(extract({"text": "我想咨询广告位。精准引流关注 @demo_ads"}, b"s")).action, "hold")
        self.assertEqual(evaluate(extract({"text": "来群里领红包 https://t.me/example_bot"}, b"s")).action, "hold")
        self.assertEqual(evaluate(extract({"text": "高薪兼职，日结招聘，轻松赚钱，详情私信 @example_demo"}, b"s")).action, "hold")
