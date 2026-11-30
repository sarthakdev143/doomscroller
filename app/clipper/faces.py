"""Finding the person talking in a shot, so a vertical crop lands on them.

Motion alone is not enough: in a wide two-person shot it averages out to the empty
space between them. This looks at pairs of frames a moment apart and scores each face
by how much it moves, because the person talking moves their mouth, head and hands
while the listener mostly holds still. It is a heuristic, so a nodding listener can win.

A frontal-face cascade also fires on things that are not faces, most of all when the real face turns away: in
release-acceptance run 46354031232 a NASA speaker turned to his whiteboard, the only "face" found was the striped
cuff of his sleeve at the bottom edge of the frame, its moving hand out-scored his real face when both were found,
and the crop centred on it showed his torso with the head cut off for 1.5s. So a detection must look like a head
where a head can be (``_plausible``), a jump away from the face being followed must be seen in more than one look
(``choose_speaker``), and the crop never slices through the top of a head it shows (``head_guard``).
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional, Sequence

import numpy as np

from .media import MediaError, MediaInfo, read_ffmpeg

log = logging.getLogger(__name__)

# 640px wide catches faces down to 16px in wide shots while cutting Haar scan work 4x vs 1280px.
_DETECT_WIDTH = 640
_SAMPLES_PER_SHOT = 3
_PAIR_FPS = 5
_MIN_FACE_SHARE = 0.025
_MIN_NEIGHBOURS = 5
# A head sits above the body it belongs to: a box centred in the frame's lowest quarter, or reaching its bottom edge,
# is a sleeve, a hand or a pattern (the NASA speaker's cuff sat at y 0.90-0.92, his face at 0.25-0.30).
_LOWEST_HEAD_CENTRE = 0.75
_BOTTOM_EDGE = 0.98
# The cascade's boxes are square; a box far from square is not a face from it.
_FACE_ASPECT = (0.6, 1.6)
# Beside a face this many times its size, a box is texture, not a second person.
_MIN_SIZE_SHARE = 0.4
# A face is the same one in another look when its centre is this close (a share of the frame, or of its own size).
_SAME_FACE = 0.06
_SAME_FACE_SIZE = 0.5
# Moving the crop to a face away from the one being followed takes this many of a stretch's looks: one look is a
# hand or a pattern as often as it is a new speaker.
_CONFIRM_LOOKS = 2
# The most the framed picture zooms (render: the 1.35x speaker focus plus its share of the edit's push-ins, at most
# 1.35 + 0.5 x 0.65), so a head the guard keeps in frame stays in at every zoom the clip reaches.
GUARD_ZOOM = 1.7
# How far inside the crop's top edge a head's top is kept, as a share of the frame.
_HEAD_ROOM = 0.02


@dataclass(frozen=True)
class Face:
    """One detection: its centre and height as shares of the frame, and how likely it is to be the one talking."""

    x: float
    y: float
    size: float
    score: float


@lru_cache(maxsize=1)
def _detector():
    try:
        import cv2
        from app.config import settings

        cv2.setNumThreads(max(1, settings.ffmpeg_threads or 2))
        classifier = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    except (ImportError, AttributeError) as exc:
        log.warning("face detection unavailable: %s", exc)
        return None
    return None if classifier.empty() else classifier


def speaker_in_pair(first: np.ndarray, second: np.ndarray) -> Optional[tuple[float, float]]:
    """(horizontal centre from 0 to 1, confidence) of the likeliest speaker, if any."""
    found = speaker_box_in_pair(first, second)
    return (found[0], found[2]) if found else None


def speaker_box_in_pair(first: np.ndarray, second: np.ndarray) -> Optional[tuple[float, float, float]]:
    """(horizontal centre, vertical centre, confidence) of the likeliest speaker, each centre from 0 to 1."""
    found = faces_in_pair(first, second)
    if not found:
        return None
    best = max(found, key=lambda face: face.score)
    return best.x, best.y, best.score


def _plausible(x: int, y: int, w: int, h: int, width: int, height: int) -> bool:
    """Whether a box can be a head: roughly square, not in the frame's lowest quarter, not cut by its bottom edge."""
    if not _FACE_ASPECT[0] <= w / h <= _FACE_ASPECT[1]:
        return False
    if (y + h / 2) / height > _LOWEST_HEAD_CENTRE:
        return False
    return (y + h) / height < _BOTTOM_EDGE


