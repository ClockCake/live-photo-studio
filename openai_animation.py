"""通过 OpenAI 图像生成或编辑接口生成动态 GIF。"""

from __future__ import annotations

import binascii
import http.client
import io
import json
import os
import secrets
import tempfile
from pathlib import Path
from urllib import error, request

from PIL import Image, ImageSequence

from converter import ConversionError
from photo_input import MAX_MOTION_LENGTH, open_still_image


MAX_PHOTO_BYTES = 50_000_000
MAX_GIF_COUNT = 10
_MAX_PIXELS = 64_000_000
# 限制整个 JSON 响应的大小，批量生成时也只在内存中解码一张 GIF。
_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
_BAD_RESULT = "OpenAI 未返回可播放的动态 GIF，请重新生成。"


class AnimationError(ConversionError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # 文件和密钥只发送给指定的 OpenAI 接口。
        return None


def validate_personal_key(value: object) -> str:
    key = value.strip() if isinstance(value, str) else ""
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise AnimationError("请填写本次使用的有效 OpenAI API Key。")
    return key


def _edit_request(source: Path, fields: dict) -> request.Request:
    if source.stat().st_size >= MAX_PHOTO_BYTES:
        raise AnimationError("用于生成 GIF 的单张照片必须小于 50 MB。", 413)
    with open_still_image(source) as photo:
        mime = photo.get_format_mimetype()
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

    return request.Request("https://api.openai.com/v1/images/edits", method="POST", data=upload(), headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(start) + source.stat().st_size + len(end)),
    })


