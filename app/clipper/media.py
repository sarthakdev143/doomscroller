"""ffmpeg and ffprobe helpers shared by the clipper."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from functools import lru_cache


class MediaError(RuntimeError):
    """ffmpeg, ffprobe or the input file failed."""


class Interrupted(Exception):
    """The app is shutting down and the signal reached ffmpeg too.

    Deliberately not a MediaError: nothing is wrong with the video, so the job
    must go back in the queue rather than be recorded as a failure.
    """


# ffmpeg exits 255 when it handles SIGTERM or SIGINT, whatever else it printed.
# -9 stays out: a group SIGKILL would kill Python too, so a -9 seen here means
# ffmpeg died alone, for example to the OOM killer, and retrying would loop.
_FFMPEG_INTERRUPTED = {255, -15, -2, -1}
_FFPROBE_INTERRUPTED = {-15, -2, -1}
_MIN_VIDEO_SEC = 1.0
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ and HLG


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool
    color_transfer: str = ""
    color_primaries: str = ""
    color_space: str = ""

    @property
    def is_hdr(self) -> bool:
        return self.color_transfer in _HDR_TRANSFERS


def require_tools() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        raise MediaError(f"{' and '.join(missing)} not found on PATH")


@lru_cache(maxsize=1)
def available_filters() -> frozenset[str]:
    """What this ffmpeg build can do. Empty if it cannot say."""
    try:
        proc = subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-filters"], stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return frozenset()
    rows = (line.split() for line in proc.stdout.splitlines())
    return frozenset(row[1] for row in rows if len(row) > 2 and "->" in row[2])


def require_space(path: object, min_bytes: int) -> None:
    """Stop now with a plain message, rather than with a raw ffmpeg error late in a long job."""
    free = shutil.disk_usage(path).free
    if free < min_bytes:
        raise MediaError(f"the disk is nearly full: {free / 1024 ** 3:.1f} GB free, and clipping needs "
                         f"{min_bytes / 1024 ** 3:.1f} GB. Free some space and try again.")


def _frame_rate(raw: str) -> float:
    try:
        top, _, bottom = (raw or "").partition("/")
        return float(top) / float(bottom or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _is_sideways(stream: dict) -> bool:
    """Phones store portrait video as rotated landscape; ffmpeg rotates on decode."""
    rotation = (stream.get("tags") or {}).get("rotate", 0)
    for side in stream.get("side_data_list") or []:
        rotation = side.get("rotation", rotation)
    try:
        return abs(int(float(rotation))) % 180 == 90
    except (TypeError, ValueError):
        return False


def _pixel_shape(stream: dict) -> tuple[int, int]:
    """Sample aspect ratio from ffprobe; "0:1", "N/A" or nothing all mean square."""
    top, _, bottom = str(stream.get("sample_aspect_ratio") or "").partition(":")
    try:
        num, den = int(top), int(bottom)
    except ValueError:
        return 1, 1
    return (num, den) if num > 0 and den > 0 else (1, 1)


def _seconds(raw: object) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.0


def probe(path: str) -> MediaInfo:
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, encoding="utf-8", errors="replace", timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError("ffprobe timed out") from exc
    if proc.returncode in _FFPROBE_INTERRUPTED:
        raise Interrupted("ffprobe was stopped")
    if proc.returncode != 0:
        raise MediaError(f"ffprobe failed: {proc.stderr[-400:]}")
    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams") or []
    # Cover art in an audio file reports itself as a video stream.
    video = next(
        (s for s in streams if s.get("codec_type") == "video"
         and not (s.get("disposition") or {}).get("attached_pic")),
        None,
    )
    if video is None:
        raise MediaError(f"no video stream in {path}")
    width, height = int(video.get("width") or 0), int(video.get("height") or 0)
    num, den = _pixel_shape(video)
    if _is_sideways(video):
        # ffmpeg's autorotate transposes the pixel shape along with the frame.
        width, height, num, den = height, width, den, num
    # Display size: the same arithmetic as trunc(iw*sar/2)*2 and trunc(ih/2)*2 in the render graph.
    width, height = int(width * (num / den) / 2) * 2, height // 2 * 2
    # A clip can only be as long as its picture, and audio can outlast it.
    container = _seconds((data.get("format") or {}).get("duration"))
    stream = _seconds(video.get("duration"))
    duration = min(container, stream) if container and stream else (container or stream)
    if duration <= 0:
        raise MediaError(f"could not read the duration of {path}")
    if duration < _MIN_VIDEO_SEC:
        raise MediaError(f"video is too short: {duration:.2f}s in {path}")
    return MediaInfo(
        duration=duration,
        width=width,
        height=height,
        fps=_frame_rate(video.get("avg_frame_rate") or video.get("r_frame_rate") or ""),
        has_audio=any(s.get("codec_type") == "audio" for s in streams),
        color_transfer=str(video.get("color_transfer") or ""),
        color_primaries=str(video.get("color_primaries") or ""),
        color_space=str(video.get("color_space") or ""),
    )


def run_ffmpeg(args: list[str], *, cwd: str | None = None, timeout: int = 3600) -> None:
    # ffmpeg treats stdin as keyboard commands: a stray "q" ends a render early
    # and still exits 0, and a background job stops on tty access.
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", *args],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
            cwd=cwd, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"ffmpeg timed out after {timeout}s") from exc
    if proc.returncode in _FFMPEG_INTERRUPTED:
        raise Interrupted("ffmpeg was stopped")
    if proc.returncode != 0:
        raise MediaError(f"ffmpeg failed with exit code {proc.returncode}: {proc.stderr[-800:]}")


def read_ffmpeg(args: list[str], *, timeout: int = 3600) -> bytes:
    """Run ffmpeg with ``-`` as its output and return the raw bytes."""
    try:
        proc = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", *args],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"ffmpeg timed out after {timeout}s") from exc
    if proc.returncode in _FFMPEG_INTERRUPTED:
        raise Interrupted("ffmpeg was stopped")
    if proc.returncode != 0:
        raise MediaError(f"ffmpeg failed: {proc.stderr.decode(errors='replace')[-800:]}")
    return proc.stdout
