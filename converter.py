"""Create a paired Apple Live Photo from an animated GIF or video."""

from __future__ import annotations

import json
import logging
import math
import struct
import subprocess
import tempfile
import uuid
from pathlib import Path


class ConversionError(Exception):
    """A conversion failure that can be shown in the upload interface."""


_FRAME_RATE = 30
_TIMESCALE = 600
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
_DECODER_OPTIONS = [*_INPUT_OPTIONS, "-threads", "2", "-max_pixels", "64000000"]
_FFMPEG_OPTIONS = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-filter_threads", "2"]
_FIT = (
    "scale=w='max(2,min(1440,trunc(oh*dar/2)*2))':"
    "h='max(2,trunc(min(ih,min(1440,1440/dar))/2)*2)':flags=lanczos,setsar=1"
)
_MEDIA_ERROR = "无法读取这个文件。请使用完整的动态 GIF 或可播放的视频。"
_STILL_ERROR = "这是一张静态图片。请上传包含人物动作的动态 GIF 或视频。"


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
        "stream=index,id,codec_type,width,height,nb_frames,duration:stream_disposition=attached_pic",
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


def _pair_jpeg(jpeg: Path, identifier: str) -> None:
    # TIFF entries 0x8769 and 0x927C point to the EXIF subdirectory and Apple
    # MakerNote. Inside the MakerNote, tag 0x0011 stores the same movie UUID.
    identifier_bytes = identifier.encode("ascii") + b"\0"
    apple_header = b"Apple iOS\0\0\x01MM"
    note_value_offset = len(apple_header) + struct.calcsize(">HHHIII")
    apple_note = apple_header + struct.pack(
        ">HHHIII", 1, 0x0011, 2, len(identifier_bytes), note_value_offset, 0,
    ) + identifier_bytes
    tiff_header = b"MM" + struct.pack(">HI", 42, 8)
    exif_ifd_offset = len(tiff_header) + struct.calcsize(">HHHIII")
    maker_note_offset = exif_ifd_offset + struct.calcsize(">HHHIII")
    image_ifd = struct.pack(">HHHIII", 1, 0x8769, 4, 1, exif_ifd_offset, 0)
    exif_ifd = struct.pack(">HHHIII", 1, 0x927C, 7, len(apple_note), maker_note_offset, 0)
    exif = b"Exif\0\0" + tiff_header + image_ifd + exif_ifd + apple_note
    jpeg_data = jpeg.read_bytes()
    if not jpeg_data.startswith(b"\xff\xd8"):
        raise ConversionError("无法写入实况照片的封面元数据。")
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif
    jpeg.write_bytes(jpeg_data[:2] + app1 + jpeg_data[2:])


def _transcode(
    source: Path, movie: Path, *, start: float, duration: float,
    video_index: int, keep_audio: bool, kind: str, repeat: bool = False,
) -> None:
    input_options = ["-stream_loop", "-1"] if repeat else []
    output_seek = []
    if kind == "gif":
        # Decode composited frames before trimming a GIF, including disposal and delay.
        input_options += ["-f", "gif", "-ignore_loop", "1"]
        if start:
            output_seek = ["-ss", f"{start:.6f}"]
    elif start:
        input_options += ["-ss", f"{start:.6f}"]
    # Keep the selected segment in PCM so AAC encoder delay is incurred only
    # once, even when a short clip repeats several times.
    audio_options = ["-an"]
    if keep_audio:
        audio_options = ["-map", "0:a:0", "-ac", "2", "-ar", "48000"]
        if repeat:
            # Materialize gaps when the original audio ends before each video loop.
            audio_options += ["-c:a", "aac", "-b:a", "128k", "-af", "aresample=async=1:first_pts=0:min_hard_comp=0.001,apad"]
        else:
            audio_options += ["-c:a", "pcm_s16le", "-af", "apad", "-shortest"]
    _run([
        *_FFMPEG_OPTIONS, *_DECODER_OPTIONS, *input_options,
        "-i", str(source), *output_seek, "-t", f"{duration:.6f}", "-map", f"0:{video_index}",
        "-vf", f"{_FIT},fps={_FRAME_RATE}:start_time=0",
        "-c:v", "libx264", "-preset", "fast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-threads:v", "2", *audio_options, "-map_metadata", "-1",
        "-map_chapters", "-1", "-movie_timescale", str(_TIMESCALE),
        "-video_track_timescale", str(_TIMESCALE), str(movie),
    ], timeout=90, error="无法解码所选片段或编码 MOV。请尝试另存为 MP4（H.264）再上传。")


def _inspect_output(movie: Path) -> tuple[list, dict, int]:
    streams = _probe(movie).get("streams", [])
    video = next((stream for stream in streams if stream["codec_type"] == "video"), None)
    if not video or int(video.get("nb_frames", 0)) < 2:
        raise ConversionError("所选片段内没有足够的视频帧。请将起点提前或更换动态素材。")
    return streams, video, int(video["nb_frames"])


def convert(
    source: Path, destination: Path, *, start: float = 0, duration: float = 3,
    cover: float | None = None, mute: bool = False,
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
        _transcode(
            source, segment, start=start, duration=segment_duration, video_index=video["index"],
            keep_audio=source_has_audio and not mute and kind == "video", kind=kind,
        )
        streams, output_video, frame_count = _inspect_output(segment)
        has_audio = any(stream["codec_type"] == "audio" for stream in streams)
        if frame_count < round(duration * _FRAME_RATE):
            # Loop only the selected material. The intermediate also makes GIF timing,
            # non-seekable inputs, and videos without a declared length consistent.
            _transcode(
                segment, movie, start=0, duration=duration, video_index=output_video["index"],
                keep_audio=has_audio, kind="video", repeat=True,
            )
        elif has_audio:
            _run([
                *_FFMPEG_OPTIONS, "-i", str(segment), "-map", "0:v:0", "-map", "0:a:0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-map_metadata", "-1",
                "-movie_timescale", str(_TIMESCALE), "-video_track_timescale", str(_TIMESCALE), str(movie),
            ], timeout=30, error="无法保存影片声音。可选择静音后生成。")
        else:
            segment.replace(movie)
        streams, output_video, frame_count = _inspect_output(movie)
        actual_duration = frame_count / _FRAME_RATE
        target_cover = actual_duration / 2 if cover is None else cover
        cover_frame = round(min(target_cover, (frame_count - 1) / _FRAME_RATE) * _FRAME_RATE)
        _run([
            *_FFMPEG_OPTIONS, *_DECODER_OPTIONS, "-i", str(movie),
            "-map", "0:v:0", "-vf", f"select=eq(n\\,{cover_frame})", "-frames:v", "1",
            "-q:v", "2", "-map_metadata", "-1", str(photo),
        ], timeout=20, error="无法从影片中提取封面。请尝试更换片段起点。")
        if not photo.is_file():
            raise ConversionError("无法提取所选封面。")
        _pair_jpeg(photo, identifier)
        video_track_id = int(output_video["id"], 0)
        _pair_movie(movie, identifier, cover_frame * (_TIMESCALE // _FRAME_RATE), video_track_id)
        photo.replace(destination / photo.name)
        movie.replace(destination / movie.name)

    return {
        "duration": actual_duration,
        "cover_time": cover_frame / _FRAME_RATE,
        "width": output_video["width"],
        "height": output_video["height"],
        "kind": kind,
        "has_audio": any(stream["codec_type"] == "audio" for stream in streams),
    }
