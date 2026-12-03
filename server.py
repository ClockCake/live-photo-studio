import asyncio
import contextlib
import errno
import logging
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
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
from openai_animation import AnimationError, generate_animation
from photo_input import MAX_MOTION_LENGTH, PhotoInputError


ROOT = Path(__file__).resolve().parent
MAX_UPLOAD = 100 * 1024 * 1024
MAX_BODY = MAX_UPLOAD + 1024 * 1024
RESULT_TTL = 30 * 60
MAX_RESULTS = 96
TOO_LARGE = "文件大小上限为 100 MB。"
EXPIRED = "链接已过期或服务已重启。请重新生成实况照片。"
RESULT_NAME = re.compile(r"[0-9a-f]{32}")
RESULT_FILES = {
    "LivePhoto.jpg": ("image/jpeg", False),
    "LivePhoto.mov": ("video/quicktime", True),
    "preview.mp4": ("video/mp4", False),
    "preview.gif": ("image/gif", False),
    "LivePhoto.zip": ("application/zip", True),
    "Animation.gif": ("image/gif", True),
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


async def prune_results(state):
    while True:
        await asyncio.sleep(60)
        now = time.monotonic()
        for key, job in list(state.jobs.items()):
            if job.expires_at <= now:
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


async def run_job(state, job_id, work, options, motion_prompt, photo_mode, user_api_key):
    job = state.jobs[job_id]
    try:
        job.body = await asyncio.to_thread(
            finish_job, state.results, job_id, work, options, motion_prompt, photo_mode, user_api_key,
        )
        job.status = 200
    except (AnimationError, PhotoVideoError, PhotoInputError) as exc:
        job.status, job.body = exc.status_code, {"error": str(exc)}
    except ConversionError as exc:
        job.status, job.body = 422, {"error": str(exc)}
    except Exception as exc:
        log.exception("Failed to create Live Photo for job %s", job_id)
        if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
            job.status, job.body = 507, {"error": "服务器临时存储空间不足，请稍后重新上传。"}
        else:
            job.status, job.body = 500, {"error": f"服务器无法写出实况文件，请提供任务编号 {job_id[:8]} 以便排查。"}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        job.expires_at = time.monotonic() + RESULT_TTL
        state.conversions.release()


async def convert_upload(request):
    try:
        declared_size = int(request.headers.get("content-length", "0"))
    except ValueError:
        return error("上传请求格式无效。", 400)
    if declared_size > MAX_BODY:
        return error(TOO_LARGE, 413)
    if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
        return error("请使用网页中的文件上传控件。", 415)
    state = request.app.state
    if state.conversions.locked():
        return error("已有两份素材正在转换，请稍后再提交。", 429)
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
        if bytes_received > MAX_BODY:
            raise MultiPartException(TOO_LARGE)
        return message

    bounded = Request(request.scope, receive=bounded_receive)
    await state.conversions.acquire()
    work = None
    task = None
    try:
        async with bounded.form(max_files=1, max_fields=7, max_part_size=2048) as form:
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.size:
                return error("请选择照片、动态 GIF 或视频。", 400)
            if upload.size > MAX_UPLOAD:
                return error(TOO_LARGE, 413)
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
                return error("请选择有效的照片生成方式。", 422)
            # 单独标记个人付费模式，避免缺少密钥时意外使用站点余额。
            user_api_key = None
            if animate == "video-personal":
                values = form.getlist("bailian_key")
                if len(values) != 1 or not isinstance(values[0], str) or not values[0].strip():
                    return error("请填写本次使用的北京地域百炼 API Key。", 422)
                user_api_key = values[0].strip()
            elif "bailian_key" in form:
                return error("个人百炼 API Key 仅用于本次万相视频生成。", 422)
            photo_mode = "video" if animate in ("video", "video-personal") else "gif"
            motion_prompt = None
            if animate == "1" or photo_mode == "video":
                motion_prompt = form.get("motion_prompt", "")
                if not isinstance(motion_prompt, str) or len(motion_prompt) > MAX_MOTION_LENGTH:
                    return error(f"动作描述最多 {MAX_MOTION_LENGTH} 字。", 422)
                if options["start"] != 0:
                    return error("静态照片生成动画时，起始时间应为 0。", 422)
            work = Path(tempfile.mkdtemp(prefix="incoming-", dir=state.results))
            # Identify the upload by content. Never use a client filename as a local path.
            with (work / "input").open("wb") as destination:
                await asyncio.to_thread(shutil.copyfileobj, upload.file, destination)

        job_id = uuid.uuid4().hex
        job = Job({"status": "processing", "status_url": f"/api/jobs/{job_id}"})
        state.jobs[job_id] = job
        task = asyncio.create_task(run_job(state, job_id, work, options, motion_prompt, photo_mode, user_api_key))
        state.tasks.add(task)
        task.add_done_callback(state.tasks.discard)
    except HTTPException as exc:
        return error(TOO_LARGE, 413) if exc.detail == TOO_LARGE else error("无法读取上传表单，请重新选择文件。", 400)
    except ValueError as exc:
        return error(str(exc), 422)
    except OSError:
        log.exception("Could not accept Live Photo upload")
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
    return FileResponse(
        path, media_type=media_type,
        filename=filename if download else None,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


app = Starlette(routes=[
    Route("/api/convert", convert_upload, methods=["POST"]),
    Route("/api/jobs/{job_id}", job_status),
    Route("/api/results/{job_id}/{filename}", result),
    Mount("/", StaticFiles(directory=ROOT / "dist", html=True)),
], lifespan=lifespan)
