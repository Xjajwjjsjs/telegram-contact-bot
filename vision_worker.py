"""Short-lived unprivileged image worker. Reads one bounded image from stdin."""
import json
from pathlib import Path
import resource
import shutil
import subprocess
import sys


def limits():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (256 << 20, 256 << 20))
        # Prohibit new sockets in the decoder and its OCR child if libseccomp
        # is available. The only intentional I/O is stdin/stdout and local libs.
        import ctypes as c
        try:
            libc = c.CDLL("libc.so.6")
            sec = c.CDLL("libseccomp.so.2")
        except OSError:
            return
        if libc.prctl(38, 1, 0, 0, 0):
            raise OSError()
        sec.seccomp_init.restype = c.c_void_p
        ctx = c.c_void_p(sec.seccomp_init(0x7fff0000))
        if not ctx:
            raise OSError()
        for name in (b"socket", b"connect"):
            nr = sec.seccomp_syscall_resolve_name(name)
            if nr < 0 or sec.seccomp_rule_add(ctx, 0x50001, nr, 0):
                raise OSError()
        if sec.seccomp_load(ctx):
            raise OSError()
        sec.seccomp_release(ctx)


def inspect(data):
    from io import BytesIO
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 6000000
    with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
        w, h = source.size
        if max(w, h) > 8192 or w * h > Image.MAX_IMAGE_PIXELS:
            raise ValueError()
        source.draft("L", (1100, 1100))
        source.thumbnail((1280, 1280))
        image = ImageOps.exif_transpose(source).convert("L")
    tiny = image.resize((9, 8)).tobytes()
    shape = sum((tiny[i] < tiny[i+1]) << (i-i//9) for i in range(72) if i % 9 < 8)
    codes, text, parts = [], "", []
    try:
        import zxingcpp
        codes = [b.text[:1024] for b in zxingcpp.read_barcodes(
            image, formats=zxingcpp.BarcodeFormat.QRCode)[:4]]
        parts.append("qr")
    except (ImportError, ValueError, RuntimeError, TypeError):
        pass
    if shutil.which("tesseract"):
        # OCR only sees a freshly serialized grayscale raster, never the source
        # file or QR contents. Ignore metadata, links and additional frames.
        raster = f"P5\n{image.width} {image.height}\n255\n".encode() + image.tobytes()
        try:
            out = subprocess.run(["tesseract", "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "11"],
                                 input=raster, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=2.4, check=True)
            text = out.stdout[:16384].decode("utf-8", "ignore")[:4096]
            parts.append("ocr")
        except (OSError, subprocess.SubprocessError):
            pass
    return {"codes": codes, "text": text, "shape": f"{shape:016x}",
            "status": "+".join(parts) or "pixels"}


if __name__ == "__main__":
    try:
        limits()
        sys.path.insert(0, str(Path(__file__).resolve().parent / ".vision/packages"))
        payload = sys.stdin.buffer.read(3 * 1024 * 1024 + 1)
        if len(payload) > 3 * 1024 * 1024:
            raise ValueError()
        print(json.dumps(inspect(payload)))
    except Exception:
        sys.exit(1)
