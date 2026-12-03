import asyncio
import contextlib
import errno
import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from starlette.applications import Starlette
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from bailian_video import PhotoVideoError, generate_video
from converter import ConversionError, convert
from openai_animation import MAX_GIF_COUNT, MAX_PHOTO_BYTES, AnimationError, generate_animation, generate_gifs, validate_personal_key
from photo_input import MAX_MOTION_LENGTH, PhotoInputError
from telegram_stickers import TelegramStickerError, publish_sticker_set


ROOT = Path(__file__).resolve().parent
MAX_UPLOAD = 100 * 1024 * 1024
RESULT_TTL = 30 * 60
MAX_RESULTS = 96
TOO_LARGE = "文件大小上限为 100 MB。"
GIF_TOO_LARGE = "用于生成 GIF 的单张照片必须小于 50 MB。"
EXPIRED = "链接已过期或服务已重启，请重新生成。"
RESULT_NAME = re.compile(r"[0-9a-f]{32}")
RESULT_FILES = {
    "LivePhoto.jpg": ("image/jpeg", False),
    "LivePhoto.mov": ("video/quicktime", True),
    "preview.mp4": ("video/mp4", False),
    "preview.gif": ("image/gif", False),
    "LivePhoto.zip": ("application/zip", True),
    "Animation.gif": ("image/gif", True),
    "Animations.zip": ("application/zip", True),
    **{f"Animation-{index:02d}.gif": ("image/gif", True) for index in range(1, MAX_GIF_COUNT + 1)},
    "Generated.mp4": ("video/mp4", True),
}
log = logging.getLogger("uvicorn.error")


def reply(body, status=200):
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def error(message, status):
    return reply({"error": message}, status)


@dataclass
class Job:
    body: dict
    status: int = 202
    expires_at: float = float("inf")
    publishing: bool = False


async def prune_results(state):
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        for key, job in list(state.jobs.items()):
            if job.expires_at <= now and not job.publishing:
                del state.jobs[key]
                shutil.rmtree(state.results / key, ignore_errors=True)


@contextlib.asynccontextmanager
async def lifespan(app):
    with tempfile.TemporaryDirectory(prefix="live-photo-studio-") as directory:
        state = app.state
        state.results = Path(directory)
        state.jobs = {}
        state.conversions = asyncio.Semaphore(2)
        state.tasks = set()
        janitor = asyncio.create_task(prune_results(state))
        try:
            yield
        finally:
            janitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await janitor
            if state.tasks:
                await asyncio.gather(*state.tasks, return_exceptions=True)


def parse_number(form, name, default, minimum, maximum, label):
    raw = form.get(name)
    if raw in (None, ""):
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label}必须是数字。") from None
    if not minimum <= value <= maximum:
        raise ValueError(f"{label}应在 {minimum}–{maximum} 秒之间。")
    return value


def write_preview(movie, output, options):
    try:
        subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                "-protocol_whitelist", "file", "-threads", "2", "-i", str(movie),
                *options, str(output),
            ],
            check=True, timeout=45, capture_output=True,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        # A browser preview is optional once the two paired resources exist.
        log.warning("Could not build %s (%s)", output.name, exc)
        output.unlink(missing_ok=True)


def process_job(source, destination, options, motion_prompt=None, photo_mode="gif", user_api_key=None):
    if photo_mode == "video":
        generated_video = destination / "Generated.mp4"
        generate_video(source, generated_video, duration=options["duration"], motion=motion_prompt, user_api_key=user_api_key)
        options = {**options, "original_photo": source, "mute": True, "prefer_video_copy": True}
        source = generated_video
    elif motion_prompt is not None:
        animation = destination / "Animation.gif"
        generate_animation(source, animation, duration=options["duration"], motion=motion_prompt)
        options = {**options, "original_photo": source}
        source = animation
    info = convert(source, destination, **options)
    movie = destination / "LivePhoto.mov"
    with ZipFile(destination / "LivePhoto.zip", "w", compression=ZIP_STORED) as archive:
        for name in ("LivePhoto.jpg", movie.name):
            archive.write(destination / name, arcname=name)
    write_preview(movie, destination / "preview.mp4", [
        "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-map_metadata", "-1",
        "-movflags", "+faststart",
    ])
    if photo_mode != "video":
        write_preview(movie, destination / "preview.gif", [
            "-filter_complex_threads", "2", "-filter_complex",
            "[0:v:0]fps=12:round=up,scale=360:360:force_original_aspect_ratio=decrease:"
            "force_divisible_by=2,split[frames][colors];"
            "[colors]palettegen=max_colors=128[palette];"
            "[frames][palette]paletteuse=dither=bayer[animation]",
            "-map", "[animation]", "-an", "-loop", "0",
        ])
    return info


