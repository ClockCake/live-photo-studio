"""校验即将发送给图像或视频模型的单张照片。"""

from contextlib import ExitStack, contextmanager
from pathlib import Path

from PIL import Image

from converter import ConversionError


MAX_MOTION_LENGTH = 300


class PhotoInputError(ConversionError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


@contextmanager
def open_still_image(source: Path):
    with ExitStack() as stack:
        try:
            photo = stack.enter_context(Image.open(source, formats=("JPEG", "PNG", "WEBP")))
            if (photo.format not in ("JPEG", "PNG", "WEBP") or photo.get_format_mimetype() == "image/apng"
                    or getattr(photo, "is_animated", False)):
                raise PhotoInputError("请选择单张静态 JPG、PNG 或 WebP 照片。")
            if photo.width * photo.height > 64_000_000:
                raise Image.DecompressionBombError()
            photo.load()
        except Image.DecompressionBombError:
            raise PhotoInputError("照片超过 6400 万像素，请降低分辨率后再上传。", 413) from None
        except (EOFError, OSError, SyntaxError, ValueError):
            raise PhotoInputError("无法读取照片，请选择完整的静态 JPG、PNG 或 WebP 文件。") from None
        yield photo
