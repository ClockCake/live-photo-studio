"""使用阿里云百炼北京地域的万相 2.7 将静态照片生成视频。"""

from __future__ import annotations

import base64
import http.client
import io
import json
import math
import os
import re
import tempfile
import time
from pathlib import Path
from urllib import error, parse, request

from PIL import Image, ImageOps

from converter import ConversionError
from photo_input import MAX_MOTION_LENGTH, open_still_image


MAX_PHOTO_BYTES = 20_000_000
_MAX_VIDEO_BYTES = 100 * 1024 * 1024
_POLL_INTERVAL = 15
_JOB_TIMEOUT = 15 * 60
_NETWORK_ERRORS = (OSError, http.client.HTTPException)


class PhotoVideoError(ConversionError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


def _first_frame(source: Path) -> str:
    if source.stat().st_size > MAX_PHOTO_BYTES:
        raise PhotoVideoError("百炼图生视频的首帧照片不能超过 20 MB。", 413)
    with open_still_image(source) as photo:
        short, long = sorted(photo.size)
        if long > short * 8:
            raise PhotoVideoError("百炼首帧照片的宽高比应在 1:8 至 8:1 之间。")
        orientation = photo.getexif().get(0x0112, 1)
        if (short >= 240 and long <= 8000 and orientation == 1
                and not photo.has_transparency_data and photo.mode in ("RGB", "L")):
            # 合规照片直接作为首帧，避免二次压缩损失细节。
            mime = Image.MIME[photo.format]
            data = source.read_bytes()
        else:
            ImageOps.exif_transpose(photo, in_place=True)
            icc = photo.info.get("icc_profile") if photo.mode in ("RGB", "RGBA", "P", "PA") else None
            scale = min(8000 / long, max(1, 240 / short))
            if scale != 1:
                photo = photo.resize(tuple(round(edge * scale) for edge in photo.size), Image.Resampling.LANCZOS)
            if photo.mode.startswith("I;16"):
                photo = photo.convert("I").point(lambda v: v / 257).convert("L")
            if photo.has_transparency_data:
                rgba = photo.convert("RGBA")
                photo = Image.new("RGB", rgba.size, "white")
                photo.paste(rgba, mask=rgba.getchannel("A"))
            mime = "image/jpeg"
            canvas = photo.convert("RGB")
            output = io.BytesIO()
            canvas.save(output, format="JPEG", quality=95, icc_profile=icc)
            if output.tell() > MAX_PHOTO_BYTES:
                # 图像转成不透明 JPEG 后可能变大，仅缩小发给模型的副本。
                factor = math.sqrt(MAX_PHOTO_BYTES / output.tell()) * 0.9
                canvas.thumbnail(tuple(max(240, round(v * factor)) for v in canvas.size), Image.Resampling.LANCZOS)
                output = io.BytesIO()
                canvas.save(output, format="JPEG", quality=90, icc_profile=icc)
            data = output.getvalue()
            if len(data) > MAX_PHOTO_BYTES:
                raise PhotoVideoError("处理后的百炼首帧仍超过 20 MB，请使用较小的照片。", 413)
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _media_url(url: object) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = parse.urlsplit(url)
        return bool(
            parts.scheme == "https" and parts.port in (None, 443) and parts.username is None
            and re.fullmatch(r"[a-z0-9-]+\.oss(?:-[a-z0-9-]+)?\.aliyuncs\.com", parts.hostname or "")
        )
    except ValueError:
        return False


class _Redirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # API 凭据只发给原端点；下载请求可跟随阿里云 OSS 内的 HTTPS 重定向。
        if req.has_header("Authorization") or not _media_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _service_error(status: int, code: str) -> PhotoVideoError:
    if "DataInspectionFailed" in code or "InappropriateContent" in code:
        return PhotoVideoError("百炼未接受本次生成，请调整照片或动作描述。")
    if status in (401, 403, 404) or code in ("InvalidApiKey", "AccessDenied", "ModelNotFound"):
        return PhotoVideoError("百炼未授权调用万相，请检查本次使用的北京地域 API Key 和所属业务空间的模型权限。", 503)
    if status == 402 or code in ("Arrearage", "AllocationQuota.FreeTierOnly"):
        return PhotoVideoError("百炼项目额度不足，请检查服务端项目的账单和额度。", 503)
    if status == 429 or code.startswith("Throttling"):
        return PhotoVideoError("百炼请求达到限流阈值，请稍后再试。", 429)
    if status in (400, 413, 422) or code.startswith("InvalidParameter"):
        return PhotoVideoError("百炼无法处理这张照片或动作描述，请调整后再试。")
    return PhotoVideoError("百炼暂时无法完成图生视频任务。", 502)


def _api(opener, req: request.Request, timeout: float) -> dict:
    try:
        with opener.open(req, timeout=timeout) as response:
            data = json.loads(response.read(256 * 1024))
    except error.HTTPError as exc:
        with exc:
            try:
                code = str(json.loads(exc.read(16 * 1024)).get("code", ""))
            except (AttributeError, ValueError, OSError, http.client.HTTPException):
                code = ""
        raise _service_error(exc.code, code) from None
    except _NETWORK_ERRORS:
        raise PhotoVideoError("无法连接百炼或等待响应超时。", 502) from None
    except ValueError:
        raise PhotoVideoError("百炼返回了无效的任务数据。", 502) from None
    if not isinstance(data, dict) or not isinstance(data.get("output"), dict):
        code = str(data.get("code", "")) if isinstance(data, dict) else ""
        raise _service_error(0, code)
    return data["output"]


def _download(opener, url: str, destination: Path) -> None:
    if not _media_url(url):
        raise PhotoVideoError("百炼未返回有效的阿里云视频地址。", 502)
    deadline = time.monotonic() + 120
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        movie = Path(temporary) / "video.mp4"
        try:
            # OSS 的签名链接自行鉴权，不携带百炼 API Key。
            response = opener.open(request.Request(url), timeout=30)
        except _NETWORK_ERRORS:
            raise PhotoVideoError("未能下载百炼生成的视频。", 502) from None
        with response, movie.open("wb") as file:
            size = 0
            declared = response.headers.get("Content-Length")
            if declared is not None and (not declared.isdecimal() or int(declared) > _MAX_VIDEO_BYTES):
                raise PhotoVideoError("百炼返回的视频大小异常。", 502)
            while time.monotonic() < deadline:
                try:
                    chunk = response.read1(1024 * 1024)
                except _NETWORK_ERRORS:
                    raise PhotoVideoError("下载百炼视频时连接中断。", 502) from None
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_VIDEO_BYTES:
                    raise PhotoVideoError("百炼返回的视频过大。", 502)
                file.write(chunk)
            else:
                raise PhotoVideoError("下载百炼视频超时。", 504)
        with movie.open("rb") as file:
            if file.read(12)[4:8] != b"ftyp" or (declared and size != int(declared)):
                raise PhotoVideoError("百炼返回的视频文件损坏或下载不完整。", 502)
        movie.replace(destination)


def generate_video(
    source: Path, destination: Path, *, duration: float, motion: str = "", user_api_key: str | None = None,
) -> None:
    """提交一次付费生成，等待完成并下载 MP4。小数时长向上取整，精确剪辑由转换器完成。"""
    if not 2 <= duration <= 3 or len(motion) > MAX_MOTION_LENGTH:
        raise PhotoVideoError("请选择 2–3 秒的时长，并将动作描述控制在 300 字以内。")
    key = user_api_key if user_api_key is not None else os.environ.get("DASHSCOPE_API_KEY", "").strip()
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        if user_api_key is not None:
            raise PhotoVideoError("请输入有效的北京地域百炼 API Key。")
        raise PhotoVideoError("尚未配置可用的百炼密钥。请在页面填写北京地域的百炼 API Key，或在服务端配置 DASHSCOPE_API_KEY。", 503)
    # 个人 Key 使用北京共享端点，站点的专属业务空间仅与站点自身的密钥配套。
    workspace = os.environ.get("DASHSCOPE_WORKSPACE_ID", "").strip() if user_api_key is None else ""
    host = "dashscope.aliyuncs.com"
    if workspace:
        if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", workspace):
            raise PhotoVideoError("服务端百炼业务空间 ID 格式有误。", 503)
        host = f"{workspace}.cn-beijing.maas.aliyuncs.com"
    base = f"https://{host}/api/v1"
    headers = {"Authorization": f"Bearer {key}"}
    prompt = "以照片为首帧，固定镜头，保持主体、构图、光线与色彩，让画面中的主体或环境产生细微、连贯的自然动作。"
    if motion.strip():
        prompt += "动作要求：" + motion.strip()
    payload = {
        "model": "wan2.7-i2v",
        "input": {"prompt": prompt, "media": [{"type": "first_frame", "url": _first_frame(source)}]},
        "parameters": {"resolution": "1080P", "duration": math.ceil(duration), "prompt_extend": False},
    }
    opener = request.build_opener(_Redirect())
    create = request.Request(
        f"{base}/services/aigc/video-generation/video-synthesis", data=json.dumps(payload).encode(),
        headers={**headers, "Content-Type": "application/json", "X-DashScope-Async": "enable"},
    )
    output = _api(opener, create, 60)
    # 轮询可能持续数分钟，提交后即可释放携带首帧的请求体。
    del create, payload
    task_id = output.get("task_id")
    if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise PhotoVideoError("百炼未返回有效的任务编号。", 502)
    query = request.Request(f"{base}/tasks/{task_id}", headers=headers)
    deadline = time.monotonic() + _JOB_TIMEOUT
    while True:
        status = output.get("task_status")
        if status == "SUCCEEDED":
            _download(opener, output.get("video_url"), destination)
            return
        if status == "FAILED":
            raise _service_error(0, str(output.get("code", "")))
        if status not in ("PENDING", "RUNNING"):
            raise PhotoVideoError("百炼任务已取消、已过期或状态无效。", 502)
        time.sleep(min(_POLL_INTERVAL, max(0, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise PhotoVideoError("等待百炼生成视频超时。可在百炼控制台查看已提交的任务。", 504)
        try:
            output = _api(opener, query, min(30, remaining))
        except PhotoVideoError as exc:
            # 查询短暂失败时继续查询原任务，绝不重复提交生成。
            if exc.status_code not in (429, 502):
                raise
