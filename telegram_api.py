"""Small synchronous Telegram client. No URLs, tokens or update payloads in logs."""
import http.client
import json
import logging
import re
import socket
import ssl
import time

TOKEN = re.compile(r"[1-9][0-9]{4,15}:[a-zA-Z0-9_-]{30,64}")


class TelegramError(Exception):
    def __init__(self, code, retry_after=0, *, unsent=False):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after
        self.unsent = unsent

    @property
    def uncertain(self):
        return not self.unsent and (self.code == 0 or self.code >= 500)


class Telegram:
    def __init__(self, token):
        if not TOKEN.fullmatch(token):
            raise ValueError("Token 格式无效")
        self._token = token
        self._context = ssl.create_default_context()

    def _delivery_connection(self, timeout):
        """Only reconnect while the HTTP request has not started."""
        for attempt, connect_timeout in enumerate((4, 10)):
            conn = http.client.HTTPSConnection("api.telegram.org", timeout=connect_timeout,
                                               context=self._context)
            try:
                conn.connect()
                conn.sock.settimeout(timeout)
                return conn
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                transient = (isinstance(exc, (ConnectionError, TimeoutError, ssl.SSLEOFError))
                             or isinstance(exc, socket.gaierror) and exc.errno == socket.EAI_AGAIN)
                retry = attempt == 0 and transient
                logging.warning("delivery connect failed (%s), %s", type(exc).__name__,
                                "reconnecting" if retry else "not submitted")
                if not retry:
                    raise TelegramError(0, unsent=True) from None
                time.sleep(0.2)

    def _request(self, method, args):
        # Do not follow redirects or use proxy settings inherited from the host.
        timeout = {"getUpdates": 42, "getFile": 3, "getMe": 7, "getWebhookInfo": 7}.get(method, 15)
        delivery = method in ("sendMessage", "copyMessage")
        conn = (self._delivery_connection(timeout) if delivery else
                http.client.HTTPSConnection("api.telegram.org", timeout=timeout, context=self._context))
        phase = "request"
        try:
            conn.request("POST", f"/bot{self._token}/{method}",
                         json.dumps(args, ensure_ascii=False).encode(),
                         {"Content-Type": "application/json"})
            phase = "response"
            response = conn.getresponse()
            body = json.loads(response.read())
            if not body["ok"]:
                raise TelegramError(int(body.get("error_code", response.status)),
                                    int(body.get("parameters", {}).get("retry_after", 0)))
            return body["result"]
        except (OSError, http.client.HTTPException, KeyError, ValueError, TypeError, AttributeError) as exc:
            if delivery:
                logging.warning("delivery %s failed (%s)", phase, type(exc).__name__)
            raise TelegramError(0) from None
        finally:
            conn.close()

    def call(self, method, **args):
        # Only the two read-only identity probes may be repeated on transport
        # failures. An uncertain write may already have reached Telegram.
        for attempt in range(3):
            try:
                return self._request(method, args)
            except TelegramError as exc:
                if exc.code == 429 and 0 < exc.retry_after <= 30:
                    time.sleep(exc.retry_after + 0.2)
                    return self._request(method, args)
                if method not in ("getMe", "getWebhookInfo") or not exc.uncertain or attempt == 2:
                    raise
                time.sleep(2**attempt)

    def download_image(self, file_id, limit):
        """Bounded Telegram-only download. Never follow links, redirects or proxy settings."""
        info = self._request("getFile", {"file_id": file_id})
        name = info.get("file_path", "")
        if (not re.fullmatch(r"[a-zA-Z0-9_/-]+[.][a-zA-Z0-9]{1,8}", name)
                or name.startswith("/") or info.get("file_size", 0) > limit):
            return b""
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=3, context=self._context)
        deadline = time.monotonic() + 4
        try:
            conn.request("GET", f"/file/bot{self._token}/{name}")
            response = conn.getresponse()
            if response.status != 200 or (response.length or 0) > limit:
                return b""
            data = bytearray()
            while len(data) <= limit and time.monotonic() < deadline:
                part = response.read1(min(65536, limit + 1 - len(data)))
                if not part:
                    return bytes(data) if not response.length else b""
                data.extend(part)
            return b""
        except (OSError, http.client.HTTPException, ValueError):
            raise TelegramError(0) from None
        finally:
            conn.close()

    def identify(self):
        bot = self.call("getMe")
        if (not bot.get("is_bot") or not re.fullmatch(r"[a-zA-Z0-9_]{1,32}", bot.get("username", ""))
                or str(bot.get("id")) != self._token.partition(":")[0]):
            raise ValueError("机器人身份校验未通过")
        return bot, self.call("getWebhookInfo")


# Use the bot's own list of Telegram icons. Each role independently falls back
# to a Unicode glyph if an appropriate icon isn't available.
ROLES = {
    "home": "💬✉📬💌🗨",
    "write": "✍📝✏🖊💬",
    "progress": "📨📩📬📊⏳",
    "privacy": "🔒🛡🔐",
    "done": "✅☑👍",
    "block": "🚫⛔🛑",
    "inbox": "📥📬📩📨",
    "back": "↩⬅🔙",
    "quick": "⚡💡✨",
}


def telegram_icons(api):
    try:
        stickers = api.call("getForumTopicIconStickers")
    except TelegramError:
        return {}
    available = {s.get("emoji", "").replace("\ufe0f", ""): s["custom_emoji_id"] for s in stickers
                 if re.fullmatch(r"[0-9]{1,20}", s.get("custom_emoji_id", ""))}
    return {role: next(available[g] for g in choices if g in available)
            for role, choices in ROLES.items() if any(g in available for g in choices)}
