"""Single-owner private inbox for Telegram."""
import html
import logging
import re
import time
import unicodedata
from collections import OrderedDict, deque

from guard import GUARD, Guard
from interface import UI, btn, date, label
from telegram_api import ROLES, TelegramError

MEDIA = ("text", "photo", "video", "voice", "video_note", "audio", "sticker",
         "animation", "document", "live_photo")
FILTERS = {"open": "待回复", "replied": "已回复", "done": "已完成", "blocked": "黑名单"}
QUICK = (
    ("稍后回复", "收到啦，我先看一下，稍后回复你。"),
    ("补充信息", "请补充一下发生时间和具体情况。有截图的话，请先遮住个人信息和密钥。"),
    ("已处理", "已经处理好了，请再试一下。有问题可以直接在这里告诉我。"),
)
HELP = ("直接在这里写消息，也可以发图片、语音、视频或文件。\n"
        "你的留言会送达管理员的私人收件箱，回复也会出现在这里。\n\n"
        "请勿发送密码、验证码、私钥或未打码的付款凭证。")
PRIVACY = ("管理员可以看到你的 Telegram 显示名、用户名和留言。发送前请遮住敏感信息。\n\n"
           "为防广告，文字、图片和二维码在本机检查。数据库不保存正文、附件或姓名。"
           "短时上下文仅在内存处理。申诉说明和隔离原件可由管理员查看。\n\n"
           "回复关联和风险记录保留 30 天，人工标记的内容指纹最多 90 天。普通会话闲置 90 天清理。"
           "黑白名单保留至解除。Telegram 聊天记录由双方各自管理。")
ALIAS = {"home": "标题", "write": "写信", "progress": "进度", "privacy": "隐私", "done": "完成",
         "block": "拦截", "inbox": "收件箱", "back": "返回", "quick": "快捷回复"}


def display(sender):
    raw = " ".join(sender.get(k, "") for k in ("first_name", "last_name"))
    # Strip bidi controls and line breaks from untrusted names used on buttons.
    return " ".join("".join(c for c in raw if not unicodedata.category(c).startswith("C")).split())[:18] or "访客"


HOME = [[btn("写消息", "write", "write", "primary"), btn("查看进度", "progress", "progress", "success")],
        [btn("隐私说明", "privacy", "privacy")]]
BACK = [[btn("返回首页", "home", "back")]]
ADMIN = [[btn("打开收件箱", "list:open:0", "inbox", "primary"), btn("表情设置", "icons", "quick")], GUARD]


class RateLimit:
    """Bounded per-sender rolling windows. Throttle warnings too."""
    def __init__(self):
        self.users = OrderedDict()

    def check(self, uid):
        now = time.monotonic()
        times, notice = self.users.pop(uid, (deque(), -100.0))
        while times and times[0] <= now - 300:
            times.popleft()
        allowed = len(times) < 45 and (len(times) < 14 or now - times[-14] >= 30)
        warn = not allowed and now - notice >= 30
        if allowed:
            times.append(now)
        self.users[uid] = times, now if warn else notice
        if len(self.users) > 4096:
            self.users.popitem(last=False)
        return allowed, warn


