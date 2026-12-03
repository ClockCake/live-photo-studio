import base64
import io
import json
import os
import tempfile
import unittest
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from PIL import Image

from openai_animation import AnimationError, generate_animation, generate_gif, generate_gifs
from photo_input import PhotoInputError


class OpenAIAnimationTests(unittest.TestCase):
    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.result = directory / "animation.gif"
        self.photo = directory / "input"
        first, second = [Image.new("RGB", (16, 16), color) for color in ("red", "blue")]
        first.save(self.photo, format="PNG")
        output = io.BytesIO()
        first.save(output, format="GIF", save_all=True, append_images=[second], duration=200, loop=0)
        self.animation = output.getvalue()

        self.enterContext(patch.dict(os.environ, {"OPENAI_API_KEY": "site-test"}))
        self.open = self.enterContext(patch("openai_animation.request.build_opener")).return_value.open
        self.respond_with(self.animation)

    def respond_with(self, *results):
        payload = {"data": [{"b64_json": base64.b64encode(data).decode("ascii")} for data in results]}
        self.open.return_value = io.BytesIO(json.dumps(payload).encode())

    def test_text_uses_personal_key_and_json_generations(self):
        generate_gif(self.result, source=None, duration=2.5, prompt="小猫眨眼", user_api_key="personal-test")
        self.open.assert_called_once()
        req = self.open.call_args.args[0]
        self.assertEqual(req.full_url, "https://api.openai.com/v1/images/generations")
        self.assertEqual(req.get_header("Authorization"), "Bearer personal-test")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        fields = json.loads(req.data)
        self.assertIn("小猫眨眼", fields.pop("prompt"))
        self.assertEqual(fields, {"model": "gpt-image-2.6-flare", "output_format": "gif", "n": 1,
                                  "frame_count": 10, "frame_duration_ms": 250, "size": "auto"})
        self.assertEqual(self.result.read_bytes(), self.animation)

    def test_photo_uses_original_bytes_and_separate_keys_for_each_entry_point(self):
        for entry in ("personal-test", "site-test"):
            with self.subTest(entry=entry):
                self.respond_with(self.animation)
                if entry == "site-test":
                    generate_animation(self.photo, self.result, duration=2, motion="小猫眨眼")
                else:
                    generate_gif(self.result, source=self.photo, duration=2, prompt="小猫眨眼", user_api_key=entry)
                req = self.open.call_args.args[0]
                self.assertEqual(req.full_url, "https://api.openai.com/v1/images/edits")
                self.assertEqual(req.get_header("Authorization"), f"Bearer {entry}")
                body = b"".join(req.data)
                self.assertEqual(len(body), int(req.get_header("Content-length")))
                header = f"Content-Type: {req.get_header('Content-type')}\r\n\r\n".encode()
                parts = BytesParser().parsebytes(header + body).get_payload()
                fields = {p.get_param("name", header="content-disposition"): p for p in parts}
                self.assertEqual(fields["image"].get_content_type(), "image/png")
                self.assertEqual(fields["image"].get_payload(decode=True), self.photo.read_bytes())
                self.assertIn("小猫眨眼", fields["prompt"].get_payload(decode=True).decode())
                self.assertEqual(fields["output_format"].get_payload(), "gif")
                self.assertEqual(fields["frame_duration_ms"].get_payload(), "200")
                self.assertEqual(self.result.read_bytes(), self.animation)
        self.assertEqual(self.open.call_count, 2)

    def test_bad_inputs_are_rejected_before_billing(self):
        for bad in (None, "", "a b", "a\nb", "非 ASCII"):
            with self.subTest(key=bad), self.assertRaises(AnimationError):
                generate_gif(self.result, source=None, duration=3, prompt="云飘动", user_api_key=bad)
        for prompt, duration in ((" ", 2), ("a" * 301, 2), ("眨眼", 10)):
            with self.subTest(duration=duration), self.assertRaises(AnimationError):
                generate_gif(self.result, source=None, duration=duration, prompt=prompt, user_api_key="personal-test")
        self.photo.write_bytes(self.animation)
        with self.assertRaises(PhotoInputError):
            generate_gif(self.result, source=self.photo, duration=2, prompt="眨眼", user_api_key="personal-test")
        self.open.assert_not_called()
        self.assertFalse(self.result.exists())

    def test_static_response_is_rejected_and_auth_failure_is_sanitized(self):
        static_gif = io.BytesIO()
        Image.new("RGB", (16, 16)).save(static_gif, format="GIF")
        self.respond_with(static_gif.getvalue())
        with self.assertRaises(AnimationError) as invalid:
            generate_gif(self.result, source=None, duration=3, prompt="画一朵花", user_api_key="personal-test")
        self.assertEqual(invalid.exception.status_code, 502)
        body = io.BytesIO(b'{"error":{"message":"Incorrect API key: personal-test"}}')
        self.open.side_effect = HTTPError("", 401, "", {}, body)
        with self.assertRaises(AnimationError) as denied:
            generate_gif(self.result, source=None, duration=3, prompt="画一朵花", user_api_key="personal-test")
        self.assertEqual(denied.exception.status_code, 401)
        self.assertNotIn("personal-test", str(denied.exception))
        self.assertEqual(self.open.call_count, 2)
        self.assertFalse(self.result.exists())

    def test_batch_quantity_and_order_for_both_endpoints(self):
        folder = self.result.parent / "batch"
        folder.mkdir()
        for count, source in ((10, None), (2, self.photo), (1, None)):
            with self.subTest(count=count):
                # 用不同的 GIF 注释确认返回次序与文件编号一致。
                animations = [self.animation[:-1] + b"\x21\xfe\x01" + bytes([i]) + b"\x00;" for i in range(count)]
                self.respond_with(*animations)
                names = generate_gifs(folder, source=source, duration=3, prompt="云飘动", user_api_key="mine", count=count)
                req = self.open.call_args.args[0]
                if source is None:
                    self.assertEqual(json.loads(req.data)["n"], count)
                else:
                    self.assertIn(f'name="n"\r\n\r\n{count}\r\n'.encode(), b"".join(req.data))
                expected = ["Animation.gif"] if count == 1 else [f"Animation-{i:02d}.gif" for i in range(1, count + 1)]
                self.assertEqual(names, expected)
                self.assertEqual([(folder / name).read_bytes() for name in names], animations)
        self.assertEqual(self.open.call_count, 3)

    def test_batch_rejects_invalid_quantities_before_billing(self):
        for invalid in (None, -1, 0, 1.1, "4", True, 11):
            with self.subTest(invalid=invalid), self.assertRaises(AnimationError):
                generate_gifs(self.result.parent, source=None, duration=3, prompt="云飘动", user_api_key="mine", count=invalid)
        self.open.assert_not_called()

    def test_batch_rejects_partial_and_invalid_results_without_publishing_or_retrying(self):
        folder = self.result.parent / "batch"
        folder.mkdir()
        for results, reason in [([self.animation], "实际返回 1 张"), ([self.animation, b"invalid"], "第 2 张")]:
            with self.subTest(reason=reason):
                self.respond_with(*results)
                with self.assertRaisesRegex(AnimationError, reason) as invalid:
                    generate_gifs(folder, source=None, duration=3, prompt="云飘动", user_api_key="mine", count=2)
                self.assertEqual(invalid.exception.status_code, 502)
                self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(self.open.call_count, 2)

    def test_response_limit_applies_to_entire_batch(self):
        self.respond_with(self.animation, self.animation)
        with patch("openai_animation._MAX_RESPONSE_BYTES", len(self.animation) * 2), \
                self.assertRaisesRegex(AnimationError, "数据过大"):
            generate_gifs(self.result.parent, count=2, source=None, duration=3, prompt="云飘动", user_api_key="mine")
        self.open.assert_called_once()
