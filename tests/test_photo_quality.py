import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image, ImageOps

from converter import convert
from server import process_job


class PhotoQualityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.gif = self.root / "animation.gif"
        frames = [Image.new("RGB", (320, 180), color) for color in ("red", "blue")]
        frames[0].save(self.gif, save_all=True, append_images=frames[1:], duration=200, loop=0)

    def test_generated_animation_keeps_original_jpeg_as_default_cover(self):
        source = self.root / "source.jpg"
        image = Image.linear_gradient("L").resize((1801, 1201)).convert("RGB")
        orientation = Image.Exif()
        orientation[274] = 6
        image.save(source, quality=88, exif=orientation)
        result = self.root / "result"
        result.mkdir()

        def generate(upload, destination, *, duration, motion):
            self.assertEqual((upload, duration, motion), (source, 2, "轻轻摆动"))
            destination.write_bytes(self.gif.read_bytes())

        with patch("server.generate_animation", side_effect=generate) as request:
            info = process_job(source, result, {"duration": 2, "cover": None}, "轻轻摆动")
            request.assert_called_once()
        self.assertTrue(info["cover_from_original"])
        self.assertEqual((info["cover_width"], info["cover_height"]), (1201, 1801))
        self.assertEqual((info["width"], info["height"], info["cover_time"]), (320, 180, 0))
        self.assertEqual((result / "Animation.gif").read_bytes(), self.gif.read_bytes())
        with ZipFile(result / "LivePhoto.zip") as archive:
            photo = archive.read("LivePhoto.jpg")
            video = archive.read("LivePhoto.mov")
        # 配对信息位于 JPEG 文件头，原照片的压缩图像数据应逐字节相同。
        self.assertEqual(photo.split(b"\xff\xda", 1)[1], source.read_bytes().split(b"\xff\xda", 1)[1])
        identifier = re.search(rb"[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}", photo)
        self.assertIsNotNone(identifier)
        self.assertIn(identifier.group(), video)
        # Apple ImageIO 识别的 MakerNote 类型为 TIFF UNDEFINED（7）。
        self.assertIn(b"\x92\x7c\x00\x07", photo.split(b"\xff\xda", 1)[0])
        with Image.open(result / "LivePhoto.jpg") as cover, Image.open(source) as original:
            self.assertEqual(ImageOps.exif_transpose(cover).tobytes(), ImageOps.exif_transpose(original).tobytes())

    def test_explicit_cover_uses_selected_animation_frame(self):
        source = self.root / "source.png"
        Image.new("RGB", (513, 257), "white").save(source)
        result = self.root / "result"
        info = convert(self.gif, result, original_photo=source, duration=2, cover=0.3)
        self.assertFalse(info["cover_from_original"])
        with Image.open(result / "LivePhoto.jpg") as cover:
            self.assertEqual(cover.size, (320, 180))
            red, _, blue = cover.convert("RGB").getpixel((160, 90))
            self.assertGreater(blue, red + 200)

    def test_generated_video_preserves_packets_and_skips_gif(self):
        source = self.root / "source.jpg"
        Image.new("RGB", (720, 540), "blue").save(source)
        video = self.root / "model.mp4"
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
        ], check=True)
        result = self.root / "result"
        result.mkdir()
        with patch("server.generate_video", side_effect=lambda src, dst, **options: dst.write_bytes(video.read_bytes())) as generate:
            info = process_job(source, result, {"duration": 2}, "轻轻摆动", photo_mode="video")
            generate.assert_called_once_with(source, result / "Generated.mp4", duration=2, motion="轻轻摆动", user_api_key=None)
        self.assertEqual((info["cover_width"], info["cover_height"]), (720, 540))
        self.assertEqual((info["width"], info["height"]), (320, 240))
        self.assertFalse(list(result.glob("*.gif")))
        probe = ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
                 "-show_data_hash", "sha256", "-show_entries", "packet=data_hash", "-of", "csv=p=0"]
        hashes = subprocess.check_output([*probe, str(video)]).splitlines()
        self.assertEqual(len(hashes), 60)
        self.assertEqual(hashes, subprocess.check_output([*probe, str(result / "LivePhoto.mov")]).splitlines())


if __name__ == "__main__":
    unittest.main()