def faces_in_pair(first: np.ndarray, second: np.ndarray) -> list[Face]:
    """Every plausible face in the first frame, each scored by how much it moves by the second."""
    if (
        not isinstance(first, np.ndarray)
        or not isinstance(second, np.ndarray)
        or first.dtype != np.uint8
        or second.dtype != np.uint8
        or first.ndim not in (2, 3)
        or first.size == 0
        or first.shape != second.shape
    ):
        return []
    height, width = first.shape[:2]
    if height < 2 or width < 2:
        return []
    detector = _detector()
    if detector is None:
        return []
    smallest = max(1, int(width * _MIN_FACE_SHARE))
    found = detector.detectMultiScale(first, scaleFactor=1.1, minNeighbors=_MIN_NEIGHBOURS,
                                      minSize=(smallest, smallest))
    faces: list[Face] = []
    for box in found if found is not None else ():
        try:
            rx, ry, rw, rh = box
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(rx) and math.isfinite(ry) and math.isfinite(rw) and math.isfinite(rh)):
            continue
        x, y = int(round(float(rx))), int(round(float(ry)))
        w, h = int(round(float(rw))), int(round(float(rh)))
        if w <= 0 or h <= 0 or not _plausible(x, y, w, h, width, height):
            continue
        # Take in the jaw and chin as well, where talking shows.
        top, bottom = max(0, y), min(height, y + max(1, int(h * 1.3)))
        left, right = max(0, x), min(width, x + w)
        if bottom <= top or right <= left:
            continue
        motion = float(np.abs(first[top:bottom, left:right].astype(np.int16)
                              - second[top:bottom, left:right].astype(np.int16)).mean())
        if not math.isfinite(motion):
            continue
        # Bigger faces get some credit, so detector noise on a shelf cannot win.
        score = (motion + 0.5) * float(np.sqrt(w))
        if not math.isfinite(score):
            continue
        cx = min(1.0, max(0.0, (x + w / 2) / width))
        cy = min(1.0, max(0.0, (y + h / 2) / height))
        faces.append(Face(cx, cy, min(1.0, h / height), score))
    largest = max((face.size for face in faces), default=0.0)
    return [face for face in faces if face.size >= largest * _MIN_SIZE_SHARE]


def _same(face: Face, other: Face) -> bool:
    reach = max(_SAME_FACE, _SAME_FACE_SIZE * max(face.size, other.size))
    return abs(face.x - other.x) <= reach and abs(face.y - other.y) <= reach


def _near(face: Face, point: tuple[float, float]) -> bool:
    reach = max(_SAME_FACE, _SAME_FACE_SIZE * face.size)
    return abs(face.x - point[0]) <= reach and abs(face.y - point[1]) <= reach


def _looks_seen(face: Face, looks: Sequence[Sequence[Face]]) -> int:
    return sum(1 for look in looks if any(_same(face, other) for other in look))


def choose_speaker(looks: Sequence[Sequence[Face]], follow: Optional[tuple[float, float]] = None) -> Optional[Face]:
    """The face talking across a stretch's looks (one list of faces per look), or None.

    The face that moves most wins, as before. With ``follow`` (where the face being followed was), a face away from
    it must be seen in at least two looks to take over; otherwise the followed face holds if it is there, and nothing
    is chosen if it is not, so the crop stays where it was rather than jumping to a one-off detection."""
    picks = [face for look in looks for face in look]
    if not picks:
        return None
    best = max(picks, key=lambda face: face.score)
    if follow is None or _near(best, follow) or _looks_seen(best, looks) >= _CONFIRM_LOOKS:
        return best
    staying = [face for face in picks if _near(face, follow)]
    return max(staying, key=lambda face: face.score) if staying else None