def _request_animation(req: request.Request, count: int, *, personal: bool) -> list:
    try:
        with request.build_opener(_NoRedirect()).open(req, timeout=240 if count == 1 else 600) as response:
            body = response.read(_MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        with exc:
            try:
                details = json.loads(exc.read(16 * 1024)).get("error", {})
                code = details.get("code")
            except (AttributeError, ValueError, OSError, http.client.HTTPException):
                code = None
        if exc.code == 401:
            raise AnimationError("OpenAI 未接受本次使用的 API Key，请检查密钥是否有效。", 401 if personal else 503) from None
        if exc.code in (403, 404) or code == "model_not_found":
            raise AnimationError("请确认该 OpenAI 项目有 GPT-Image-2.6 Flare 的 GIF 生成权限。", 403 if personal else 503) from None
        if exc.code == 402 or code == "insufficient_quota":
            raise AnimationError("OpenAI 项目额度不足，请检查该 API Key 所属项目的账单和额度。", 402 if personal else 503) from None
        if exc.code == 429:
            raise AnimationError("OpenAI 请求过于频繁，请稍后再试。", 429) from None
        if code == "moderation_blocked":
            raise AnimationError("OpenAI 未接受本次生成，请调整照片或动作描述。") from None
        if exc.code in (400, 413, 415, 422):
            if count > 1:
                raise AnimationError("OpenAI 未接受本次批量生成。请尝试减少 GIF 数量，或调整参考图和提示词。") from None
            raise AnimationError("OpenAI 无法按本次请求生成 GIF，请检查照片、动作描述和模型的 GIF 访问权限。") from None
        raise AnimationError("OpenAI 动画服务暂时不可用，请稍后再试。", 502) from None
    except (TimeoutError, error.URLError, http.client.HTTPException, OSError):
        raise AnimationError("连接 OpenAI 失败或等待超时，请稍后再试。", 502) from None
    if len(body) > _MAX_RESPONSE_BYTES:
        raise AnimationError("OpenAI 返回的动画数据过大，请减少生成数量或简化场景。", 502)
    try:
        # 先释放 HTTP 字节，再解析 JSON，避免同时保留三份大批次的 Base64 文本。
        text = body.decode("utf-8")
        del body
        items = json.loads(text)["data"]
        if not isinstance(items, list):
            raise ValueError
    except (ValueError, TypeError, KeyError, RecursionError):
        raise AnimationError(_BAD_RESULT, 502) from None
    if len(items) != count:
        raise AnimationError(f"已请求 {count} 张 GIF，OpenAI 实际返回 {len(items)} 张。", 502)
    return items


def _generate(source: Path | None, count: int, duration: float, prompt: str, key: str, *, personal: bool) -> list:
    if not 2 <= duration <= 3:
        raise AnimationError("请选择 2–3 秒的 GIF 时长。")
    # 网页时长精度为 0.1 秒，十帧等间隔可精确覆盖这些时长。
    fields = {
        "model": "gpt-image-2.6-flare", "prompt": prompt, "output_format": "gif", "n": count,
        "frame_count": 10, "frame_duration_ms": round(duration * 10) * 10, "size": "auto",
    }
    if source is None:
        req = request.Request(
            "https://api.openai.com/v1/images/generations", method="POST",
            data=json.dumps(fields, ensure_ascii=False).encode(), headers={"Content-Type": "application/json"},
        )
    else:
        req = _edit_request(source, fields)
    req.add_header("Authorization", f"Bearer {key}")
    return _request_animation(req, count, personal=personal)


def _save_gif(item: dict, destination: Path, position: int) -> None:
    try:
        data = binascii.a2b_base64(item["b64_json"], strict_mode=True)
        with Image.open(io.BytesIO(data), formats=["GIF"]) as gif:
            frames = 0
            for frames, frame in enumerate(ImageSequence.Iterator(gif), start=1):
                if frames > 16 or frame.width * frame.height > _MAX_PIXELS:
                    raise ValueError
                frame.load()
            if frames < 2:
                raise ValueError
    except (Image.DecompressionBombError, EOFError, OSError, SyntaxError, ValueError, TypeError, KeyError):
        raise AnimationError(f"OpenAI 返回的第 {position} 张结果不是可播放的动态 GIF。", 502) from None
    destination.write_bytes(data)


def generate_animation(source: Path, destination: Path, *, duration: float, motion: str = "") -> None:
    """用站点配置的密钥为实况照片生成动画。"""
    if len(motion) > MAX_MOTION_LENGTH:
        raise AnimationError(f"请将动作描述控制在 {MAX_MOTION_LENGTH} 字以内。")
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise AnimationError("服务端尚未配置 OpenAI API 密钥，暂时无法生成照片动画。", 503)
    if not key.isascii() or not key.isprintable() or " " in key:
        raise AnimationError("服务端 OpenAI API 密钥格式有误，请检查配置。", 503)
    prompt = ("以原照片作为第 0 帧，保持原图的画幅、构图、主体身份、色彩和纹理。"
              "在固定镜头下，让主体或环境自然运动，结束时可回到起始姿态，构成连贯循环。")
    if motion.strip():
        prompt += "动作要求：" + motion.strip()
    items = _generate(source, 1, duration, prompt, key, personal=False)
    _save_gif(items[0], destination, 1)


def _personal_gifs(count: int, source: Path | None, duration: float, prompt: str, user_api_key: str) -> list:
    if type(count) is not int or not 1 <= count <= MAX_GIF_COUNT:
        raise AnimationError(f"GIF 数量必须是 1–{MAX_GIF_COUNT} 之间的整数。")
    key = validate_personal_key(user_api_key)
    prompt = prompt.strip() if isinstance(prompt, str) else ""
    if not 1 <= len(prompt) <= MAX_MOTION_LENGTH:
        raise AnimationError(f"请填写 1–{MAX_MOTION_LENGTH} 字的提示词。")
    instruction = "生成首尾衔接的循环动图。"
    if source is not None:
        instruction += "以提供的静态图为首帧参考，保留主体外观和构图。"
    return _generate(source, count, duration, instruction + "画面与动作要求：" + prompt, key, personal=True)


def generate_gif(destination: Path, *, source: Path | None, duration: float, prompt: str, user_api_key: str) -> None:
    """用本次提交的个人密钥将一张 GIF 写入指定文件。"""
    items = _personal_gifs(1, source, duration, prompt, user_api_key)
    _save_gif(items[0], destination, 1)


def generate_gifs(
    destination: Path, *, count: int, source: Path | None, duration: float, prompt: str, user_api_key: str,
) -> list[str]:
    """一次请求生成整批动图，所有结果都通过校验后再写入输出目录。"""
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        staging = Path(temporary)
        items = _personal_gifs(count, source, duration, prompt, user_api_key)
        names = ["Animation.gif"] if count == 1 else [f"Animation-{i:02d}.gif" for i in range(1, count + 1)]
        for index, name in enumerate(names):
            _save_gif(items[index], staging / name, index + 1)
            items[index] = None
        for name in names:
            (staging / name).replace(destination / name)
    return names
