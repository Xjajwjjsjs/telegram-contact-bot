"""Private verification, appeals and owner-only quarantine controls."""
import html
import re
import time

from challenge import puzzle
from guard_store import CHALLENGE_TTL, DAY, MAX_QUEUE, GuardStore
from interface import btn, date, label
from risk import REASONS, VERIFY, evaluate, extract
from telegram_api import TelegramError
from vision import Scan, inspect_media

GUARD = [btn("防广告管理", "g:home", "privacy", "primary")]
BACK = [[btn("返回防广告管理", "g:home", "back")]]
PHASES = {"hold": "已隔离", "review": "待审申诉", "verify": "待验证", "verified": "已验证放行",
          "auto": "申诉自动放行", "allowed": "人工放行", "denied": "已封禁",
          "expired": "已到期", "closed": "已解除"}
SCANS = {"qr+ocr": "二维码和文字", "ocr": "仅文字", "qr": "仅二维码", "pixels": "仅图像指纹",
         "size": "图片超限或格式不支持", "unavailable": "识别不可用"}


def summary(event):
    if not event:
        return "管理员黑名单"
    return "、".join(REASONS[k] for k in event["reasons"].split(",") if k in REASONS) or "未发现明显风险"


def user_button(case, purpose):
    title = "自助申诉" if purpose == "appeal" else "重新验证"
    return btn(title, f"v:{purpose}:{case['id']}", "privacy", "primary")


