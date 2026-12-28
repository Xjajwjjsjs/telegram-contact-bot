"""Single-process long polling. Only this unit reads updates after cutover."""
import fcntl
import json
import logging
import os
from pathlib import Path
import signal
import socket
import sys
import time

from contact import Contact
from storage import Store
from telegram_api import Telegram, TelegramError, telegram_icons

REJECT = 78
stopping = False


def stop(*_):
    global stopping
    stopping = True


def ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect("\0" + address[1:] if address.startswith("@") else address)
            sock.sendall(b"READY=1\nSTATUS=Polling Telegram")


def poll(api, app):
    offset, delay, first = None, 1, True
    while not stopping:
        args = {"allowed_updates": ["message", "callback_query", "edited_message"],
                "timeout": 0 if first else 25, "limit": 30}
        if offset is not None:
            args["offset"] = offset
        try:
            updates = api.call("getUpdates", **args)
        except TelegramError as exc:
            if exc.code in (401, 403, 404, 409):
                raise
            logging.warning("poll failed (%d), backing off", exc.code)
            time.sleep(max(delay, min(120, exc.retry_after)))
            delay = min(30, 2 * delay)
            continue
        if first:
            ready()
            logging.info("identity verified, polling started")
            first = False
        # After an empty response the preceding offset has been acknowledged.
        # Let Telegram select a fresh sequence after a long period of inactivity.
        if not updates:
            # Also discard ephemeral fragments during quiet periods.
            app.guard.data.clean(int(time.time()))
            offset = None
        delay = 1
        for update in updates:
            if stopping:
                break
            app.dispatch(update)
            offset = update["update_id"] + 1


def serve(folder, config):
    owner = config["owner"]
    if type(owner) is not int or not 0 < owner < 2**52:
        raise ValueError("invalid owner")
    api = Telegram(config["token"])
    bot, hook = api.identify()
    if hook["url"] or bot["id"] != config["bot_id"] or owner == bot["id"]:
        raise ValueError("bot or webhook mismatch")
    db = Store(folder / "contact.sqlite", bot["id"], owner)
    try:
        app = Contact(api, db, owner, telegram_icons(api),
                      username=bot["username"], title=bot.get("first_name", ""))
        poll(api, app)
    finally:
        db.db.close()


def main(local_dir=None):
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    os.umask(0o077)
    folder = local_dir or Path(os.environ["STATE_DIRECTORY"])
    cred = (local_dir / "config.json" if local_dir else
            Path(os.environ["CREDENTIALS_DIRECTORY"]) / "config")
    with (folder / "poll.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logging.error("another instance is already running")
            return REJECT
        try:
            serve(folder, json.loads(cred.read_text()))
        except TelegramError as exc:
            logging.error("Telegram failed (%d)", exc.code)
            return REJECT if exc.code in (401, 403, 404, 409) else 1
        except (KeyError, ValueError):
            logging.error("check identity, owner, webhook and local binding")
            return REJECT
        except Exception as exc:
            # Do not include exception messages or stack variables in the journal.
            logging.error("service failed (%s)", type(exc).__name__)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
