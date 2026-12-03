"""Create a paired Apple Live Photo from an animated GIF or video."""

from __future__ import annotations

import json
import logging
import math
import re
import struct
import subprocess
import tempfile
import uuid
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError


class ConversionError(Exception):
    """A conversion failure that can be shown in the upload interface."""


_FRAME_RATE = 30
_TIMESCALE = 600
_MAX_PIXELS = 64_000_000
_CONTENT_IDENTIFIER = b"com.apple.quicktime.content.identifier"
_STILL_IMAGE_TIME = b"com.apple.quicktime.still-image-time"
_JPEG_DEMUXERS = {"image2", "image2pipe", "jpeg_pipe", "jpegls_pipe"}
_IMAGE_DEMUXERS = _JPEG_DEMUXERS | {"bmp_pipe", "png_pipe", "tiff_pipe", "webp_pipe"}
_GIF_DEMUXERS = {"gif", "gif_pipe"}
_FORMATS = ",".join(sorted(_IMAGE_DEMUXERS | _GIF_DEMUXERS | {
    "apng", "avi", "flv", "m4v", "matroska", "webm", "mjpeg", "mov", "mp4",
    "m4a", "3gp", "3g2", "mj2", "mpeg", "mpegts", "mpegtsraw",
}))
_INPUT_OPTIONS = ["-protocol_whitelist", "file", "-format_whitelist", _FORMATS]
_DECODER_OPTIONS = [*_INPUT_OPTIONS, "-threads", "2", "-max_pixels", str(_MAX_PIXELS)]
_FFMPEG_OPTIONS = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-filter_threads", "2"]
# 将非方形像素还原为显示比例。奇数边仅在右侧或底部补一个像素，以适配 H.264。
_NATIVE_SIZE = (
    "scale=w='max(iw,round(ih*dar))':h='max(ih,round(iw/dar))':flags=lanczos,"
    "setsar=1,pad=ceil(iw/2)*2:ceil(ih/2)*2:0:0"
)
_MEDIA_ERROR = "无法读取这个文件。请使用完整的动态 GIF 或可播放的视频。"
_STILL_ERROR = "这份素材只有一张画面。静态 JPG、PNG 或 WebP 可选择 AI 生成动画，单帧 GIF 可先另存为 PNG。"
# JPEG 扫描区内，FF 00 是转义字节，D0–D7 是重启标记，其余标记表示扫描结束。
_JPEG_SCAN_END = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")


def _run(command: list[str], *, timeout: int, error: str = _MEDIA_ERROR) -> bytes:
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise ConversionError("处理超时。请尝试更短或分辨率更小的文件。") from exc
    except FileNotFoundError as exc:
        raise ConversionError("服务器缺少媒体转换组件。") from exc
    except subprocess.CalledProcessError as exc:
        logging.getLogger(__name__).warning("%s failed: %s", command[0], exc.stderr[-1200:].decode(errors="replace").strip())
        raise ConversionError(error) from exc
    return result.stdout


def _probe(path: Path) -> dict:
    return json.loads(_run([
        "ffprobe", "-v", "error", *_DECODER_OPTIONS,
        "-show_entries",
        "format=format_name,duration:format_tags=major_brand:"
        "stream=index,id,codec_type,codec_name,codec_tag_string,pix_fmt,field_order,width,height,sample_aspect_ratio,"
        "start_pts,nb_frames,duration:stream_disposition=attached_pic:stream_side_data=side_data_type",
        "-of", "json", str(path),
    ], timeout=15))