class Guard:
    def __init__(self, app):
        self.app, self.ui, self.owner = app, app.ui, app.owner
        self.data = GuardStore(app.store)

    def blocked(self, uid):
        person = self.app.store.user(uid)
        return bool(person and person["state"] == "blocked")

    def status(self, uid, command, now):
        case = self.data.active(uid, now)
        if not case and self.blocked(uid):
            case = self.data.manual_case(uid, now)
        if not case:
            if command == "/appeal":
                self.ui.send(uid, "目前没有待处理的限制。之前未送达的消息可以重新发送。")
                return True
            return False
        if command == "/appeal" and case["phase"] != "review" and case["explain_until"] <= now:
            self.ask(case, "appeal", now)
        else:
            self.notice(case, now)
        return True

    def notice(self, case, now):
        uid = case["uid"]
        rows = [[user_button(case, "appeal")]]
        if case["phase"] == "review":
            body = "申诉已提交，请等待管理员处理。请勿重复发送。"
            if not case["manual"]:
                body += f"\n原限制至北京时间 {date(case['until_at'])}，到期后未送达的留言可重发。"
            rows = None
        elif case["explain_until"] > now:
            return self.explain(uid)
        elif case["manual"]:
            body = "当前联系已受限。若有误，可验证后提交申诉。"
        elif case["phase"] == "verify":
            body = "留言暂未送出。请完成验证，通过后会自动转送。"
            rows.insert(0, [user_button(case, "verify")])
        else:
            body = f"留言已暂时隔离，未送到收件箱。\n限制至北京时间 {date(case['until_at'])}。如有误，请自助申诉。"
        self.ui.send(uid, "<b>联系进度</b>\n\n" + body, rows, "privacy")
        self.data.db.execute("UPDATE guard_cases SET notice=? WHERE id=?", (now, case["id"]))

    def ask(self, case, purpose, now):
        uid = case["uid"]
        challenge = puzzle()
        result = self.data.issue(case, purpose, challenge, now)
        if result != "issued":
            self.ui.send(uid, {"closed": "这次验证已结束，请用 /status 查看进度。",
                               "limit": "24 小时内最多验证两次申诉，请稍后再试。",
                               "later": "验证请求较频繁，请稍后用 /status 继续。"}[result])
            return
        buttons = [btn(name, f"v:pick:{challenge.nonce}:{key}") for name, key in challenge.options]
        rows = [buttons[:3], buttons[3:]]
        if purpose == "verify":
            rows.append([user_button(case, "appeal")])
        title = "申诉验证" if purpose == "appeal" else "留言暂未送出，请验证"
        remaining = min(CHALLENGE_TTL, case["until_at"] - now)
        duration = f"{remaining} 秒" if remaining % 60 else f"{remaining // 60} 分钟"
        mid = self.ui.send(uid, f"<b>{title}</b>\n\n{challenge.question}\n\n{duration}内有效，只能选择一次。",
                           rows, "privacy")
        self.data.bind(challenge.nonce, mid)
        self.data.db.execute("UPDATE guard_cases SET notice=? WHERE id=?", (now, case["id"]))

    def explain(self, uid):
        self.ui.send(uid, "<b>请说明情况</b>\n\n10 分钟内直接发送 6 至 300 字，说明联系目的。"
                     "请勿填写密码、验证码或付款凭证。用 /cancel 退出。", heading="write")

    def visitor_action(self, uid, action, mid):
        now = int(time.time())
        case = self.data.active(uid, now)
        if not case and not action.startswith("v:pick:"):
            if action.startswith(("v:appeal:", "v:verify:")):
                self.ui.send(uid, "原记录已处理或到期。用 /status 查看进度，未送达的留言可以重新发送。")
            return
        retry = re.fullmatch(r"v:(verify|appeal):([0-9]{1,14})", action)
        if retry and int(retry[2]) == case["id"]:
            if case["explain_until"] > now or case["phase"] == "review":
                self.notice(case, now)
            else:
                self.ask(case, retry[1], now)
            return
        answer = re.fullmatch(r"v:pick:([A-Za-z0-9_-]{14}):([A-Za-z0-9_-]{12})", action)
        if not answer:
            return
        result, purpose = self.data.solve(uid, mid, answer[1], answer[2], now)
        if result == "invalid":
            return
        if not case:
            self.ui.send(uid, "这次验证已结束，请用 /status 查看进度。")
            return
        if result != "pass":
            text = "答案不正确。" if result == "wrong" else "这次验证已过期。"
            if case["phase"] != "verify":
                purpose = "appeal"
            self.ui.send(uid, text + "可以重新验证。", [[user_button(case, purpose)]], "privacy")
        elif purpose == "appeal":
            self.explain(uid)
        else:
            self.deliver(case, now, "verified")

    def explanation(self, uid, msg, now):
        case = self.data.active(uid, now)
        if not case or case["explain_until"] <= now:
            return False
        body = msg.get("text", "").strip()
        if body == "/cancel":
            self.data.db.execute("UPDATE guard_cases SET explain_until=0 WHERE id=?", (case["id"],))
            self.ui.send(uid, "已退出申诉。用 /status 查看进度。")
            return True
        if not 6 <= len(body) <= 300 or len(re.sub(r"[\W_]", "", body)) < 4 or body.startswith("/"):
            self.ui.send(uid, "请发送 6 至 300 字的文字说明，或用 /cancel 退出申诉。")
            return True
        explanation = extract(msg, self.data.secret)
        safe = (not explanation.links and not explanation.contacts and not explanation.forward
                and evaluate(explanation).score < VERIFY)
        result = self.data.appeal(case, msg["message_id"], now, safe)
        if result == "auto":
            self.deliver(self.data.case(case["id"]), now, "auto")
        elif result == "review":
            self.app.optional("sendMessage", chat_id=uid, text="申诉已收到，等待管理员审核。用 /status 查看进度。")
            self.detail(self.data.case(case["id"]), explanation=body)
        return True

    def incoming(self, msg, now):
        uid, mid = msg["chat"]["id"], msg["message_id"]
        if self.data.event(uid, mid):
            return
        p = self.app.store.user(uid)
        blocked = bool(p and p["state"] == "blocked")
        trusted = self.data.trusted(uid) and not blocked
        previous = self.data.active(uid, now)
        scan = Scan() if blocked or trusted else inspect_media(self.app.api, msg)
        f, d = self.data.assess(uid, {} if trusted or blocked else msg, now, scan, bool(p and p["last_out"]))
        event, case = self.data.record(uid, mid, now, f, d, blocked=blocked, trusted=trusted)
        if not case:
            self.app.receive(msg)
            return
        if event["delivery"] == "overflow":
            count = self.data.one("SELECT count(*) FROM guard_events WHERE case_id=? AND delivery='overflow'",
                                  case["id"])[0]
            if count == 1 or case["notice"] < now - 60:
                self.ui.send(uid, f"暂存已满（最多 {MAX_QUEUE} 条）。这条未送出，请先用 /status 处理。")
                self.data.db.execute("UPDATE guard_cases SET notice=? WHERE id=?", (now, case["id"]))
        elif not case["notice"] or (previous and previous["phase"] != case["phase"]):
            if case["phase"] == "verify":
                self.ask(case, "verify", now)
            else:
                self.notice(case, now)

    def deliver(self, case, now, phase):
        uid, cid = case["uid"], case["id"]
        items = self.data.release(case, now, phase)
        if items is None:
            return False
        sent = 0
        sender = {}
        if items:
            try:
                sender = self.app.api.call("getChat", chat_id=uid)
            except TelegramError as exc:
                if exc.code in (401, 409):
                    raise
        for mid in items:
            if not self.data.start_copy(cid, mid):
                continue
            msg = {"chat": {"id": uid}, "from": sender, "message_id": mid}
            try:
                self.app.receive(msg, released=True)
                sent += 1
            except TelegramError as exc:
                if exc.code in (401, 409):
                    raise
        skipped = self.data.one("""SELECT count(*) FROM guard_events WHERE case_id=?
                                   AND delivery IN ('overflow','edited')""", cid)[0]
        text = {"verified": "验证通过", "allowed": "管理员已解除限制", "auto": "申诉通过"}[phase]
        if sent:
            text += f"，已送达 {sent} 条留言"
        if sent < len(items):
            text += "。部分原件已失效或未能确认送达，请先核对后再补发"
        if skipped:
            text += f"。另有 {skipped} 条已编辑或超出暂存上限，请重新发送"
        self.app.optional("sendMessage", chat_id=uid, text=text + "。")
        return True

    def home(self, now):
        self.data.clean(now)
        counts, phases, labels = self.data.stats(now)
        pending = self.data.pending(now)
        unknown = self.data.one("""SELECT count(*) FROM guard_events
                                   WHERE delivery='unknown' OR (delivery='sending' AND stamp<?)""", now-600)[0]
        degraded = self.data.one("""SELECT count(*) FROM guard_events WHERE stamp>=?
                                    AND scan NOT IN ('none','qr+ocr')""", now - 7 * DAY)[0]
        text = (f"<b>防广告管理</b>　·　近 7 天\n\n"
                f"放行 {counts.get('allow', 0)}　白名单通过 {counts.get('trusted', 0)}\n"
                f"待验证来信 {counts.get('verify', 0)}　高风险 {counts.get('hold', 0)}\n"
                f"限制期拦截 {counts.get('limited', 0)}　黑名单拦截 {counts.get('blocked', 0)}\n\n"
                f"验证放行 {phases.get('verified', 0)}　申诉自动放行 {phases.get('auto', 0)}\n"
                f"人工标记广告 {labels.get('ad', 0)}　人工纠正 {labels.get('ok', 0)}\n"
                f"待审申诉 {pending}　送达未确认 {unknown}　图片识别不完整 {degraded}\n\n"
                "上半部分按来信计数，放行结果按记录计数。只有人工标记可参与同文判断。")
        rows = [[btn(f"待审申诉 · {pending}", "g:list:review:0", "write", "primary"),
                 btn("隔离区", "g:list:active:0", "privacy")],
                [btn("处理记录", "g:list:all:0", "progress"), btn("人工标记", "g:list:labels:0", "done")],
                [btn("白名单", "g:list:trusted:0", "done"), btn("黑名单", "list:blocked:0", "block")],
                [btn("收件箱", "list:open:0", "inbox")]]
        self.ui.send(self.owner, text, rows, "privacy")

    def listing(self, kind, page, now):
        titles = {"review": "待审申诉", "active": "隔离和验证", "all": "处理记录",
                  "labels": "人工标记", "trusted": "白名单"}
        rows = []
        if kind == "trusted":
            items = self.data.db.execute("""SELECT p.id,g.changed FROM guard_people g JOIN people p ON p.uid=g.uid
                                          WHERE g.trusted=1 ORDER BY g.changed DESC,p.id DESC LIMIT 7 OFFSET ?""",
                                         (page * 6,)).fetchall()
            for row in items[:6]:
                rows.append([btn(f"{label(row['id'])}  ·  {date(row['changed'])}  ›", f"view:{row['id']}")])
        elif kind == "labels":
            items = self.data.db.execute("""SELECT * FROM guard_feedback ORDER BY stamp DESC,event_id DESC
                                          LIMIT 7 OFFSET ?""", (page * 6,)).fetchall()
            for row in items[:6]:
                tag = "广告" if row["verdict"] == "ad" else "误判"
                rows.append([btn(f"{tag}　·　{date(row['stamp'])}　›", f"g:label:{row['event_id']}")])
        else:
            if kind == "review":
                items = self.data.pending(now, page)
            else:
                clause = {"active": "phase IN ('verify','hold','review') AND max(until_at,explain_until)>?",
                          "all": "changed<=?"}[kind]
                items = self.data.db.execute(f"""SELECT * FROM guard_cases WHERE {clause}
                                               ORDER BY changed DESC,id DESC LIMIT 7 OFFSET ?""",
                                             (now, page * 6)).fetchall()
            for row in items[:6]:
                status = PHASES[row["phase"]]
                rows.append([btn(f"{row['id']} · {status} · {row['peak']} 分 · {date(row['changed'])}",
                                 f"g:view:{row['id']}")])
        nav = []
        if page:
            nav.append(btn("上一页", f"g:list:{kind}:{page-1}"))
        if len(items) > 6:
            nav.append(btn("下一页", f"g:list:{kind}:{page+1}"))
        if nav:
            rows.append(nav)
        note = "选择记录查看详情。" if items else "暂无记录。"
        self.ui.send(self.owner, f"<b>{titles[kind]}　·　{page+1}</b>\n\n{note}", rows + BACK, "privacy")

    def detail(self, case, explanation=None):
        cid, uid = case["id"], case["uid"]
        # Sending the visitor's receipt can cross the original hold deadline.
        # Use the same clock and refreshed revision for the label and buttons.
        now = int(time.time())
        self.data.active(uid, now)
        case = self.data.case(cid)
        event = self.data.primary(cid)
        person = self.app.store.user(uid)
        queued, missing, unknown = self.data.one("""SELECT count(*) FILTER (WHERE delivery='queued'),
                  count(*) FILTER (WHERE delivery IN ('overflow','edited','failed')),
                  count(*) FILTER (WHERE delivery IN ('unknown','sending')) FROM guard_events WHERE case_id=?""", cid)
        who = label(person["id"]) if person else "新访客"
        text = (f"<b>{PHASES[case['phase']]}　·　记录 {cid}</b>\n\n{who}　·　{date(case['created'])}\n"
                f"最高 {case['peak']} 分　·　{summary(event)}\n"
                f"待转送 {queued}　未送达 {missing}　待核对 {unknown}")
        if event and event["scan"] in SCANS:
            text += "\n图片检查　" + SCANS[event["scan"]]
        buttons, version = [], case["version"]
        if explanation:
            # Plain text only. No HTML, automatic previews or clickable mentions.
            cleaned = "".join(ch for ch in explanation if ch.isprintable())
            text += "\n\n申诉说明\n<code>" + html.escape(cleaned) + "</code>"
        elif case["appeal_mid"]:
            buttons.append([btn("查看申诉说明", f"g:explain:{cid}", "write")])
        if event:
            buttons.append([btn("查看原件", f"g:items:{cid}:0", "progress")])
        actionable = self.data.reviewable(case, now)
        if actionable and case["phase"] != "denied":
            if not case["manual"]:
                text += f"\n限制期限　{date(case['until_at'])}"
            title = "纠正并补送" if case["phase"] == "expired" else "放行"
            buttons.insert(0, [btn(title, f"g:allow:{cid}:{version}", "done", "success"),
                               btn("维持封禁" if case["manual"] else "广告并封禁",
                                   f"g:deny:{cid}:{version}", "block", "danger")])
        elif actionable and case["phase"] == "denied":
            buttons.insert(0, [btn("纠正误判并放行", f"g:correct:{cid}:{version}", "done", "success")])
        if person and person["last_in"]:
            buttons.append([btn("查看会话", f"view:{person['id']}", "inbox")])
        self.ui.send(self.owner, text, buttons + BACK, "privacy", protect_content=True)

    def originals(self, case, index):
        cid = case["id"]
        rows = self.data.db.execute("""SELECT * FROM guard_events WHERE case_id=? AND delivery!='overflow'
                                     ORDER BY id LIMIT ?""", (cid, MAX_QUEUE)).fetchall()
        if index >= len(rows):
            return self.detail(case)
        e = rows[index]
        nav = []
        if index:
            nav.append(btn("上一条", f"g:items:{cid}:{index-1}"))
        if index+1 < len(rows):
            nav.append(btn("下一条", f"g:items:{cid}:{index+1}"))
        nav.append(btn("返回记录", f"g:view:{cid}", "back"))
        self.ui.send(self.owner, f"<b>原件 {index+1}/{len(rows)}　·　{e['score']} 分</b>\n\n"
                     f"{summary(e)}\n内容可能已更改，请勿打开可疑链接。", [nav], "privacy")
        self.preview(case["uid"], e["mid"])

    def preview(self, uid, mid):
        # Explicit owner-only inspection. Previews never create reply routes.
        try:
            self.app.api.call("copyMessage", chat_id=self.owner, from_chat_id=uid,
                              message_id=mid, protect_content=True, disable_notification=True)
        except TelegramError as exc:
            if exc.code in (401, 409):
                raise
            self.ui.send(self.owner, "暂时无法查看。原件可能已删除，或本次请求未确认。", BACK)

    def forwarded(self, event):
        eid = event["id"]
        text = f"<b>来信检查　·　{event['score']} 分</b>\n\n{summary(event)}"
        if event["scan"] in SCANS:
            text += "\n图片检查　" + SCANS[event["scan"]]
        text += "\n\n确认广告后会拦截该访客，并记录同文特征。"
        self.ui.send(self.owner, text, [[btn("确认广告并封禁", f"g:ad:{eid}", "block", "danger")]] + BACK,
                     "privacy")

    def review_label(self, row):
        eid = row["event_id"]
        verdict = "广告" if row["verdict"] == "ad" else "误判"
        p = self.app.store.user(row["uid"])
        who = label(p["id"]) if p else "访客"
        scope = "同文判断" if row["exact"] else "仅计入统计"
        rows = [[btn("撤销标记", f"g:undo:{eid}:{row['stamp']}", "back")]]
        if p and p["last_in"]:
            rows.append([btn("查看会话", f"view:{p['id']}", "inbox")])
        event = self.data.one("SELECT case_id FROM guard_events WHERE id=?", eid)
        if event and event[0]:
            rows.append([btn("查看处理记录", f"g:view:{event[0]}", "progress")])
        self.ui.send(self.owner, f"<b>{verdict}　·　{who}</b>\n\n{date(row['stamp'])}　·　{scope}\n"
                     "撤销只影响标记。解除封禁请在会话或处理记录中操作。", rows + BACK, "privacy")

    def admin_action(self, action):
        now = int(time.time())
        def stale():
            self.ui.send(self.owner, "记录已更新或过期，请重新查看。", BACK)

        if action == "g:home":
            return self.home(now)
        match = re.fullmatch(r"g:list:(review|active|all|trusted|labels):([0-9]{1,7})", action)
        if match:
            return self.listing(match[1], int(match[2]), now)
        m = re.fullmatch(r"g:(\w+):([0-9]{1,14})(?::([0-9]{1,14}))?", action)
        if not m:
            return
        op, number, version = m[1], int(m[2]), int(m[3] or -1)
        if op in ("label", "undo"):
            row = self.data.one("SELECT * FROM guard_feedback WHERE event_id=?", number)
            if not row:
                return stale()
            if op == "label":
                return self.review_label(row)
            if version != row["stamp"]:
                return stale()
            self.data.db.execute("DELETE FROM guard_feedback WHERE event_id=?", (number,))
            return self.ui.send(self.owner, "已撤销该标记。", BACK)
        if op in ("mark", "ad"):
            event = self.data.one("SELECT * FROM guard_events WHERE id=?", number)
            p = self.app.store.user(event["uid"]) if event else None
            if not p or p["original"] != event["mid"] or p["state"] == "blocked":
                return stale()
            if op == "mark":
                return self.forwarded(event)
            if self.data.one("SELECT 1 FROM guard_feedback WHERE event_id=? AND verdict='ad'", number):
                return stale()
            with self.data.transaction():
                self.data.feedback(event, "ad", now)
                self.data.block(event["uid"], now)
            return self.ui.send(self.owner, "已确认广告并封禁。可在人工标记和黑名单里管理。", BACK)
        case = self.data.case(number)
        if not case:
            return stale()
        if op == "view":
            return self.detail(case)
        self.data.active(case["uid"], now)
        case = self.data.case(number)
        if op == "items" and 0 <= version < MAX_QUEUE:
            return self.originals(case, version)
        if op == "explain" and case["appeal_mid"]:
            return self.preview(case["uid"], case["appeal_mid"])
        if case["version"] != version:
            return stale()
        if op in ("correct", "allow"):
            if (op == "correct") != (case["phase"] == "denied"):
                return stale()
            if not self.deliver(case, now, "allowed"):
                return stale()
            self.ui.send(self.owner, "已放行。若有原件未送达，可在处理记录中核对。", BACK)
        elif op == "deny":
            if not self.data.deny(case, now):
                return stale()
            if case["appeal_mid"]:
                self.app.optional("sendMessage", chat_id=case["uid"], text="本次申诉未通过，联系仍受限。")
            self.ui.send(self.owner, "已维持封禁。可在处理记录中纠正。", BACK)
