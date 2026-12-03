"""通过 OpenAI 图片编辑接口将单张照片生成动态 GIF。"""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
import secrets
from pathlib import Path
from urllib import error, request

from PIL import Image

from converter import ConversionError
from photo_input import MAX_MOTION_LENGTH, open_still_image


MAX_PHOTO_BYTES = 50_000_000
_MAX_PIXELS = 64_000_000
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
_BAD_RESULT = "OpenAI 未返回可播放的动态 GIF，请重新生成。"


class AnimationError(ConversionError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 文件和服务端凭据只发送给指定的 OpenAI 接口。
        return None


def _request_animation(source: Path, mime: str, key: str, fields: dict) -> bytes:
    boundary = secrets.token_hex(24)
    extension = mime.split("/")[1]
    prefix = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in fields.items()
    )
    prefix += (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; '
               f'filename="photo.{extension}"\r\nContent-Type: {mime}\r\n\r\n')
    start = prefix.encode()
    end = f"\r\n--{boundary}--\r\n".encode()

    def upload():
        yield start
        with source.open("rb") as file:
            while chunk := file.read(1024 * 1024):
                yield chunk
        yield end

    req = request.Request("https://api.openai.com/v1/images/edits", method="POST", data=upload(), headers={
        "Authorization": f"Bearer {key}",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(start) + source.stat().st_size + len(end)),
    })
    try:
        with request.build_opener(_NoRedirect()).open(req, timeout=240) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        with exc:
            try:
                details = json.loads(exc.read(16 * 1024)).get("error", {})
                code = details.get("code")
            except (AttributeError, ValueError):
                code = None
        if exc.code in (401, 403, 404) or code == "model_not_found":
            raise AnimationError("OpenAI 未授权生成动画，请检查服务端密钥及模型的 GIF 访问权限。", 503) from None
        if code == "insufficient_quota":
            raise AnimationError("OpenAI 项目额度不足，请检查服务端项目的账单和额度。", 503) from None
        if exc.code == 429:
            raise AnimationError("OpenAI 请求过于频繁，请稍后再试。", 429) from None
        if code == "moderation_blocked":
            raise AnimationError("OpenAI 未接受本次生成，请调整照片或动作描述。") from None
        if exc.code in (400, 413, 415, 422):
            raise AnimationError("OpenAI 无法按本次请求生成 GIF，请检查照片、动作描述和模型的 GIF 访问权限。") from None
        raise AnimationError("OpenAI 动画服务暂时不可用，请稍后再试。", 502) from None
    except (TimeoutError, error.URLError, http.client.HTTPException, OSError):
        raise AnimationError("连接 OpenAI 失败或等待超时，请稍后再试。", 502) from None
    if len(body) > _MAX_RESPONSE_BYTES:
        raise AnimationError("OpenAI 返回的动画过大，请尝试更简单的场景。", 502)
    try:
        return base64.b64decode(json.loads(body)["data"][0]["b64_json"], validate=True)
    except (ValueError, TypeError, KeyError, IndexError):
        raise AnimationError(_BAD_RESULT, 502) from None


def generate_animation(source: Path, destination: Path, *, duration: float, motion: str = "") -> None:
    """将静态照片生成 2–3 秒 GIF。每次调用仅发起一次上游请求。"""
    if not 2 <= duration <= 3 or len(motion) > MAX_MOTION_LENGTH:
        raise AnimationError("请选择 2–3 秒时长，并将动作描述控制在 300 字以内。")
    if source.stat().st_size >= MAX_PHOTO_BYTES:
        raise AnimationError("用于生成 GIF 的单张照片必须小于 50 MB。", 413)
    with open_still_image(source) as photo:
        mime = photo.get_format_mimetype()
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise AnimationError("服务端尚未配置 OpenAI API 密钥，暂时无法生成照片动画。", 503)
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AnimationError("服务端 OpenAI API 密钥格式有误，请检查配置。", 503)
    prompt = ("以原照片作为第 0 帧，保持原图的画幅、构图、主体身份、色彩和纹理。"
              "在固定镜头下，让主体或环境自然运动，结束时可回到起始姿态，构成连贯循环。")
    if motion.strip():
        prompt += "动作要求：" + motion.strip()
    # 网页时长精度为 0.1 秒，十帧等间隔可精确覆盖这些时长。
    fields = {
        "model": "gpt-image-2.6-flare", "prompt": prompt, "output_format": "gif",
        "frame_count": 10, "frame_duration_ms": round(duration * 10) * 10, "size": "auto",
    }
    data = _request_animation(source, mime, key, fields)
    try:
        with Image.open(io.BytesIO(data), formats=["GIF"]) as gif:
            if gif.width * gif.height > _MAX_PIXELS or not 2 <= gif.n_frames <= 16:
                raise ValueError
            for frame in range(gif.n_frames):
                gif.seek(frame)
                gif.load()
    except (Image.DecompressionBombError, EOFError, OSError, SyntaxError, ValueError):
        raise AnimationError(_BAD_RESULT, 502) from None
    destination.write_bytes(data)