def _positive_duration(value: object) -> float | None:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _atom(atom_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", len(payload) + 8, atom_type) + payload


def _full_atom(atom_type: bytes, payload: bytes, flags: int = 0) -> bytes:
    return _atom(atom_type, struct.pack(">I", flags) + payload)


def _entries(atom_type: bytes, *values: int) -> bytes:
    return _full_atom(atom_type, struct.pack(">" + "I" * len(values), *values))


def _identifier_metadata(identifier: str) -> bytes:
    key_id = struct.pack(">I", 1)
    handler = _full_atom(b"hdlr", b"\0" * 4 + b"mdta" + b"\0" * 14)
    keys = _full_atom(b"keys", key_id + _atom(b"mdta", _CONTENT_IDENTIFIER))
    value = _full_atom(b"data", b"\0" * 4 + identifier.encode("ascii"), flags=1)
    items = _atom(b"ilst", _atom(key_id, value))
    return _atom(b"meta", handler + keys + items)


def _handler(component: bytes, subtype: bytes, name: bytes, flags: int = 0) -> bytes:
    body = component + subtype + b"appl" + struct.pack(">II", flags, 0)
    return _full_atom(b"hdlr", body + bytes([len(name)]) + name)


def _timed_marker(track_id: int, video_track_id: int, offset: int, cover_tick: int, sample_size: int) -> bytes:
    frame_ticks = _TIMESCALE // _FRAME_RATE
    # An empty edit delays the single sample until the selected frame.
    speed = 1 << 16
    edits = struct.pack(">IiI", frame_ticks, 0, speed)
    if cover_tick:
        edits = struct.pack(">IiI", cover_tick, -1, speed) + edits
    edit_list = _full_atom(b"elst", struct.pack(">I", len(edits) // 12) + edits)
    identity_matrix = struct.pack(">9I", speed, 0, 0, 0, speed, 0, 0, 0, 1 << 30)
    track_header = _full_atom(
        b"tkhd",
        struct.pack(">5I", 0, 0, track_id, 0, cover_tick + frame_ticks)
        + b"\0" * 16 + identity_matrix + b"\0" * 8,
        flags=15,
    )
    media_header = _full_atom(
        b"mdhd", struct.pack(">4I2H", 0, 0, _TIMESCALE, frame_ticks, 0x55C4, 0)
    )
    media_handler = _handler(b"mhlr", b"meta", b"Core Media Metadata", flags=1)
    info_header = _full_atom(b"gmin", struct.pack(">4HI", 0x40, 0x8000, 0x8000, 0x8000, 0))
    data_handler = _handler(b"dhlr", b"alis", b"Core Media Data Handler")
    data_reference = _full_atom(b"dref", struct.pack(">I", 1) + _full_atom(b"alis", b"", flags=1))

    key_id = struct.pack(">I", 1)
    key = _atom(b"keyd", b"mdta" + _STILL_IMAGE_TIME)
    data_type = _atom(b"dtyp", struct.pack(">II", 0, 65))  # QuickTime signed 8-bit integer
    key_table = _atom(b"keys", _atom(key_id, key + data_type))
    metadata_entry = _atom(b"mebx", b"\0" * 6 + struct.pack(">H", 1) + key_table)
    description = _full_atom(b"stsd", key_id + metadata_entry)
    timing = _entries(b"stts", 1, 1, frame_ticks)
    sample_to_chunk = _entries(b"stsc", 1, 1, 1, 1)
    sizes = _entries(b"stsz", sample_size, 1)
    chunk = _entries(b"stco", 1, offset)
    table = _atom(b"stbl", description + timing + sample_to_chunk + sizes + chunk)
    info = _atom(b"minf", _atom(b"gmhd", info_header) + data_handler + _atom(b"dinf", data_reference) + table)
    media = _atom(b"mdia", media_header + media_handler + info)
    reference = _atom(b"tref", _atom(b"cdsc", struct.pack(">I", video_track_id)))
    return _atom(b"trak", track_header + _atom(b"edts", edit_list) + reference + media)


def _movie_atom_positions(handle, file_length: int) -> tuple[int, int]:
    media_start = None
    position = 0
    while position + 8 <= file_length:
        handle.seek(position)
        size, atom_type = struct.unpack(">I4s", handle.read(8))
        if size < 8 or position + size > file_length:
            break
        if atom_type == b"mdat":
            media_start = position
        if atom_type == b"moov" and media_start is not None and position + size == file_length:
            handle.seek(media_start)
            if media_start + struct.unpack(">I", handle.read(4))[0] == position:
                return media_start, position
        position += size
    raise ConversionError("无法写入实况照片的影片元数据。")


def _pair_movie(movie: Path, identifier: str, cover_tick: int, video_track_id: int) -> None:
    # The encoder writes mdat immediately before its final moov. Appending the
    # marker to mdat leaves the existing audio and video chunk offsets intact.
    marker = _atom(struct.pack(">I", 1), b"\0")
    with movie.open("r+b") as handle:
        media_start, movie_start = _movie_atom_positions(handle, movie.stat().st_size)
        handle.seek(movie_start + 8)
        movie_payload = bytearray(handle.read())
        header_size, header_type = struct.unpack_from(">I4s", movie_payload)
        if header_type != b"mvhd" or header_size < 108:
            raise ConversionError("无法写入实况照片的影片元数据。")
        track_id = struct.unpack_from(">I", movie_payload, header_size - 4)[0]
        struct.pack_into(">I", movie_payload, header_size - 4, track_id + 1)
        metadata_track = _timed_marker(track_id, video_track_id, movie_start, cover_tick, len(marker))
        updated_movie = _atom(b"moov", bytes(movie_payload) + metadata_track + _identifier_metadata(identifier))
        handle.seek(media_start)
        handle.write(struct.pack(">I", movie_start - media_start + len(marker)))
        handle.seek(movie_start)
        handle.write(marker)
        handle.write(updated_movie)
        handle.truncate()


def _pair_jpeg(jpeg: Path, identifier: str, *, original: Path | None = None, orientation: int = 1) -> None:
    # Apple MakerNote 的 0x0011 标签包含与 MOV 相同的资源标识。
    identifier_bytes = identifier.encode("ascii") + b"\0"
    apple_header = b"Apple iOS\0\0\x01MM"
    note_value_offset = len(apple_header) + struct.calcsize(">HHHIII")
    apple_note = apple_header + struct.pack(
        ">HHHIII", 1, 0x0011, 2, len(identifier_bytes), note_value_offset, 0,
    ) + identifier_bytes
    tiff_header = b"MM" + struct.pack(">HI", 42, 8)
    orientation_entry = struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
    exif_ifd_offset = len(tiff_header) + len(orientation_entry) + struct.calcsize(">HHHIII")
    maker_note_offset = exif_ifd_offset + struct.calcsize(">HHHIII")
    image_ifd = struct.pack(">H", 2) + orientation_entry + struct.pack(">HHIII", 0x8769, 4, 1, exif_ifd_offset, 0)
    # ImageIO 只把类型为 UNDEFINED（7）的 MakerNote 识别为苹果资源标识。
    exif_ifd = struct.pack(">HHHIII", 1, 0x927C, 7, len(apple_note), maker_note_offset, 0)
    payload = b"Exif\0\0" + tiff_header + image_ifd + exif_ifd + apple_note
    app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload

    data = (original or jpeg).read_bytes()
    invalid = "JPEG 封面数据不完整，请将原照片重新保存后上传。"
    if not data.startswith(b"\xff\xd8"):
        raise ConversionError(invalid)
    view = memoryview(data)
    with jpeg.open("wb") as output:
        output.write(data[:2] + app1)
        offset = keep_from = 2
        while offset < len(data) and data[offset] == 0xFF:
            marker_at = offset + 1
            while marker_at < len(data) and data[marker_at] == 0xFF:
                marker_at += 1
            if marker_at >= len(data):
                break
            marker = data[marker_at]
            if marker == 0xD9:
                # 忽略主图 EOI 后拼接的旧动态照片视频或辅助图像。
                output.write(view[keep_from:marker_at + 1])
                return
            if marker == 0x01:  # TEM 是无长度字段的独立标记。
                offset = marker_at + 1
                continue
            size_at = marker_at + 1
            size = int.from_bytes(view[size_at:size_at + 2], "big")
            end = size_at + size
            if size < 2 or end > len(data):
                break
            if marker == 0xE1 or (marker == 0xE2 and data.startswith(b"MPF\0", size_at + 2)):
                # 替换旧 EXIF/XMP，去掉指向辅助图的偏移，保留 ICC、颜色变换及所有压缩扫描数据。
                output.write(view[keep_from:offset])
                keep_from = end
            if marker == 0xDA:
                next_marker = _JPEG_SCAN_END.search(data, end)
                if next_marker is None:
                    break
                end = next_marker.start()
            offset = end
    raise ConversionError(invalid)


def _original_cover(source: Path, photo: Path, identifier: str) -> tuple[int, int]:
    try:
        with Image.open(source, formats=("JPEG", "PNG", "WEBP")) as image:
            if image.width * image.height > _MAX_PIXELS:
                raise ConversionError("原照片超过 6400 万像素，请使用较小的照片。")
            if getattr(image, "n_frames", 1) != 1:
                raise ConversionError("原图封面需要单张静态照片，请先将所选画面另存为 JPG 或 PNG。")
            if image.format == "JPEG":
                orientation = image.getexif().get(0x0112, 1)
                if orientation not in range(1, 9):
                    orientation = 1
                _pair_jpeg(photo, identifier, original=source, orientation=orientation)
                return image.size[::-1] if orientation >= 5 else image.size

            # PNG / WebP 先应用拍摄方向，透明像素与白底合成后用高质量 JPEG 保存。
            icc = image.info.get("icc_profile")
            still = ImageOps.exif_transpose(image)
            if still.mode.startswith("I;16"):
                still = still.convert("I").point(lambda value: value / 257).convert("L")
            if still.has_transparency_data:
                rgba = still.convert("RGBA")
                background = Image.new("RGB", rgba.size, "white")
                background.paste(rgba, mask=rgba.getchannel("A"))
                still = background
            elif still.mode not in ("RGB", "L"):
                still = still.convert("RGB")
            still.save(photo, format="JPEG", quality=98, subsampling=0, icc_profile=icc)
            _pair_jpeg(photo, identifier)
            return still.size
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ConversionError("无法读取原图封面，请上传完整的静态 JPG、PNG 或 WebP。") from exc


def _clip_input(source: Path, kind: str, start: float) -> tuple[list[str], str]:
    options = []
    timeline = f"fps={_FRAME_RATE}:start_time=0"
    if kind == "gif":
        # GIF 需要从头合成画面，再按时间截取，才能正确还原帧间的局部更新。
        options += ["-f", "gif", "-ignore_loop", "1"]
        if start:
            timeline += f",trim=start={start:.6f},setpts=PTS-STARTPTS"
    elif start:
        options += ["-ss", f"{start:.6f}"]
    return [*_DECODER_OPTIONS, *options, "-i", str(source)], timeline


def _encode_segment(
    source_input: list[str], timeline: str, movie: Path, *, duration: float,
    video_index: int, keep_audio: bool,
) -> None:
    audio_options = ["-an"]
    if keep_audio:
        # 音轨在裁剪和循环期间保留为 PCM，最终只编码一次 AAC。
        audio_options = [
            "-map", "0:a:0", "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le",
            "-af", "apad", "-shortest",
        ]
    _run([
        *_FFMPEG_OPTIONS, *source_input, "-t", f"{duration:.6f}", "-map", f"0:{video_index}",
        "-vf", f"{timeline},{_NATIVE_SIZE}",
        # 关闭 B 帧后，循环片段可按显示时间精确截断，直接复用编码数据。
        "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-bf", "0",
        "-pix_fmt", "yuv420p", "-threads:v", "2", *audio_options, "-map_metadata", "-1",
        "-map_chapters", "-1", "-movie_timescale", str(_TIMESCALE),
        "-video_track_timescale", str(_TIMESCALE), str(movie),
    ], timeout=90, error="无法解码所选片段或编码 MOV。请尝试另存为 MP4（H.264）再上传。")


def _copy_native_video(source: Path, segment: Path, video: dict, duration: float) -> bool:
    # 仅复用完整、从零开始且无需调整显示方向、尺寸或像素格式的 AVC 视频。
    expected = round(duration * _FRAME_RATE)
    if (video.get("codec_name") != "h264" or video.get("codec_tag_string") != "avc1"
            or video.get("pix_fmt") != "yuv420p" or video.get("field_order") != "progressive"
            or video.get("start_pts") != 0
            or video["width"] % 2 or video["height"] % 2
            or video.get("sample_aspect_ratio") not in (None, "N/A", "1:1")
            or any("display" in side.get("side_data_type", "").lower() for side in video.get("side_data_list", ()))
            or video.get("nb_frames") != str(expected)
            or not math.isclose(duration, expected / _FRAME_RATE, abs_tol=1e-6)
            or not math.isclose(_positive_duration(video.get("duration")) or 0, duration, abs_tol=1e-6)):
        return False
    try:
        # 平均帧率不能排除可变帧率；在至多 3 秒的候选片段里核对每个解码帧。
        details = json.loads(_run([
            "ffprobe", "-v", "error", *_DECODER_OPTIONS, "-select_streams", str(video["index"]),
            "-read_intervals", f"%+#{expected + 1}", "-show_frames", "-show_entries",
            "frame=pts_time,width,height,pix_fmt,interlaced_frame:frame_side_data=side_data_type",
            "-of", "json", str(source),
        ], timeout=30))
        frames = details.get("frames", ())
        if len(frames) != expected or any(
            not math.isclose(float(frame.get("pts_time", -1)), index / _FRAME_RATE, abs_tol=1e-6)
            or frame.get("width") != video["width"] or frame.get("height") != video["height"]
            or frame.get("pix_fmt") != "yuv420p" or frame.get("interlaced_frame")
            or any("display" in side.get("side_data_type", "").lower() for side in frame.get("side_data_list", ()))
            for index, frame in enumerate(frames)
        ):
            return False
        _run([
            *_FFMPEG_OPTIONS, *_DECODER_OPTIONS, "-i", str(source), "-map", f"0:{video['index']}",
            "-c:v", "copy", "-map_metadata", "-1", "-map_chapters", "-1",
            "-movie_timescale", str(_TIMESCALE), "-video_track_timescale", str(_TIMESCALE), str(segment),
        ], timeout=30)
    except (ConversionError, ValueError):
        return False
    return True


def _inspect_output(movie: Path) -> tuple[list, dict, int]:
    streams = _probe(movie).get("streams", [])
    video = next((stream for stream in streams if stream["codec_type"] == "video"), None)
    if not video or int(video.get("nb_frames", 0)) < 2:
        raise ConversionError("所选片段内没有足够的视频帧。请将起点提前或更换动态素材。")
    return streams, video, int(video["nb_frames"])


def convert(
    source: Path, destination: Path, *, start: float = 0, duration: float = 3,
    cover: float | None = None, mute: bool = False, original_photo: Path | None = None,
    prefer_video_copy: bool = False,
) -> dict:
    """Write LivePhoto.jpg and LivePhoto.mov. Cover time is relative to the clip."""
    if not math.isfinite(start) or start < 0:
        raise ConversionError("片段起点必须是非负秒数。")
    if not math.isfinite(duration) or not 2 <= duration <= 3:
        raise ConversionError("请选择 2 至 3 秒的实况时长。")
    if cover is not None and (not math.isfinite(cover) or cover < 0):
        raise ConversionError("封面时间必须是非负秒数。")

    source = source.resolve()
    probe = _probe(source)
    source_format = probe.get("format", {})
    demuxers = set(source_format.get("format_name", "").split(","))
    brand = source_format.get("tags", {}).get("major_brand", "").strip()
    if (demuxers & (_IMAGE_DEMUXERS | {"apng", "mjpeg"}) or
            brand in {"avif", "avis", "heic", "heix", "hevc", "hevx", "mif1", "msf1"}):
        raise ConversionError(_STILL_ERROR)
    kind = "gif" if demuxers & _GIF_DEMUXERS else "video"
    video = next((
        stream for stream in probe.get("streams", ())
        if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")
    ), None)
    if video is None or not video.get("width") or not video.get("height"):
        raise ConversionError("文件中没有可读取的视频画面。请上传动态 GIF 或视频。")
    if video.get("nb_frames") == "1" or (kind == "gif" and "gif_pipe" in demuxers):
        raise ConversionError(_STILL_ERROR)
    # 非方形像素展开后也遵守解码器的像素上限，避免极端比例耗尽内存。
    sar = video.get("sample_aspect_ratio", "1:1")
    if ":" in sar:
        sar_num, sar_den = map(int, sar.split(":"))
        if sar_num > 0 and sar_den > 0:
            display_pixels = video["width"] * video["height"] * max(sar_num, sar_den)
            if display_pixels > _MAX_PIXELS * min(sar_num, sar_den):
                raise ConversionError("素材按显示比例展开后超过 6400 万像素，请使用较小的素材。")
    available = _positive_duration(video.get("duration")) or _positive_duration(source_format.get("duration"))
    if available is not None and start >= available:
        raise ConversionError("片段起点已经超出原素材时长。")
    # Never let a long audio track extend a short visual clip with duplicate frames.
    segment_duration = min(duration, available - start) if available is not None else duration

    identifier = str(uuid.uuid4()).upper()
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as temp:
        working = Path(temp)
        movie = working / "LivePhoto.mov"
        photo = working / "LivePhoto.jpg"
        segment = working / "segment.mov"
        source_has_audio = any(s.get("codec_type") == "audio" for s in probe.get("streams", ()))
        source_input, timeline = _clip_input(source, kind, start)
        copied = (prefer_video_copy and mute and start == 0 and "mp4" in demuxers
                  and _copy_native_video(source, segment, video, duration))
        if not copied:
            _encode_segment(
                source_input, timeline, segment, duration=segment_duration, video_index=video["index"],
                keep_audio=source_has_audio and not mute and kind == "video",
            )
        streams, _, segment_frames = _inspect_output(segment)
        has_audio = any(stream["codec_type"] == "audio" for stream in streams)
        target_frames = round(duration * _FRAME_RATE)
        if segment_frames < target_frames or has_audio:
            mux_input = ["-i", str(segment)]
            if segment_frames < target_frames:
                # 拼接时间使用实际视频帧数，防止音轨尾部的零头在每次循环中累积。
                parts = working / "parts.ffconcat"
                entry = f"file {segment.name}\nduration {segment_frames / _FRAME_RATE:.9f}\n"
                parts.write_text(entry * math.ceil(target_frames / segment_frames), encoding="ascii")
                mux_input = ["-f", "concat", "-protocol_whitelist", "file", "-i", str(parts)]
            _run([
                *_FFMPEG_OPTIONS, *mux_input, "-t", f"{target_frames / _FRAME_RATE:.6f}",
                "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                "-af", "aresample=async=1:first_pts=0:min_hard_comp=0.001,apad", "-map_metadata", "-1",
                "-movie_timescale", str(_TIMESCALE), "-video_track_timescale", str(_TIMESCALE), str(movie),
            ], timeout=30, error="无法保存实况照片的影片片段。")
        else:
            segment.replace(movie)
        streams, output_video, frame_count = _inspect_output(movie)
        actual_duration = frame_count / _FRAME_RATE
        cover_from_original = original_photo is not None and cover is None
        if cover_from_original:
            cover_frame = 0
            cover_width, cover_height = _original_cover(original_photo, photo, identifier)
        else:
            target_cover = actual_duration / 2 if cover is None else cover
            cover_frame = round(min(target_cover, (frame_count - 1) / _FRAME_RATE) * _FRAME_RATE)
            # 从原片直接取对应帧，避免封面叠加影片的有损压缩，循环也使用同一套选帧规则。
            source_frame = cover_frame % segment_frames
            _run([
                *_FFMPEG_OPTIONS, *source_input, "-map", f"0:{video['index']}",
                "-vf", f"{timeline},select=eq(n\\,{source_frame}),{_NATIVE_SIZE}", "-frames:v", "1",
                "-q:v", "1", "-qmin", "1", "-pix_fmt", "yuvj444p", "-threads:v", "2",
                "-map_metadata", "-1", str(photo),
            ], timeout=90, error="无法从原素材中提取封面。请尝试更换片段起点。")
            if not photo.is_file():
                raise ConversionError("无法提取所选封面。")
            _pair_jpeg(photo, identifier)
            cover_width, cover_height = output_video["width"], output_video["height"]
        video_track_id = int(output_video["id"], 0)
        _pair_movie(movie, identifier, cover_frame * (_TIMESCALE // _FRAME_RATE), video_track_id)
        photo.replace(destination / photo.name)
        movie.replace(destination / movie.name)

    return {
        "duration": actual_duration,
        "cover_time": cover_frame / _FRAME_RATE,
        "cover_from_original": cover_from_original,
        "cover_width": cover_width,
        "cover_height": cover_height,
        "width": output_video["width"],
        "height": output_video["height"],
        "kind": kind,
        "has_audio": any(stream["codec_type"] == "audio" for stream in streams),
    }
