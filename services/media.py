# services/media.py
"""
Media preflight inspection & validation via `ffprobe` + streaming SHA-256 (Phase 0.5).

Ensures corrupt containers, audio-only files, silent videos, oversized uploads,
and out-of-range durations are rejected cleanly before creating DB rows or enqueuing Celery.
"""

from dataclasses import dataclass, replace
import hashlib
import json
import math
from pathlib import Path
import subprocess

from core.config import (
    FFPROBE_BIN,
    FFPROBE_TIMEOUT_SECONDS,
    MEDIA_REQUIRE_FFPROBE,
    VIDEO_MAX_DURATION_SECONDS,
    VIDEO_MAX_SIZE_MB,
    VIDEO_MIN_DURATION_SECONDS,
    logger,
)

_HASH_CHUNK_BYTES = 1024 * 1024  # 1 MiB streaming read buffer


class MediaValidationError(ValueError):
    """Raised when an uploaded media file fails preflight inspection or policy checks."""


@dataclass(frozen=True)
class MediaProbeResult:
    probed: bool
    duration_seconds: float | None
    has_video: bool
    has_audio: bool
    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    audio_channels: int | None = None
    audio_sample_rate: int | None = None
    format_name: str | None = None
    size_bytes: int = 0
    sha256: str | None = None
    raw_metadata: dict | None = None


