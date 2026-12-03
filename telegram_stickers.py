"""把已生成的 GIF 发布成可在 Telegram 中添加的视频贴纸包。"""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from urllib import error, parse, request


MAX_STICKER_BYTES = 256 * 1024


class TelegramStickerError(Exception):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Bot Token 位于官方 API 的路径中，禁止跟随重定向。
        return None


def _encode_sticker(source: Path, output: Path) -> None:
    # 由高到低调整编码质量，按照实际成品字节数决定是否需要重做。
    for rate, quality, fps, detail in (("600k", 30, 30, 512), ("360k", 39, 20, 512),
                                       ("180k", 48, 12, 384), ("90k", 58, 8, 192)):
        filters = [f"fps={fps}:round=up"]
        if detail < 512:
            # 高频纹理即使在低码率下也可能超限，最后两档减小细节，保持成品边长和动画时长。
            filters.append(f"scale={detail}:{detail}:force_original_aspect_ratio=decrease:force_divisible_by=2")
        filters.extend(["scale=512:512:force_original_aspect_ratio=decrease:force_divisible_by=2", "setsar=1"])
        try:
            subprocess.run([
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                "-protocol_whitelist", "file", "-threads", "2", "-filter_threads", "1",
                "-f", "gif", "-ignore_loop", "1", "-i", str(source), "-t", "3",
                "-map", "0:v:0", "-an", "-sn", "-dn", "-map_metadata", "-1", "-vf", ",".join(filters),
                "-c:v", "libvpx-vp9", "-threads", "2", "-pix_fmt", "yuva420p",
                "-deadline", "good", "-cpu-used", "4", "-auto-alt-ref", "0",
                "-crf", str(quality), "-b:v", rate, "-f", "webm", str(output),
            ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=True, timeout=45)
        except (subprocess.SubprocessError, OSError):
            raise TelegramStickerError("服务器无法将 GIF 转成 Telegram 视频贴纸，请检查 FFmpeg 的 VP9 编码支持。", 502) from None
        if 0 < output.stat().st_size <= MAX_STICKER_BYTES:
            return
    raise TelegramStickerError("这张 GIF 压缩后仍超过 Telegram 的 256 KB 限制，请尝试较简单的动作。")


def _multipart(fields: dict, files: list[Path]) -> tuple[bytes, str]:
    boundary = secrets.token_hex(24)
    data = bytearray()
    for name, value in fields.items():
        data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for index, file in enumerate(files):
        data.extend(f'--{boundary}\r\nContent-Disposition: form-data; name="file{index}"; '
                    f'filename="sticker-{index + 1}.webm"\r\nContent-Type: video/webm\r\n\r\n'.encode())
        data.extend(file.read_bytes())
        data.extend(b"\r\n")
    data.extend(f"--{boundary}--\r\n".encode())
    return bytes(data), f"multipart/form-data; boundary={boundary}"


def _api(token: str, method: str, fields: dict, files: list[Path] | None = None):
    if files:
        body, content_type = _multipart(fields, files)
    else:
        body, content_type = parse.urlencode(fields).encode(), "application/x-www-form-urlencoded"
    req = request.Request(f"https://api.telegram.org/bot{token}/{method}", data=body,
                          headers={"Content-Type": content_type}, method="POST")
    try:
        try:
            response = request.build_opener(_NoRedirect()).open(req, timeout=60)
        except error.HTTPError as exc:
            response = exc
        with response:
            status = response.code
            if status in (401, 403, 404):
                raise TelegramStickerError("Telegram 拒绝访问，请检查 Bot Token 和机器人的权限。", 403)
            if status == 429:
                raise TelegramStickerError("Telegram 请求过于频繁，请稍后再试。", 429)
            if status >= 500 or 300 <= status < 400:
                raise TelegramStickerError("Telegram 服务暂时不可用，请稍后重试同一任务。", 502)
            payload = json.loads(response.read(512 * 1024))
    except (ValueError, OSError, http.client.HTTPException):
        # 原始网络异常和响应可能带有 Token，只向上层返回固定文案。
        raise TelegramStickerError("未能确认 Telegram 的响应，请稍后重试同一任务。", 502) from None
    if not isinstance(payload, dict):
        raise TelegramStickerError("Telegram 返回了无效的结果，请稍后重试。", 502)
    if status == 200 and payload.get("ok") is True:
        return payload.get("result")
    description = str(payload.get("description", "")).lower()
    if status == 400 and method == "getStickerSet" and any(
            reason in description for reason in ("stickerset_invalid", "sticker set not found",
                                                 "invalid sticker set name is specified", "sticker set name is not occupied")):
        return None
    if status == 400 and method == "createNewStickerSet" and any(
            reason in description for reason in ("short name is already taken", "name is already occupied", "stickerset_name_occupied")):
        return False
    if status == 400 and any(reason in description for reason in ("user not found", "peer_id_invalid", "user_id_invalid")):
        raise TelegramStickerError("请先在 Telegram 私聊中启动该机器人，再检查贴纸包所有者的数字用户 ID。")
    raise TelegramStickerError("Telegram 未接受贴纸包，请检查用户 ID、机器人权限和贴纸包标题。", 422)


def publish_sticker_set(gifs: list[Path], *, bot_token: str, user_id: int, title: str, job_id: str) -> str:
    """一次性创建全部视频贴纸。网络中断后可用同一任务重新查找安装链接。"""
    if not isinstance(bot_token, str) or not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{1,128}", bot_token):
        raise TelegramStickerError("请填写有效的 Telegram Bot Token。")
    if type(user_id) is not int or user_id <= 0 or not isinstance(title, str) or not 1 <= len(title.strip()) <= 64:
        raise TelegramStickerError("请填写数字用户 ID 和 1–64 字的贴纸包标题。")
    if not 1 <= len(gifs) <= 50:
        raise TelegramStickerError("每个新贴纸包可包含 1–50 张动态贴纸。")

    bot = _api(bot_token, "getMe", {})
    username = bot.get("username") if isinstance(bot, dict) else None
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,31}", username) or "__" in username:
        raise TelegramStickerError("无法用当前机器人的用户名创建 Telegram 贴纸包。")
    suffix = f"_by_{username.lower()}"
    digest = hashlib.sha256(f"{job_id}:{user_id}:{username.lower()}".encode()).hexdigest()
    name = "gif" + digest[:min(32, 61 - len(suffix))] + suffix
    link = f"https://t.me/addstickers/{name}"

    def already_published() -> bool:
        existing = _api(bot_token, "getStickerSet", {"name": name})
        if existing is None:
            return False
        if isinstance(existing, dict) and str(existing.get("name", "")).lower() == name:
            return True
        raise TelegramStickerError("Telegram 未返回对应的贴纸包，请稍后重试。", 502)

    if already_published():
        return link
    with tempfile.TemporaryDirectory(prefix="telegram-stickers-") as temporary:
        videos = []
        for index, gif in enumerate(gifs):
            video = Path(temporary) / f"{index}.webm"
            _encode_sticker(gif, video)
            videos.append(video)
        stickers = [{"sticker": f"attach://file{i}", "format": "video", "emoji_list": ["🙂"]} for i in range(len(videos))]
        fields = {"user_id": user_id, "name": name, "title": title.strip(),
                  "stickers": json.dumps(stickers, ensure_ascii=False)}
        created = _api(bot_token, "createNewStickerSet", fields, videos)
    if created is True or already_published():
        return link
    raise TelegramStickerError("未能确认贴纸包是否发布，请稍后重试同一任务。", 502)