def finish_job(root, job_id, work, options, motion_prompt, photo_mode, user_api_key):
    destination = work / "result"
    destination.mkdir()
    info = process_job(work / "input", destination, options, motion_prompt, photo_mode, user_api_key)
    base = f"/api/results/{job_id}"
    data = {
        **info,
        "id": job_id,
        "image_url": f"{base}/LivePhoto.jpg",
        "video_url": f"{base}/LivePhoto.mov",
        "download_url": f"{base}/LivePhoto.zip",
    }
    if (destination / "preview.mp4").is_file():
        data["preview_url"] = f"{base}/preview.mp4"
    if (destination / "preview.gif").is_file():
        data["motion_preview_url"] = f"{base}/preview.gif"
    if (destination / "Animation.gif").is_file():
        data["animation_url"] = f"{base}/Animation.gif"
    if (destination / "Generated.mp4").is_file():
        data["generated_video_url"] = f"{base}/Generated.mp4"
    destination.rename(root / job_id)
    return data


def finish_gif(root, job_id, work, *, has_image, prompt, duration, count, user_api_key):
    destination = work / "result"
    destination.mkdir()
    filenames = generate_gifs(destination, source=work / "input" if has_image else None,
                              duration=duration, prompt=prompt, count=count, user_api_key=user_api_key)
    base = f"/api/results/{job_id}"
    items = [{"filename": name, "preview_url": f"{base}/{name}?preview=1",
              "download_url": f"{base}/{name}"} for name in filenames]
    data = {"id": job_id, "items": items, "preview_url": items[0]["preview_url"],
            "download_url": items[0]["download_url"], "bundle_url": f"{base}/Animations.zip"}
    with ZipFile(destination / "Animations.zip", "w", compression=ZIP_STORED) as archive:
        for name in filenames:
            archive.write(destination / name, arcname=name)
    destination.rename(root / job_id)
    return data