def compute_file_sha256(path: str | Path, *, chunk_size: int = _HASH_CHUNK_BYTES) -> str:
    """Compute SHA-256 hex digest using chunked reads so large videos never load into RAM."""
    file_path = Path(path)
    if not file_path.is_file():
        raise MediaValidationError("Uploaded video file could not be found on disk.")

    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _opt_int(value) -> int | None:
    if value is None or value == "":
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def _opt_nonneg_float(value) -> float | None:
    if value is None or value == "" or str(value).strip().upper() == "N/A":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def probe_media_file(
    path: str | Path,
    *,
    ffprobe_bin: str | None = None,
    timeout_s: int | None = None,
    require_ffprobe: bool | None = None,
) -> MediaProbeResult:
    """
    Inspect a local media file with `ffprobe` (`shell=False`) and extract stream/container metadata.

    When `ffprobe` is missing on PATH:
    - Raises `MediaValidationError` if `MEDIA_REQUIRE_FFPROBE` (or `require_ffprobe`) is True.
    - Logs a warning and returns a `probed=False` result when False so local dev isn't blocked.
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise MediaValidationError("Uploaded video file could not be found.")

    size_bytes = file_path.stat().st_size
    if size_bytes <= 0:
        raise MediaValidationError(
            "The uploaded video file is empty. Please record or select a valid video."
        )

    eff_bin = ffprobe_bin if ffprobe_bin is not None else FFPROBE_BIN
    eff_timeout = int(timeout_s if timeout_s is not None else FFPROBE_TIMEOUT_SECONDS)
    eff_require = (
        bool(require_ffprobe)
        if require_ffprobe is not None
        else bool(MEDIA_REQUIRE_FFPROBE)
    )

    cmd = [
        eff_bin,
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(file_path),
    ]

    try:
        proc = subprocess.run(
            cmd,
            shell=False,
            capture_output=True,
            text=True,
            timeout=eff_timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        if eff_require:
            logger.error(
                f"services.media - ffprobe binary {eff_bin!r} not found (MEDIA_REQUIRE_FFPROBE=True)"
            )
            raise MediaValidationError(
                "Server media validation utility (ffprobe) is unavailable. Please contact an administrator."
            ) from exc

        logger.warning(
            f"services.media - ffprobe binary {eff_bin!r} not found on PATH; "
            "skipping container probe because MEDIA_REQUIRE_FFPROBE=False."
        )
        return MediaProbeResult(
            probed=False,
            duration_seconds=None,
            has_video=True,
            has_audio=True,
            size_bytes=size_bytes,
            raw_metadata={"probed": False, "reason": "ffprobe_not_found"},
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning(f"services.media - ffprobe timed out after {eff_timeout}s on {file_path}")
        raise MediaValidationError(
            "Video inspection timed out. The file may be corrupted; please re-export as MP4 and try again."
        ) from exc

    if proc.returncode != 0:
        stderr_snippet = (proc.stderr or "").strip()[:200]
        logger.warning(
            f"services.media - ffprobe failed (exit={proc.returncode}): {stderr_snippet}"
        )
        raise MediaValidationError(
            "The uploaded file could not be read as a valid video. "
            "Please upload an uncorrupted MP4, MOV, or WebM recording."
        )

    try:
        payload = json.loads(proc.stdout or "")
    except json.JSONDecodeError as exc:
        raise MediaValidationError(
            "Could not parse media container metadata. Please upload a standard MP4, MOV, or WebM video."
        ) from exc

    if not isinstance(payload, dict):
        raise MediaValidationError(
            "Invalid media container metadata returned during preflight inspection."
        )

    raw_streams = payload.get("streams")
    streams = [s for s in raw_streams if isinstance(s, dict)] if isinstance(raw_streams, list) else []
    fmt = payload.get("format") if isinstance(payload.get("format"), dict) else {}

    video_stream = None
    audio_stream = None
    for stream in streams:
        ctype = str(stream.get("codec_type") or "").strip().lower()
        if ctype == "video" and video_stream is None:
            disposition = stream.get("disposition")
            if isinstance(disposition, dict) and disposition.get("attached_pic") == 1:
                continue
            video_stream = stream
        elif ctype == "audio" and audio_stream is None:
            audio_stream = stream

    has_video = video_stream is not None
    has_audio = audio_stream is not None

    video_codec = (str(video_stream.get("codec_name")).strip() or None) if (video_stream and video_stream.get("codec_name")) else None
    width = _opt_int(video_stream.get("width")) if video_stream else None
    height = _opt_int(video_stream.get("height")) if video_stream else None

    audio_codec = (str(audio_stream.get("codec_name")).strip() or None) if (audio_stream and audio_stream.get("codec_name")) else None
    audio_channels = _opt_int(audio_stream.get("channels")) if audio_stream else None
    audio_sample_rate = _opt_int(audio_stream.get("sample_rate")) if audio_stream else None

    # Prefer format.duration; fall back to stream duration only when format.duration is absent
    duration_seconds = _opt_nonneg_float(fmt.get("duration"))
    if duration_seconds is None:
        stream_durations = [
            d for d in (_opt_nonneg_float(s.get("duration")) for s in streams) if d is not None
        ]
        if stream_durations:
            duration_seconds = max(stream_durations)

    format_name = (str(fmt.get("format_name")).strip() or None) if fmt.get("format_name") else None

    summary = {
        "probed": True,
        "format_name": format_name,
        "duration_seconds": duration_seconds,
        "size_bytes": size_bytes,
        "stream_count": len(streams),
        "video": (
            {
                "codec_name": video_codec,
                "width": width,
                "height": height,
            }
            if has_video
            else None
        ),
        "audio": (
            {
                "codec_name": audio_codec,
                "channels": audio_channels,
                "sample_rate": audio_sample_rate,
            }
            if has_audio
            else None
        ),
    }

    return MediaProbeResult(
        probed=True,
        duration_seconds=duration_seconds,
        has_video=has_video,
        has_audio=has_audio,
        video_codec=video_codec,
        audio_codec=audio_codec,
        width=width,
        height=height,
        audio_channels=audio_channels,
        audio_sample_rate=audio_sample_rate,
        format_name=format_name,
        size_bytes=size_bytes,
        raw_metadata=summary,
    )


def validate_video_submission(
    path: str | Path,
    max_size_mb: float | None = None,
    min_duration_s: float | None = None,
    max_duration_s: float | None = None,
    *,
    require_ffprobe: bool | None = None,
    ffprobe_bin: str | None = None,
    timeout_s: int | None = None,
) -> MediaProbeResult:
    """
    Validate an uploaded educator video before DB persistence or Celery dispatch:
    - Non-empty file within `max_size_mb`
    - Valid readable media container (`ffprobe`)
    - Contains both a video track (`has_video`) and an audio track (`has_audio`)
    - Duration within `[min_duration_s, max_duration_s]`
    - Computes streaming SHA-256 checksum
    """
    file_path = Path(path)
    if not file_path.is_file():
        raise MediaValidationError("Uploaded video file could not be found.")

    size_bytes = file_path.stat().st_size
    if size_bytes <= 0:
        raise MediaValidationError(
            "The uploaded video file is empty. Please record or select a valid video."
        )

    eff_max_mb = float(max_size_mb if max_size_mb is not None else VIDEO_MAX_SIZE_MB)
    eff_min_s = float(min_duration_s if min_duration_s is not None else VIDEO_MIN_DURATION_SECONDS)
    eff_max_s = float(max_duration_s if max_duration_s is not None else VIDEO_MAX_DURATION_SECONDS)

    max_bytes = int(eff_max_mb * 1024 * 1024)
    if size_bytes > max_bytes:
        actual_mb = size_bytes / (1024 * 1024)
        raise MediaValidationError(
            f"Your video file is {actual_mb:.1f} MB, which exceeds the {eff_max_mb:.0f} MB upload limit. "
            "Please compress or record a shorter video."
        )

    probe = probe_media_file(
        file_path,
        ffprobe_bin=ffprobe_bin,
        timeout_s=timeout_s,
        require_ffprobe=require_ffprobe,
    )

    if probe.probed:
        if not probe.has_video and not probe.has_audio:
            raise MediaValidationError(
                "This file does not contain any playable video or audio streams. "
                "Please upload a valid MP4, MOV, or WebM video recording."
            )
        if not probe.has_video:
            raise MediaValidationError(
                "Your upload contains audio only without a video track. "
                "Please submit a video recording showing your teaching response."
            )
        if not probe.has_audio:
            raise MediaValidationError(
                "No audio track was detected in your video. "
                "Please make sure your microphone is unmuted and record a video with clear spoken audio."
            )
        if probe.duration_seconds is None:
            raise MediaValidationError(
                "Could not determine the duration of your video. "
                "Please re-export or record a standard MP4, MOV, or WebM file."
            )
        if probe.duration_seconds < eff_min_s:
            raise MediaValidationError(
                f"Your video is too short ({probe.duration_seconds:.1f}s). "
                f"Please record a response of at least {eff_min_s:.0f} seconds."
            )
        if probe.duration_seconds > eff_max_s:
            max_min = eff_max_s / 60.0
            raise MediaValidationError(
                f"Your video is too long ({probe.duration_seconds:.1f}s). "
                f"Please keep your response within {eff_max_s:.0f} seconds ({max_min:.1f} minutes)."
            )

    sha256_hex = compute_file_sha256(file_path)
    return replace(probe, size_bytes=size_bytes, sha256=sha256_hex)