class Contact:
    def __init__(self, api, store, owner, icons=None, *, username="", title=""):
        self.username = username.lower()
        self.title = html.escape(title.strip() or "双向联系")
        self.api, self.store, self.owner = api, store, owner
        self.defaults = icons or {}
        self.ui = UI(api, self.defaults | store.icons())
        self.limiter = RateLimit()
        self.albums = {}
        self.guard = Guard(self)

    def optional(self, method, **args):
        try:
            self.api.call(method, **args)
        except TelegramError as exc:
            logging.info("optional %s failed (%d)", method, exc.code)

    def dispatch(self, update):
        key = update["update_id"]
        if not self.store.claim(key):
            return
        try:
            self.handle(update)
        except TelegramError as exc:
            logging.warning("request failed (%d)", exc.code)
            self.store.finish(key, "unknown" if exc.uncertain else "rejected")
            if exc.code in (401, 409):
                raise
        else:
            self.store.finish(key, "done")

    def handle(self, update):
        query = update.get("callback_query")
        msg = query.get("message") if query else update.get("message") or update.get("edited_message")
        sender = (query or msg or {}).get("from", {})
        uid = sender.get("id")
        chat = (msg or {}).get("chat", {})
        if not uid or sender.get("is_bot") or chat.get("type") != "private" or chat.get("id") != uid:
            if query:
                self.optional("answerCallbackQuery", callback_query_id=query["id"], text="请在私聊里重新打开菜单。")
            return
        if query:
            self.optional("answerCallbackQuery", callback_query_id=query["id"])
        now = int(time.time())
        self.guard.data.clean(now)
        if "edited_message" in update:
            if uid != self.owner:
                self.guard.data.edited(uid, msg["message_id"])
            return
        if uid != self.owner:
            allowed, warn = self.limiter.check(uid)
            if not allowed:
                if warn:
                    self.ui.send(uid, "消息太密集了，这条没有送出。请稍后再发。")
                return
        if query:
            action = query.get("data", "")
            if uid == self.owner:
                self.admin_action(action, msg)
            elif action.startswith("v:"):
                self.guard.visitor_action(uid, action, msg["message_id"])
            elif action == "progress" and self.guard.status(uid, "/status", now):
                return
            elif self.guard.blocked(uid) and action != "privacy":
                self.guard.status(uid, "/status", now)
            else:
                self.visitor(uid, action, msg["message_id"])
            return
        text = msg.get("text", "")
        name = text.split(maxsplit=1)[0].lower() if text.startswith("/") else ""
        if self.username and name.endswith("@" + self.username):
            name = name.split("@")[0]
        if uid == self.owner and name == "/guard":
            self.guard.home(now)
            return
        if uid != self.owner:
            if name in ("/appeal", "/status", "/start") and self.guard.status(uid, name, now):
                return
            if (not name or name == "/cancel") and self.guard.explanation(uid, msg, now):
                return
        if name in ("/start", "/help", "/status", "/inbox", "/emoji", "/privacy"):
            if uid == self.owner:
                if name == "/inbox":
                    self.inbox("open", 0)
                elif name == "/emoji":
                    self.configure_icons(msg)
                else:
                    self.admin_home()
            else:
                self.visitor(uid, {"/status": "progress", "/privacy": "privacy"}.get(name, "home"))
            return
        if name and re.fullmatch(r"/[a-z0-9_]{1,32}(@\w+)?", name):
            self.ui.send(uid, "未识别的命令，没有转发。发送 /help 查看使用方式。")
            return
        if not any(k in msg for k in MEDIA):
            if any(k in msg for k in ("contact", "location", "venue", "poll", "dice", "game",
                                       "invoice", "paid_media", "widget", "story", "giveaway")):
                self.ui.send(uid, "这种消息不能转送，请改用文字、图片、语音或文件。")
            return
        if uid == self.owner:
            self.respond(msg)
        else:
            self.guard.incoming(msg, now)

    def visitor(self, uid, action, replace=None):
        def screen(text, rows, heading):
            if replace:
                try:
                    return self.ui.request("editMessageText", {
                        "chat_id": uid, "message_id": replace, "text": text, "parse_mode": "HTML",
                    }, rows, heading)
                except TelegramError as exc:
                    if exc.code != 400:
                        raise
            return self.ui.send(uid, text, rows, heading)

        if action == "home":
            screen(f"<b>{self.title}</b>\n\n" + HELP, HOME, "home")
        elif action == "write":
            self.ui.send(uid, "<b>想说些什么？</b>\n\n直接发送就好，支持文字和附件。",
                         heading="write", reply_markup={"force_reply": True,
                                                       "input_field_placeholder": "写下想说的话…"})
        elif action == "privacy":
            screen("<b>隐私说明</b>\n\n" + PRIVACY, BACK, "privacy")
        elif action == "progress":
            p = self.store.user(uid)
            if not p or not p["last_in"]:
                body = "还没有送达记录。直接写一条消息就可以开始。"
            else:
                title = {"open": "已送达，等待回复", "replied": "已收到回复", "done": "本次联系已完成"}[p["state"]]
                body = (f"<b>{label(p['id'])}  ·  {title}</b>\n\n"
                        f"最近送达　{date(p['last_in'])}\n最近回复　{date(p['last_out'])}\n"
                        "时间为北京时间。你可以随时继续发送消息。")
            screen("<b>联系进度</b>\n\n" + body, BACK, "progress")

    def admin_home(self):
        self.ui.send(self.owner, "<b>私人收件箱</b>\n\n"
                     "向左滑动一条来信，引用它发送回复。文字、语音、图片和文件都可以。\n"
                     "点击来信下方的访客名管理会话。单独发消息不会转给任何人。\n\n"
                     "👍 表示 Telegram 已接收，不代表对方已读。", ADMIN, "inbox")

    def configure_icons(self, msg):
        parts = msg.get("text", "").split()
        entities = [e for e in msg.get("entities", []) if e.get("type") == "custom_emoji"]
        note = ""
        if len(parts) > 1:
            role = parts[1].lower()
            if role == "reset":
                self.store.reset_icons()
                note = "已恢复 Telegram 默认图标。\n\n"
            elif role in ROLES and len(entities) == 1 and re.fullmatch(
                    r"[0-9]{1,20}", entities[0].get("custom_emoji_id", "")):
                self.store.set_icon(role, entities[0]["custom_emoji_id"])
                note = f"已更新「{ALIAS[role]}」。\n\n"
            else:
                note = "请指定下列位置，并附上一个会员表情。\n\n"
            self.ui.icons = self.defaults | self.store.icons()
            self.ui.rich = True
        roles = "\n".join(f"<code>{role}</code>　{title}" for role, title in ALIAS.items())
        self.ui.send(self.owner, "<b>自定义表情</b>\n\n" + note +
                     "发送 <code>/emoji home </code> 并在末尾插入一个会员表情。"
                     "用 /emoji reset 恢复默认。若账号不支持，自动显示普通表情。\n\n" +
                     roles, ADMIN, "home")

    def receipt(self, uid, mid):
        self.optional("setMessageReaction", chat_id=uid, message_id=mid,
                      reaction=[{"type": "emoji", "emoji": "👍"}], is_big=False)

    def failed(self, uid, exc):
        if exc.uncertain:
            text = "这次未能确认送达。为避免重复，机器人没有自动重发，请先核对会话。"
        elif exc.code == 403 and uid == self.owner:
            text = "未送出。对方已停用机器人，或 Telegram 限制了本次联系。"
        else:
            text = "未送出。请稍后重试，或改用普通文字、图片或文件。"
        self.optional("sendMessage", chat_id=uid, text=text)
        raise exc

    def receive(self, msg, *, released=False):
        uid, mid = msg["chat"]["id"], msg["message_id"]
        p = self.store.ensure(uid)
        n = p["id"]
        rows = [[btn(f"{label(n)} · {display(msg['from'])}", f"view:{n}"),
                 btn("回复", f"reply:{n}", "write", "primary")]]
        args = {"chat_id": self.owner, "from_chat_id": uid, "message_id": mid}
        try:
            result = self.ui.request("copyMessage", args, rows)
            if not result.get("message_id"):
                raise TelegramError(0)
        except TelegramError as exc:
            self.guard.data.finish(uid, mid, "unknown" if exc.uncertain else "failed")
            if released:
                raise
            self.failed(uid, exc)
        self.store.received(n, mid, result["message_id"])
        self.guard.data.finish(uid, mid, "delivered")
        if released:
            self.store.notified(n)
            return
        if time.time() - p["notified"] >= 600 or p["state"] != "open":
            self.store.notified(n)
            self.optional("sendMessage", chat_id=uid, disable_notification=True,
                          text=f"已送达管理员 · {label(n)}\n回复会发到这里。后续的 👍 表示已送达，不代表已读。用 /status 查看进度。")
        else:
            self.receipt(uid, mid)

    def respond(self, msg):
        mid = msg["message_id"]
        ref = msg.get("reply_to_message", {}).get("message_id")
        group = msg.get("media_group_id")
        now = time.monotonic()
        self.albums = {k: v for k, v in self.albums.items() if v[0] > now}
        if not ref and group in self.albums:
            ref = self.albums[group][1]
        p = self.store.resolve(ref) if ref else None
        if not p or not p["target"] or p["state"] == "blocked":
            self.ui.send(self.owner, "未送出。请引用一条有效来信，或从收件箱选择访客。", ADMIN)
            return
        if group:
            self.albums[group] = (now + 60, ref)
        try:
            result = self.api.call("copyMessage", chat_id=p["uid"], from_chat_id=self.owner,
                                   message_id=mid, reply_parameters={"message_id": p["target"],
                                                                  "allow_sending_without_reply": True})
            if not result.get("message_id"):
                raise TelegramError(0)
        except TelegramError as exc:
            self.failed(self.owner, exc)
        self.store.replied(p["id"], p["target"])
        self.guard.data.recent.pop(p["uid"], None)
        self.receipt(self.owner, mid)

    def inbox(self, state, page, replace=None):
        rows = []
        people = self.store.page(state, page * 6)
        for person in people[:6]:
            n = person["id"]
            rows.append([btn(f"{label(n)}　·　{date(person['last_in'])}　›", f"view:{n}")])
        nav = []
        if page:
            nav.append(btn("上一页", f"list:{state}:{page-1}"))
        if len(people) > 6:
            nav.append(btn("下一页", f"list:{state}:{page+1}"))
        if nav:
            rows.append(nav)
        tabs = [btn(title, f"list:{key}:0", "", "primary" if key == state else "")
                for key, title in FILTERS.items()]
        rows.extend([tabs[:2], tabs[2:], GUARD])
        info = "选择编号查看访客和回复方式。" if people else "这里暂时没有会话。"
        text = f"<b>私人收件箱  ·  {FILTERS[state]}</b>  /  {page+1}\n\n{info}"
        uncertain = self.store.uncertain()
        if uncertain:
            text += f"\n最近两天有 {uncertain} 次请求结果未确认，请核对聊天记录。"
        if replace:
            try:
                self.ui.request("editMessageText", {"chat_id": self.owner, "message_id": replace,
                                "text": text, "parse_mode": "HTML"}, rows, "inbox")
            except TelegramError as exc:
                if exc.code != 400:  # Tapping the currently selected tab is a no-op.
                    raise
        else:
            self.ui.send(self.owner, text, rows, "inbox")

    def card(self, p, body, rows, original=None, **kwargs):
        mid = self.ui.send(self.owner, f"<b>{label(p['id'])}</b>  ·  {body}", rows, **kwargs)
        self.store.route(mid, p["id"], original or p["original"])

    def detail(self, p):
        n = p["id"]
        who = "访客"
        try:
            chat = self.api.call("getChat", chat_id=p["uid"])
            who = html.escape(display(chat))
            if chat.get("username"):
                who += "  @" + html.escape(chat["username"])
        except TelegramError:
            pass
        status = FILTERS.get(p["state"], "")
        body = (f"{who}\n\n{status}  ·  最近来信 {date(p['last_in'])}\n"
                f"最近回复　{date(p['last_out'])}")
        if p["state"] == "blocked":
            rows = [[btn("解除拉黑", f"allow:{n}", "done", "success")]]
        else:
            rows = [[btn("回复", f"reply:{n}", "write", "primary"),
                     btn("快捷回复", f"quick:{n}", "quick")],
                    [btn("标为完成", f"done:{n}", "done", "success"),
                     btn("拉黑", f"deny:{n}", "block", "danger")]]
        if p["state"] != "blocked":
            trusted = self.guard.data.trusted(p["uid"])
            row = [btn("移出白名单" if trusted else "加入白名单",
                       f"{'untrust' if trusted else 'trust'}:{n}", "privacy")]
            event = self.guard.data.event(p["uid"], p["original"])
            if event:
                row.append(btn(f"检查 · {event['score']} 分", f"g:mark:{event['id']}", "progress"))
            rows.append(row)
        rows.append([btn("收件箱", "list:open:0", "inbox")])
        # A manually blocked visitor may never have had a delivered original.
        args = {"reply_parameters": {"message_id": p["anchor"], "allow_sending_without_reply": True}} if p["anchor"] else {}
        self.card(p, body, rows, **args)

    def admin_action(self, action, msg):
        mid = msg["message_id"]
        if action.startswith("g:"):
            self.guard.admin_action(action)
            return
        if action == "icons":
            self.configure_icons({})
            return
        match = re.fullmatch(r"list:(open|replied|done|blocked):([0-9]{1,7})", action)
        if match:
            # Only edit previous list messages, never turn a routed card into a list.
            replace = mid if "私人收件箱  ·  " in msg.get("text", "") and not self.store.resolve(mid) else None
            self.inbox(match[1], int(match[2]), replace)
            return
        match = re.fullmatch(r"(view|reply|done|deny|block|allow|trust|untrust|quick|preview[0-2]|send[0-2]):([0-9]{1,14})",
                             action)
        if not match:
            return
        act, n = match[1], int(match[2])
        p = self.store.person(n)
        if not p or (not p["last_in"] and p["state"] != "blocked"):
            self.ui.send(self.owner, "该会话已过期。", ADMIN)
            return
        if act == "view":
            self.detail(p)
            return
        route = self.store.resolve(mid)
        if not route or route["id"] != n:
            self.ui.send(self.owner, "此卡片已失效，请从收件箱重新选择。", ADMIN)
            return
        original = route["target"]
        if act == "allow" and p["state"] == "blocked":
            if not self.store.consume(mid):
                return
            with self.guard.data.transaction():
                self.guard.data.unblock(p["uid"], int(time.time()))
            self.ui.send(self.owner, f"{label(n)} 已解除拉黑。", ADMIN)
            return
        if p["state"] == "blocked":
            self.ui.send(self.owner, f"{label(n)} 已拉黑。", ADMIN)
            return
        if act == "reply":
            self.card(p, "请引用本条提示发送回复。", None, original,
                      reply_markup={"force_reply": True,
                                    "input_field_placeholder": f"回复 {label(n)}…"})
            return
        if original != p["original"]:
            self.ui.send(self.owner, "有更新的来信，请先查看最新会话。",
                         [[btn("查看最新来信", f"view:{n}", "progress", "primary")]])
            return
        cancel = [btn("返回会话", f"view:{n}", "back")]
        if act in ("trust", "untrust"):
            if not self.store.consume(mid):
                return
            self.guard.data.trust(p["uid"], act == "trust", int(time.time()))
            title = "已加入白名单" if act == "trust" else "已移出白名单"
            self.ui.send(self.owner, f"{label(n)} {title}。已隔离的留言仍需单独处理。", ADMIN)
        elif act == "done":
            self.store.mark(n, "done")
            self.ui.send(self.owner, f"{label(n)} 已完成。下次来信会重新进入待回复。", ADMIN)
        elif act == "deny":
            self.card(p, "确认拉黑这位访客？\n之后的消息将被拦截，访客仍可自助申诉。",
                      [[btn("确认拉黑", f"block:{n}", "block", "danger")], cancel])
        elif act == "block":
            if not self.store.consume(mid):
                return
            with self.guard.data.transaction():
                self.guard.data.block(p["uid"], int(time.time()))
            self.ui.send(self.owner, f"{label(n)} 已拉黑。可在收件箱的黑名单里恢复。", ADMIN)
        elif act == "quick":
            self.card(p, "选择一条回复进行预览。",
                      [[btn(t, f"preview{i}:{n}")] for i, (t, _) in enumerate(QUICK)] + [cancel])
        elif act.startswith("preview"):
            index = int(act[-1])
            self.card(p, "准备发送\n\n" + html.escape(QUICK[index][1]),
                      [[btn("确认发送", f"send{index}:{n}", "done", "success")], cancel])
        elif act.startswith("send"):
            if not self.store.consume(mid):
                return
            try:
                result = self.api.call("sendMessage", chat_id=p["uid"], text=QUICK[int(act[-1])][1],
                                       reply_parameters={"message_id": original,
                                                         "allow_sending_without_reply": True})
                if not result.get("message_id"):
                    raise TelegramError(0)
            except TelegramError as exc:
                self.failed(self.owner, exc)
            self.store.replied(n, original)
            self.guard.data.recent.pop(p["uid"], None)
            self.ui.send(self.owner, f"已回复 {label(n)}。", ADMIN)
