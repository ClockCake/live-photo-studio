import io
import json
import subprocess
import tempfile
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path
from random import Random
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs

from PIL import Image

from telegram_stickers import MAX_STICKER_BYTES, TelegramStickerError, _encode_sticker, publish_sticker_set


class TelegramStickerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.token = "123456:example-test-bot-credential"
        self.settings = {"bot_token": self.token, "user_id": 789, "title": "小船表情", "job_id": "test-job"}
        self.gif = self.root / "paper-boat.gif"
        first = Image.new("RGB", (80, 40), "red")
        second = Image.new("RGB", first.size, "blue")
        first.save(self.gif, save_all=True, append_images=[second], duration=100, loop=0)

    @staticmethod
    def respond(payload):
        response = io.BytesIO(json.dumps({"ok": True, "result": payload}).encode())
        response.code = 200
        return response

    @staticmethod
    def reject(req, description, status=400):
        body = io.BytesIO(json.dumps({"ok": False, "error_code": status, "description": description}).encode())
        raise HTTPError(req.full_url, status, "Telegram", {}, body)

    def test_publishes_actual_webm_attachments_and_reuses_existing_pack(self):
        methods = []
        published = {}

        def telegram(req, timeout):
            method = req.full_url.rsplit("/", 1)[1]
            self.assertEqual(req.full_url, f"https://api.telegram.org/bot{self.token}/{method}")
            methods.append(method)
            if method == "getMe":
                return self.respond({"username": "PaperBoatBot"})
            if method == "getStickerSet":
                if published:
                    return self.respond({"name": published["name"]})
                self.reject(req, "Bad Request: sticker set not found")
            self.assertEqual(method, "createNewStickerSet")
            mime = f"Content-Type: {req.get_header('Content-type')}\r\n\r\n".encode()
            message = BytesParser(policy=policy.default).parsebytes(mime + req.data)
            parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
            published["name"] = parts["name"].get_content()
            self.assertRegex(published["name"], r"^gif[0-9a-f]+_by_paperboatbot$")
            self.assertLessEqual(len(published["name"]), 64)
            self.assertEqual(parts["user_id"].get_content(), "789")
            self.assertEqual(parts["title"].get_payload(decode=True).decode(), self.settings["title"])
            stickers = json.loads(parts["stickers"].get_payload(decode=True))
            self.assertEqual(len(stickers), 2)
            for i, sticker in enumerate(stickers):
                self.assertEqual(sticker, {"sticker": f"attach://file{i}", "format": "video", "emoji_list": ["🙂"]})
                part = parts[f"file{i}"]
                self.assertEqual(part.get_content_type(), "video/webm")
                data = part.get_payload(decode=True)
                self.assertLessEqual(len(data), MAX_STICKER_BYTES)
                path = self.root / f"actual-{i}.webm"
                path.write_bytes(data)
                probe = json.loads(subprocess.check_output([
                    "ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path),
                ]))
                video, = probe["streams"]
                self.assertEqual((video["codec_name"], video["width"], video["height"]), ("vp9", 512, 256))
                numerator, denominator = map(int, video["avg_frame_rate"].split("/"))
                self.assertLessEqual(numerator / denominator, 30)
                self.assertTrue(0 < float(probe["format"]["duration"]) <= 3)
            return self.respond(True)

        with patch("telegram_stickers.request.build_opener", return_value=Mock(open=telegram)):
            link = publish_sticker_set([self.gif, self.gif], **self.settings)
            self.assertEqual(link, "https://t.me/addstickers/" + published["name"])
            with patch("telegram_stickers._encode_sticker") as encoder:
                self.assertEqual(publish_sticker_set([self.gif, self.gif], **self.settings), link)
                encoder.assert_not_called()
        self.assertEqual(methods, ["getMe", "getStickerSet", "createNewStickerSet", "getMe", "getStickerSet"])

    def test_concurrent_creation_reconciles_existing_pack_and_cleans_temp_files(self):
        uploaded = []
        lookup_count = 0

        def encode(_, path):
            uploaded.append(path)
            path.write_bytes(b"test")

        def telegram(req, timeout):
            nonlocal lookup_count
            method = req.full_url.rsplit("/", 1)[1]
            if method == "getMe":
                return self.respond({"username": "ExampleBot"})
            if method == "getStickerSet":
                lookup_count += 1
                if lookup_count == 1:
                    self.reject(req, "Bad Request: invalid sticker set name is specified")
                return self.respond({"name": parse_qs(req.data.decode())["name"][0]})
            self.assertEqual(method, "createNewStickerSet")
            self.reject(req, "Bad Request: sticker set name is already occupied")

        with patch("telegram_stickers.request.build_opener", return_value=Mock(open=telegram)), \
                patch("telegram_stickers._encode_sticker", side_effect=encode):
            self.assertTrue(publish_sticker_set([self.gif], **self.settings).endswith("_by_examplebot"))
        self.assertEqual(lookup_count, 2)
        self.assertEqual(len(uploaded), 1)
        self.assertFalse(uploaded[0].parent.exists())

    def test_network_and_auth_errors_do_not_expose_token(self):
        for status in (0, 401, 429):
            def fail(req, timeout):
                if status == 0:
                    raise URLError(req.full_url)
                self.reject(req, "Error at " + req.full_url, status)

            with self.subTest(status=status), patch("telegram_stickers.request.build_opener", return_value=Mock(open=fail)):
                with self.assertRaises(TelegramStickerError) as raised:
                    publish_sticker_set([self.gif], **self.settings)
                self.assertEqual(raised.exception.status_code, {0: 502, 401: 403, 429: 429}[status])
                self.assertNotIn(self.token, str(raised.exception))

    def test_noisy_animation_retains_its_duration_within_the_size_limit(self):
        random = Random(18)
        palette = random.randbytes(768)
        frames = [Image.frombytes("P", (512, 512), random.randbytes(512 * 512)) for _ in range(10)]
        for frame in frames:
            frame.putpalette(palette)
        frames[0].save(self.gif, save_all=True, append_images=frames[1:], duration=300, loop=0)
        output = self.root / "noise.webm"
        _encode_sticker(self.gif, output)
        self.assertLessEqual(output.stat().st_size, MAX_STICKER_BYTES)
        probe = json.loads(subprocess.check_output([
            "ffprobe", "-v", "error", "-count_frames", "-show_entries",
            "stream=width,height,nb_read_frames:format=duration", "-of", "json", str(output),
        ]))
        video, = probe["streams"]
        self.assertEqual((video["width"], video["height"]), (512, 512))
        self.assertGreaterEqual(int(video["nb_read_frames"]), len(frames))
        self.assertAlmostEqual(float(probe["format"]["duration"]), 3, places=2)