def head_guard(chosen: Face, heads: Sequence[Face], zoom: float = GUARD_ZOOM) -> float:
    """The crop's vertical centre for ``chosen``: its own centre, raised just enough that no head inside the crop has
    its top cut off by the crop's top edge (a torso on screen, its head above the frame). The chosen face always
    stays whole, so with two heads too far apart to show both, the speaker's wins."""
    if not math.isfinite(zoom) or zoom <= 0:
        return chosen.y
    half = 0.5 / max(1.0, zoom)
    # Any higher than this and the chosen face's own chin leaves the crop.
    lowest = chosen.y + chosen.size / 2 - half + _HEAD_ROOM
    y = chosen.y
    for head in heads:
        top = head.y - head.size / 2
        # In the crop's column, a head above its top edge still has its body on screen: that is the headless shot.
        if abs(head.x - chosen.x) < half and top < y - half + _HEAD_ROOM:
            y = max(lowest, min(y, top + half - _HEAD_ROOM))
    return min(1.0, max(0.0, y))


def _detect_height(info: MediaInfo) -> int:
    return max(2, (int(_DETECT_WIDTH * info.height / info.width) // 2) * 2)


def _frames_at(source: str, when: float, height: int) -> tuple[np.ndarray, np.ndarray]:
    raw = read_ffmpeg(["-ss", f"{when:.3f}", "-i", source, "-map", "0:v:0", "-frames:v", "2", "-vf",
                       f"fps={_PAIR_FPS},scale={_DETECT_WIDTH}:{height}:flags=fast_bilinear,format=gray", "-f", "rawvideo", "-"])
    pixels = np.frombuffer(raw, dtype=np.uint8)
    size = _DETECT_WIDTH * height
    if pixels.size < size:
        raise MediaError("could not read a frame")
    first = pixels[:size].reshape(height, _DETECT_WIDTH)
    # At the very end of a file there may be no second frame to compare.
    second = pixels[size:size * 2].reshape(height, _DETECT_WIDTH) if pixels.size >= size * 2 else first
    return first, second


def face_centre(source: str, start: float, end: float, info: MediaInfo) -> Optional[float]:
    """Where the person talking is in the shot [start, end], or None if nobody was found."""
    if (
        _detector() is None
        or info.width <= 0
        or info.height <= 0
        or not math.isfinite(start)
        or not math.isfinite(end)
        or end <= start
    ):
        return None
    height = _detect_height(info)
    picks = []
    for step in range(1, _SAMPLES_PER_SHOT + 1):
        when = max(0.0, start + (end - start) * step / (_SAMPLES_PER_SHOT + 1))
        try:
            pick = speaker_in_pair(*_frames_at(source, when, height))
        except MediaError as exc:
            log.debug("faces: no frame at %.2f: %s", when, exc)
            continue
        if pick is not None:
            picks.append(pick)
    # Never average: two people's positions average out to the empty space between them.
    return max(picks, key=lambda pick: pick[1])[0] if picks else None


def speaker_position(source: str, start: float, end: float, info: MediaInfo,
                     follow: Optional[tuple[float, float]] = None) -> Optional[tuple[float, float]]:
    """(x, y) to centre the crop on for the person talking in [start, end], each from 0 to 1, or None.

    ``follow`` is where the speaker was in the stretch before, in the same shot: a face away from it must be seen in
    two of the looks to move the crop there (``choose_speaker``). The y is raised when that keeps a head in the crop
    from losing its top (``head_guard``)."""
    if (
        _detector() is None
        or info.width <= 0
        or info.height <= 0
        or not math.isfinite(start)
        or not math.isfinite(end)
        or end <= start
    ):
        return None
    height = _detect_height(info)
    looks: list[list[Face]] = []
    for step in range(1, _SAMPLES_PER_SHOT + 1):
        when = max(0.0, start + (end - start) * step / (_SAMPLES_PER_SHOT + 1))
        try:
            looks.append(faces_in_pair(*_frames_at(source, when, height)))
        except MediaError as exc:
            log.debug("faces: no frame at %.2f: %s", when, exc)
    chosen = choose_speaker(looks, follow)
    if chosen is None:
        return None
    # Heads kept whole: every face seen in two looks (someone really there), and the chosen one.
    heads = [face for look in looks for face in look if _looks_seen(face, looks) >= _CONFIRM_LOOKS]
    return chosen.x, head_guard(chosen, heads)
