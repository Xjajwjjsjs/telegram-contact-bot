"""Optional, local-only image inspection. The bot process never decodes untrusted images."""
from dataclasses import dataclass
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

from telegram_api import TelegramError

MAX_BYTES = 3 * 1024 * 1024
RUNTIME = Path(__file__).resolve().parent / ".vision"


@dataclass(frozen=True)
class Scan:
    text: str = ""
    codes: tuple = ()
    shape: str = ""
    status: str = "none"


def candidate(msg):
    live = msg.get("live_photo")
    photos = msg.get("photo") or (live.get("photo") if isinstance(live, dict) else [])
    if isinstance(photos, list):
        usable = [p for p in photos if isinstance(p, dict) and p.get("file_id")
                  and p.get("file_size", 0) <= MAX_BYTES and p.get("height", 0) * p.get("width", 0) <= 6000000]
        if usable:
            return max(usable, key=lambda p: p.get("width", 0) * p.get("height", 0))
    for field in ("document", "animation", "video", "video_note", "sticker"):
        item = msg.get(field)
        if not isinstance(item, dict):
            continue
        if field == "document" and item.get("mime_type") in ("image/jpeg", "image/png", "image/webp"):
            if item.get("file_size", 0) <= MAX_BYTES:
                return item
        thumb = item.get("thumbnail")
        if isinstance(thumb, dict) and thumb.get("file_size", 0) <= MAX_BYTES:
            return thumb
    return {}


def scan_bytes(data):
    if not data or len(data) > MAX_BYTES:
        return Scan(status="size")
    # Pass pixels via a pipe and allowlist the environment. No config, network
    # client, bot token, update or filesystem path is passed to either decoder.
    env = {"PATH": os.defpath, "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "1",
           "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1"}
    if (RUNTIME / "usr/bin/tesseract").is_file():
        env["PATH"] = str(RUNTIME / "usr/bin") + os.pathsep + os.defpath
        env["LD_LIBRARY_PATH"] = str(RUNTIME / "usr/lib" / (getattr(sys.implementation, "_multiarch", "")))
        env["TESSDATA_PREFIX"] = str(RUNTIME / "usr/share/tesseract-ocr/5/tessdata")
    try:
        r = subprocess.run([sys.executable, "-IB", str(Path(__file__).with_name("vision_worker.py"))],
                           input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env=env, timeout=3.5, check=True)
        output = json.loads(r.stdout)
        return Scan(output["text"], tuple(output["codes"]), output["shape"], output["status"])
    except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError):
        return Scan(status="unavailable")


def inspect_media(api, msg):
    photo = candidate(msg)
    if not photo.get("file_id"):
        document = msg.get("document") or {}
        image = msg.get("photo") or msg.get("live_photo") or (
            isinstance(document, dict) and str(document.get("mime_type", "")).startswith("image/"))
        return Scan(status="size" if image else "none")
    if not hasattr(api, "download_image"):
        return Scan(status="unavailable")
    if not (RUNTIME / "packages/PIL").is_dir() and importlib.util.find_spec("PIL") is None:
        return Scan(status="unavailable")
    try:
        return scan_bytes(api.download_image(photo["file_id"], MAX_BYTES))
    except TelegramError:
        return Scan(status="unavailable")
