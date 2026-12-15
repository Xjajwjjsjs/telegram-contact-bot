"""Small synchronous Telegram client. No URLs, tokens or update payloads in logs."""
import http.client
import json
import re
import ssl
import time

TOKEN = re.compile(r"[1-9][0-9]{4,15}:[a-zA-Z0-9_-]{30,64}")


class TelegramError(Exception):
    def __init__(self, code, retry_after=0):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after

    @property
    def uncertain(self):
        return self.code == 0 or self.code >= 500


class Telegram:
    def __init__(self, token):
        if not TOKEN.fullmatch(token):
            raise ValueError("Token 格式无效")
        self._token = token
        self._context = ssl.create_default_context()

    def _request(self, method, args):
        # Do not follow redirects or use proxy settings inherited from the host.
        conn = http.client.HTTPSConnection("api.telegram.org", timeout=42 if method == "getUpdates"
                                         else 15, context=self._context)
        try:
            conn.request("POST", f"/bot{self._token}/{method}",
                         json.dumps(args, ensure_ascii=False).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            body = json.loads(response.read())
            if not body["ok"]:
                raise TelegramError(int(body.get("error_code", response.status)),
                                    int(body.get("parameters", {}).get("retry_after", 0)))
            return body["result"]
        except (OSError, http.client.HTTPException, KeyError, ValueError, TypeError, AttributeError):
            raise TelegramError(0) from None
        finally:
            conn.close()

    def call(self, method, **args):
        try:
            return self._request(method, args)
        except TelegramError as exc:
            # Only a definite rate-limit rejection is safe to repeat here.
            if exc.code != 429 or not 0 < exc.retry_after <= 30:
                raise
            time.sleep(exc.retry_after + 0.2)
            return self._request(method, args)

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
