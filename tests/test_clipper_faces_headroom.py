"""The crop never cuts off a visible head (release-acceptance run 46354031232, main clip 2, 8.4-9.6s).

The fixtures are real frame pairs from the public-domain NASA Ames talk the acceptance harness renders ("NASA Explains
the Cold Zone High Above the Tropics", Paul Newman, 2014), at source seconds 226.8 to 230.0, exactly as
``faces._frames_at`` reads them (640x360 grey, the pair stacked top and bottom). He turns to the whiteboard there:
the frontal-face cascade loses his face, and its only hit is the striped cuff of his sleeve at the frame's bottom
edge, which also out-moves his real face when both are found. Centred on it, the 1.35x framed crop showed his torso
with the head cut off, in 9:16 and 1:1.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from app.clipper import faces, render
from app.clipper.faces import Face, choose_speaker, head_guard
from app.clipper.media import MediaInfo
from app.clipper.moments import Moment

cv2 = pytest.importorskip("cv2")

_FIXTURES = Path(__file__).parent / "fixtures" / "clipper" / "faces_nasa_whiteboard"
_TIMES = (226.8, 228.4, 228.8, 228.9, 230.0)
_INFO = MediaInfo(duration=312.0, width=1920, height=1080, fps=25.0, has_audio=True)
# Where his face is while he faces the camera (226.8s): the track the crop follows.
_HEAD = (0.608, 0.253)


def _pair(when: float) -> tuple[np.ndarray, np.ndarray]:
    stacked = np.asarray(Image.open(_FIXTURES / f"pair_{when:.1f}.png"))
    half = stacked.shape[0] // 2
    return np.ascontiguousarray(stacked[:half]), np.ascontiguousarray(stacked[half:])


def _nearest_pair(source: str, when: float, height: int) -> tuple[np.ndarray, np.ndarray]:
    return _pair(min(_TIMES, key=lambda t: abs(t - when)))


def test_the_detector_really_fires_on_the_sleeve():
    """The root cause, pinned: the raw cascade's only box at 228.9s sits on the cuff at the bottom edge."""
    first, _second = _pair(228.9)
    height = first.shape[0]
    boxes = faces._detector().detectMultiScale(first, scaleFactor=1.1, minNeighbors=faces._MIN_NEIGHBOURS,
                                               minSize=(16, 16))
    centres = [(y + h / 2) / height for _x, y, _w, h in boxes]
    assert centres and min(centres) > 0.85


@pytest.mark.parametrize("when", [228.8, 228.9, 230.0])
def test_no_face_is_accepted_below_the_head(when):
    found = faces.faces_in_pair(*_pair(when))
    assert all(face.y < faces._LOWEST_HEAD_CENTRE for face in found)


def test_the_real_face_wins_once_the_sleeve_is_gone():
    # At 230.0s both are found; the moving hand under the cuff used to out-score his face.
    x, y, _score = faces.speaker_box_in_pair(*_pair(230.0))
    assert abs(x - 0.56) < 0.05 and y < 0.35


def test_a_profile_stretch_keeps_the_head_it_was_following():
    looks = [faces.faces_in_pair(*_pair(t)) for t in (228.4, 228.8, 228.9)]
    chosen = choose_speaker(looks, follow=_HEAD)
    # Nothing there is his face: hold (None), never move to the hand or the cuff.
    assert chosen is None or (abs(chosen.x - _HEAD[0]) < 0.1 and abs(chosen.y - _HEAD[1]) < 0.1)


def test_speaker_pieces_never_frame_the_torso_over_the_headless_stretch(monkeypatch):
    """The piece boundaries put one stretch's looks on the profile frames (228.4, 228.8, 228.9) and the next on the
    frame where the cuff out-moved his face (230.0): the framing must stay on his head throughout."""
    monkeypatch.setattr(faces, "_frames_at", _nearest_pair)
    monkeypatch.setattr(render, "rhythm_points", lambda edit: [0.0, 2.1, 3.3])
    pieces = render.speaker_pieces("talk.mp4", _INFO, SimpleNamespace(cuts=[]), Moment(226.0, 230.9),
                                   [(226.0, 230.9)], SimpleNamespace(), 1.0)
    assert pieces, "his face is found at the start"
    half = 0.5 / faces.GUARD_ZOOM
    for _when, x, y in pieces:
        assert y < 0.5, f"the crop moved down onto his torso: {pieces}"
        # The head (top at about 0.13 of the frame) stays inside the crop at every zoom the clip reaches.
        assert y - half <= _HEAD[1] - 0.12 and abs(x - _HEAD[0]) < half


def test_a_one_off_face_away_from_the_speaker_does_not_move_the_crop():
    speaker = Face(0.6, 0.25, 0.24, 50.0)
    stray = Face(0.4, 0.35, 0.15, 90.0)
    assert choose_speaker([[speaker], [speaker, stray], [speaker]], follow=(0.6, 0.25)) == speaker
    assert choose_speaker([[], [stray], []], follow=(0.6, 0.25)) is None
    # With nothing followed yet (a new shot) the face that moves most still wins, as before.
    assert choose_speaker([[speaker], [speaker, stray], [speaker]]) == stray


def test_a_face_seen_twice_takes_over():
    speaker = Face(0.3, 0.3, 0.2, 40.0)
    other = Face(0.7, 0.3, 0.2, 90.0)
    assert choose_speaker([[speaker, other], [speaker, other], [speaker]], follow=(0.3, 0.3)) == other


def test_head_guard_keeps_a_head_above_the_speaker_whole():
    # Someone standing behind a seated speaker: centring on the speaker would cut the standing head's top.
    standing = Face(0.5, 0.2, 0.2, 10.0)
    seated = Face(0.55, 0.5, 0.12, 80.0)
    y = head_guard(seated, [standing, seated], zoom=1.7)
    half = 0.5 / 1.7
    assert y - half <= standing.y - standing.size / 2
    assert y + half >= seated.y + seated.size / 2


def test_head_guard_leaves_a_lone_speaker_centred_and_ignores_heads_outside_the_crop():
    speaker = Face(0.6, 0.25, 0.24, 80.0)
    assert head_guard(speaker, [speaker]) == pytest.approx(0.25)
    beside = Face(0.05, 0.1, 0.2, 5.0)
    assert head_guard(speaker, [speaker, beside]) == pytest.approx(0.25)


def test_guard_zoom_covers_the_framed_picture_at_its_tightest():
    # render's framed zoom: the 1.35x focus plus its share of the edit's push-ins, which _edit_zoom_expression caps at 1.5.
    assert faces.GUARD_ZOOM >= render._FOCUS_ZOOM + (1.5 - 1) * render._FRAMED_ZOOM_SHARE


@pytest.mark.parametrize("box", [(10, 300, 50, 50), (10, 330, 28, 28), (10, 10, 50, 120)])
def test_implausible_boxes(box):
    # Centred in the lowest quarter, reaching the bottom edge, or far from square.
    assert not faces._plausible(*box, 640, 360)


def test_a_face_high_in_the_frame_is_plausible():
    assert faces._plausible(360, 40, 85, 85, 640, 360)