async def run_job(state, job_id, work, finish):
    job = state.jobs[job_id]
    try:
        job.body = await asyncio.to_thread(finish, state.results, job_id, work)
        job.status = 200
    except (AnimationError, PhotoVideoError, PhotoInputError) as exc:
        job.status, job.body = exc.status_code, {"error": str(exc)}
    except ConversionError as exc:
        job.status, job.body = 422, {"error": str(exc)}
    except Exception as exc:
        log.exception("生成任务 %s 失败", job_id)
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            job.status, job.body = 507, {"error": "服务器临时存储空间不足，请稍后重新上传。"}
        else:
            job.status, job.body = 500, {"error": f"服务器未能完成生成，请提供任务编号 {job_id[:8]} 以便排查。"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        job.expires_at = time.monotonic() + RESULT_TTL
        state.conversions.release()


def prepare_live_photo(form):
    if "openai_key" in form:
        raise ValueError("请到 GIF 工坊使用个人 OpenAI API Key 生成动图。")
    upload = form.get("file")
    if not isinstance(upload, UploadFile) or not upload.size:
        raise HTTPException(400, "请选择照片、动态 GIF 或视频。")
    if upload.size > MAX_UPLOAD:
        raise HTTPException(413, TOO_LARGE)
    duration = parse_number(form, "duration", 3, 2, 3, "播放时长")
    options = {
        "start": parse_number(form, "start", 0, 0, 24 * 60 * 60, "起始时间"),
        "duration": duration,
        "cover": parse_number(form, "cover", None, 0, duration, "封面时间"),
        "mute": form.get("mute") == "1",
    }
    # 仅在用户选择对应的付费服务后发送照片，普通视频和 GIF 在本地转换。
    animate = form.get("animate", "")
    if animate not in ("", "0", "1", "video", "video-personal"):
        raise ValueError("请选择有效的照片生成方式。")
    # 单独标记个人付费模式，避免缺少密钥时意外使用站点余额。
    user_api_key = None
    if animate == "video-personal":
        values = form.getlist("bailian_key")
        if len(values) != 1 or not isinstance(values[0], str) or not values[0].strip():
            raise ValueError("请填写本次使用的北京地域百炼 API Key。")
        user_api_key = values[0].strip()
    elif "bailian_key" in form:
        raise ValueError("个人百炼 API Key 仅用于本次万相视频生成。")
    photo_mode = "video" if animate in ("video", "video-personal") else "gif"
    motion_prompt = None
    if animate == "1" or photo_mode == "video":
        motion_prompt = form.get("motion_prompt", "")
        if not isinstance(motion_prompt, str) or len(motion_prompt) > MAX_MOTION_LENGTH:
            raise ValueError(f"动作描述最多 {MAX_MOTION_LENGTH} 字。")
        if options["start"] != 0:
            raise ValueError("静态照片生成动画时，起始时间应为 0。")
    return upload, partial(finish_job, options=options, motion_prompt=motion_prompt,
                           photo_mode=photo_mode, user_api_key=user_api_key)


def prepare_gif(form):
    mode = form.get("mode")
    if mode not in ("text", "image"):
        raise ValueError("请选择文字生成或静态图生成。")
    prompt = form.get("prompt")
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= MAX_MOTION_LENGTH:
        raise ValueError(f"请填写 1–{MAX_MOTION_LENGTH} 字的 GIF 提示词。")
    keys = form.getlist("openai_key")
    key = validate_personal_key(keys[0] if len(keys) == 1 else None)
    counts = form.getlist("count")
    raw_count = counts[0] if counts else "1"
    if (len(counts) > 1 or not isinstance(raw_count, str) or not re.fullmatch(r"[0-9]{1,2}", raw_count)
            or not 1 <= int(raw_count) <= MAX_GIF_COUNT):
        raise ValueError(f"生成数量应为 1 到 {MAX_GIF_COUNT} 的整数。")
    duration = parse_number(form, "duration", 3, 2, 3, "播放时长")
    upload = form.get("file")
    if mode == "image":
        if not isinstance(upload, UploadFile) or not upload.size:
            raise ValueError("请选择一张静态 JPG、PNG 或 WebP 图片。")
        if upload.size >= MAX_PHOTO_BYTES:
            raise HTTPException(413, GIF_TOO_LARGE)
    elif upload is not None:
        raise ValueError("文字生成模式仅接受提示词，请移除参考图或切换生成方式。")
    return upload, partial(finish_gif, has_image=mode == "image", prompt=prompt.strip(),
                           duration=duration, count=int(raw_count), user_api_key=key)


async def convert_upload(request):
    return await submit_job(request, prepare_live_photo, MAX_UPLOAD, TOO_LARGE, max_fields=7)


async def gif_upload(request):
    return await submit_job(request, prepare_gif, MAX_PHOTO_BYTES, GIF_TOO_LARGE, max_fields=5)


async def submit_job(request, prepare, upload_limit, size_error, *, max_fields):
    max_body = upload_limit + 1024 * 1024
    try:
        declared_size = int(request.headers.get("content-length", "0"))
    except ValueError:
        return error("上传请求格式无效。", 400)
    if declared_size > max_body:
        return error(size_error, 413)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        return error("请使用网页中的文件上传控件。", 415)
    state = request.app.state
    if state.conversions.locked():
        return error("已有两个任务正在处理，请稍后再提交。", 429)
    if len(state.jobs) >= MAX_RESULTS:
        # Failed validations occupy no result storage and should not block new uploads.
        oldest_failure = next((key for key, job in state.jobs.items() if job.status >= 400), None)
        if oldest_failure is None:
            return error("临时结果空间已满，请稍后再提交。", 503)
        del state.jobs[oldest_failure]

    bytes_received = 0

    async def bounded_receive():
        nonlocal bytes_received
        message = await request.receive()
        bytes_received += len(message.get("body", b""))
        if bytes_received > max_body:
            raise MultiPartException(size_error)
        return message

    bounded = Request(request.scope, receive=bounded_receive)
    await state.conversions.acquire()
    work = None
    task = None
    try:
        async with bounded.form(max_files=1, max_fields=max_fields, max_part_size=2048) as form:
            try:
                upload, finish = prepare(form)
            except HTTPException as exc:
                return error(exc.detail, exc.status_code)
            work = Path(tempfile.mkdtemp(prefix="incoming-", dir=state.results))
            if upload is not None:
                # 使用固定文件名，后续按文件内容识别格式。
                with (work / "input").open("wb") as destination:
                    await asyncio.to_thread(shutil.copyfileobj, upload.file, destination)

        job_id = uuid.uuid4().hex
        job = Job({"status": "processing", "status_url": f"/api/jobs/{job_id}"})
        state.jobs[job_id] = job
        task = asyncio.create_task(run_job(state, job_id, work, finish))
        state.tasks.add(task)
        task.add_done_callback(state.tasks.discard)
    except HTTPException as exc:
        return error(size_error, 413) if exc.detail == size_error else error("无法读取提交的表单，请重新提交。", 400)
    except AnimationError as exc:
        return error(str(exc), exc.status_code)
    except ValueError as exc:
        return error(str(exc), 422)
    except OSError:
        log.exception("未能保存生成任务的输入")
        return error("服务器暂时无法保存上传文件，请稍后重新上传。", 503)
    finally:
        if task is None:
            if work:
                shutil.rmtree(work, ignore_errors=True)
            state.conversions.release()

    if "respond-async" in request.headers.get("prefer", "").lower():
        return reply(job.body, job.status)
    await asyncio.shield(task)
    return reply(job.body, job.status)


async def job_status(request):
    job = request.app.state.jobs.get(request.path_params["job_id"])
    if job is None or job.expires_at <= time.monotonic():
        return error(EXPIRED, 404)
    return reply(job.body, job.status)


async def create_sticker_pack(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        return error("请从 GIF 结果页提交贴纸包信息。", 415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 4096:
            return error("贴纸包信息过长。", 413)
        body.extend(chunk)
    try:
        fields = json.loads(body)
    except (ValueError, RecursionError):
        return error("贴纸包信息格式无效。", 400)
    if not isinstance(fields, dict):
        return error("请填写贴纸包信息。", 422)
    token, owner, title = (fields.get(key) for key in ("bot_token", "user_id", "title"))
    if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{1,128}", token):
        return error("请填写 BotFather 提供的 Bot Token。", 422)
    if not isinstance(owner, str) or not re.fullmatch(r"[1-9][0-9]{0,15}", owner) or int(owner) >= 2**52:
        return error("请填写贴纸包所有者的 Telegram 数字用户 ID。", 422)
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 64:
        return error("请填写 1–64 字的贴纸包名称。", 422)

    state = request.app.state
    job_id = request.path_params["job_id"]
    job = state.jobs.get(job_id)
    if job is None or job.expires_at <= time.monotonic():
        return error(EXPIRED, 404)
    if job.status != 200 or not job.body.get("items"):
        return error("请先完成 GIF 生成。", 409)
    if job.publishing:
        return error("正在为这批动图创建贴纸包，请稍后再查询。", 409)
    if state.conversions.locked():
        return error("已有两个任务正在处理，请稍后再提交。", 429)
    await state.conversions.acquire()
    job.publishing = True
    # 文件列表取自本次生成的服务端结果；客户端只能指定包名和所有者。
    gifs = [state.results / job_id / item["filename"] for item in job.body["items"]]

    async def publish():
        try:
            url = await asyncio.to_thread(publish_sticker_set, gifs, bot_token=token,
                                          user_id=int(owner), title=title.strip(), job_id=job_id)
            return reply({"install_url": url})
        except TelegramStickerError as exc:
            return error(str(exc), exc.status_code)
        except Exception:
            # Telegram 的上游请求 URL 含 Bot Token，避免将原始异常写入日志。
            log.error("创建 Telegram 贴纸包失败，任务 %s", job_id)
            return error("暂时无法创建贴纸包，请稍后重试。", 502)
        finally:
            job.publishing = False
            state.conversions.release()

    task = asyncio.create_task(publish())
    state.tasks.add(task)
    task.add_done_callback(state.tasks.discard)
    return await asyncio.shield(task)


async def result(request):
    job_id = request.path_params["job_id"]
    filename = request.path_params["filename"]
    if not RESULT_NAME.fullmatch(job_id) or filename not in RESULT_FILES:
        return error("找不到这个文件。", 404)
    job = request.app.state.jobs.get(job_id)
    if job is None or job.expires_at <= time.monotonic():
        return error(EXPIRED, 404)
    path = request.app.state.results / job_id / filename
    if job.status != 200 or not path.is_file():
        return error("这个文件尚未生成。", 404)
    media_type, download = RESULT_FILES[filename]
    if media_type == "image/gif" and request.query_params.get("preview") == "1":
        download = False
    return FileResponse(
        path, media_type=media_type,
        filename=filename if download else None,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


app = Starlette(routes=[
    Route("/api/convert", convert_upload, methods=["POST"]),
    Route("/api/gifs", gif_upload, methods=["POST"]),
    Route("/api/jobs/{job_id}", job_status),
    Route("/api/jobs/{job_id}/telegram-stickers", create_sticker_pack, methods=["POST"]),
    Route("/api/results/{job_id}/{filename}", result),
    Mount("/", StaticFiles(directory=ROOT / "dist", html=True)),
], lifespan=lifespan)
