"""File boundary and media tests using generated inputs and a fake Telegram connection."""
import http.client
import io
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from telegram_api import Telegram, TelegramError
from test_contact import KEY
from vision import MAX_BYTES, RUNTIME, Scan, candidate, inspect_media, scan_bytes


class RequestTest(unittest.TestCase):
    @patch("telegram_api.time.sleep")
    def test_startup_reads_recover_without_retrying_writes(self, sleep):
        api = Telegram(KEY)
        for method in ("getMe", "getWebhookInfo"):
            with patch.object(api, "_request", side_effect=[TelegramError(0), TelegramError(502), True]) as call:
                self.assertTrue(api.call(method))
                self.assertEqual(call.call_count, 3)
            with patch.object(api, "_request", side_effect=TelegramError(0)) as call:
                with self.assertRaises(TelegramError):
                    api.call(method)
                self.assertEqual(call.call_count, 3)
        self.assertEqual(sleep.call_count, 8)
        for method, code in (("getMe", 401), ("getWebhookInfo", 403), ("getUpdates", 409),
                             ("copyMessage", 0), ("sendMessage", 503), ("answerCallbackQuery", 0)):
            with patch.object(api, "_request", side_effect=TelegramError(code)) as call:
                with self.assertRaises(TelegramError):
                    api.call(method)
                self.assertEqual(call.call_count, 1)


class MediaTest(unittest.TestCase):
    def test_select_best_bounded_variant(self):
        a = {"file_id": "small", "width": 300, "height": 400}
        b = {"file_id": "large", "width": 1200, "height": 900}
        c = {"file_id": "huge", "width": 12000, "height": 9000}
        d = {"file_id": "big", "file_size": MAX_BYTES + 1}
        self.assertEqual(candidate({"photo": [a, b, c, d]}), b)
        self.assertEqual(candidate({"live_photo": {"photo": [b, a]}}), b)
        self.assertEqual(candidate({"video": {"thumbnail": a}}), a)
        self.assertEqual(candidate({"document": {**d, "mime_type": "image/png", "thumbnail": b}}), b)
        self.assertFalse(candidate({"document": {"mime_type": "application/pdf", "file_id": "ignored"}}))

    def test_download_is_pinned_and_bounded(self):
        api = Telegram(KEY)
        response = Mock(status=200, length=0)
        response.read1.side_effect = [b"data", b""]
        with patch.object(api, "_request", return_value={"file_path": "photos/file_1.jpg"}), \
                patch.object(http.client, "HTTPSConnection") as connection:
            conn = connection.return_value
            conn.getresponse.return_value = response
            self.assertEqual(api.download_image("x", 4), b"data")
            self.assertEqual(connection.call_args.args[0], "api.telegram.org")
            self.assertEqual(conn.request.call_args.args[0], "GET")
            conn.close.assert_called_once()
            response.status = 302
            self.assertEqual(api.download_image("x", 4), b"")
            response.status = 200
            response.length = 50
            self.assertEqual(api.download_image("x", 4), b"")
            response.length = None
            response.read1.side_effect = [b"abcde"]
            self.assertEqual(api.download_image("x", 4), b"")
            response.read1.side_effect = TimeoutError()
            with self.assertRaises(TelegramError):
                api.download_image("x", 4)

    def test_bad_path_or_large_file_never_downloaded(self):
        api = Telegram(KEY)
        for meta in ({"file_path": "../../config.json"}, {"file_path": "http://example.org/image.jpg"},
                     {"file_path": "/image.jpg"}, {"file_path": "a.jpg", "file_size": MAX_BYTES+1}, {}):
            with patch.object(api, "_request", return_value=meta), \
                    patch.object(http.client, "HTTPSConnection") as connection:
                self.assertEqual(api.download_image("x", MAX_BYTES), b"")
                connection.assert_not_called()

    def test_no_secrets_sent_to_child(self):
        with patch.dict("os.environ", {"TOKEN": "not-for-workers", "CREDENTIALS_DIRECTORY": "/private"}), \
                patch("vision.subprocess.run", side_effect=subprocess.TimeoutExpired("test", 3)) as run:
            self.assertEqual(scan_bytes(b"broken").status, "unavailable")
            env = run.call_args.kwargs["env"]
            self.assertNotIn("TOKEN", env)
            self.assertNotIn("CREDENTIALS_DIRECTORY", env)
            self.assertNotIn("broken", str(run.call_args.args))
            self.assertEqual(scan_bytes(b"x"*(MAX_BYTES+1)).status, "size")
            run.assert_called_once()

    def test_download_errors_do_not_drop_message(self):
        api = Mock()
        api.download_image.side_effect = TelegramError(403)
        self.assertEqual(inspect_media(api, {"photo": [{"file_id": "picture"}]}), Scan(status="unavailable"))
        self.assertEqual(scan_bytes(b"invalid").status, "unavailable")

    def test_optional_decoder(self):
        # An opt-in offline integration test also works in a minimal installation.
        if not (RUNTIME / "packages").is_dir():
            self.skipTest("未安装本机图像组件")
        with patch.object(sys, "path", [str(RUNTIME / "packages"), *sys.path]):
            from PIL import Image
            import zxingcpp
            im = Image.frombytes("L", (9, 9), bytes(range(81)))
            io_bytes = io.BytesIO()
            im.save(io_bytes, "PNG")
            self.assertIn("qr", scan_bytes(io_bytes.getvalue()).status)
            code = zxingcpp.create_barcode("https://example.org/offline", zxingcpp.BarcodeFormat.QRCode)
            qr = zxingcpp.write_barcode_to_image(code, scale=8)
            raster = Image.frombytes("L", tuple(reversed(qr.shape)), bytes(qr))
            io_bytes = io.BytesIO()
            raster.save(io_bytes, "PNG")
            self.assertEqual(scan_bytes(io_bytes.getvalue()).codes, ("https://example.org/offline",))
