"""Shared Telegram buttons, time labels and custom emoji fallback."""
from datetime import datetime, timedelta, timezone

from telegram_api import ROLES, TelegramError

TZ = timezone(timedelta(hours=8))


def label(number):
    return f"#{number:04d}"


def date(stamp):
    return datetime.fromtimestamp(stamp, TZ).strftime("%m/%d %H:%M") if stamp else "暂无"


def btn(title, data, role="", style=""):
    return title, data, role, style


class UI:
    def __init__(self, api, icons):
        self.api, self.icons = api, icons
        self.rich = True

    def keyboard(self, rows):
        def render(b):
            title, data, role, style = b
            item = {"text": title, "callback_data": data}
            if style:
                item["style"] = style
            if self.rich and self.icons.get(role):
                item["icon_custom_emoji_id"] = self.icons[role]
            elif role:
                item["text"] = ROLES[role][0] + " " + title
            return item
        return {"inline_keyboard": [[render(b) for b in row] for row in rows]}

    def request(self, method, fields, rows=None, heading=""):
        def render():
            args = fields.copy()
            if heading:
                icon = ROLES[heading][0]
                if self.rich and self.icons.get(heading):
                    icon = f'<tg-emoji emoji-id="{self.icons[heading]}">{icon}</tg-emoji>'
                args["text"] = icon + "  " + args["text"]
            if rows:
                args["reply_markup"] = self.keyboard(rows)
            return args
        try:
            return self.api.call(method, **render())
        except TelegramError as exc:
            # Never repeat an uncertain request. Retry a rejected enhanced card
            # only when it actually contained a custom icon.
            rich = self.rich and (self.icons.get(heading) or any(
                self.icons.get(b[2]) for row in rows or [] for b in row))
            if not rich or exc.code != 400:
                raise
            self.rich = False
            try:
                return self.api.call(method, **render())
            except TelegramError:
                self.rich = True
                raise

    def send(self, uid, text, rows=None, heading="", **args):
        data = self.request("sendMessage", {"chat_id": uid, "text": text, "parse_mode": "HTML",
                            "link_preview_options": {"is_disabled": True}, **args}, rows, heading)
        return data["message_id"]
