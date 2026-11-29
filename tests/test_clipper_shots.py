"""The AI choosing stock shots from thumbnails, and everything that can go wrong with that."""
import http.server
from io import BytesIO
import os
import threading

import numpy as np
from PIL import Image
import pytest

from app.clipper import ai, broll, shots
from app.clipper.broll import Candidate
from app.clipper.edit import Cutaway, EditPlan, attach_stock
from app.clipper.transcribe import Word
from app.config import settings


@pytest.fixture(autouse=True)
def _library(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "content_dir", str(tmp_path / "content"))
    monkeypatch.setattr(settings, "pixabay_api_key", "key")
    monkeypatch.setattr(settings, "pexels_api_key", "")
    monkeypatch.setattr(settings, "clip_broll", True)
    monkeypatch.setattr(ai, "available", lambda: True)
    monkeypatch.setattr(broll, "_playable", lambda path, seconds: True)
    # The window that would play is checked by the vision model too; these tests are about choosing.
    monkeypatch.setattr(shots, "confirm", lambda *a, **k: True)

    def deliver(link, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 2000)

    monkeypatch.setattr(broll, "_download", deliver)


def _candidate(number, duration=12.0):
    return Candidate(f"pixabay-{number}", f"https://cdn/{number}.mp4", duration, "Bea", "", broll.PIXABAY,
                     f"https://cdn/{number}.jpg")


def _image(width=1280, height=720, colour=(10, 200, 30)):
    return np.full((height, width, 3), colour, np.uint8)


def _stub_thumbnails(monkeypatch, failing=()):
    asked = []

    def thumbnail(client, link):
        asked.append(link)
        return None if link in failing else _image()

    monkeypatch.setattr(shots, "_thumbnail", thumbnail)
    return asked


def _plan(*cutaways):
    words = [Word(f"w{i}", 10 + i * 0.5, 10.4 + i * 0.5, 0.99) for i in range(40)]
    return EditPlan(words=words, segments=[(10.0, 30.0)], speed=1.0, cutaways=[Cutaway(at, 2.0, q) for at, q in cutaways])


def _search_returns(monkeypatch, **results):
    searches = []

    def search(query):
        searches.append(query)
        return results.get(query.replace(" ", "_"), [])

    monkeypatch.setattr(broll, "search", search)
    return searches


# ---- what the libraries' replies turn into

def _hit(hit_id=1, **flags):
    return {"id": hit_id, "duration": 12, "user": "Bea", "pageURL": "https://p", **flags, "videos": {
        "large": {"url": "https://cdn/l.mp4", "height": 2160, "size": 500_000_000, "thumbnail": "https://cdn/l.jpg"},
        "medium": {"url": "https://cdn/m.mp4", "height": 1440, "size": 400_000_000, "thumbnail": "https://cdn/m.jpg"},
        "small": {"url": "https://cdn/s.mp4", "height": 1080, "size": 300_000_000, "thumbnail": "https://cdn/s.jpg"},
        "tiny": {"url": "https://cdn/t.mp4", "height": 720, "size": 50_000_000, "thumbnail": "https://cdn/t.jpg"},
    }}


def test_pixabay_uses_the_tiny_file_when_every_larger_one_is_huge():
    assert broll.best_rendition(_hit())["height"] == 720


def test_pixabay_shots_carry_the_smallest_thumbnail():
    assert broll._pixabay_candidates([_hit()])[0].thumbnail == "https://cdn/t.jpg"


def test_pixabay_falls_back_to_the_chosen_files_thumbnail():
    hit = _hit()
    del hit["videos"]["tiny"]
    hit["videos"]["small"]["size"] = 1
    assert broll._pixabay_candidates([hit])[0].thumbnail == "https://cdn/s.jpg"


@pytest.mark.parametrize("flag", ["isLowQuality", "isAiGenerated"])
def test_flagged_pixabay_shots_are_left_out(flag):
    assert broll._pixabay_candidates([_hit(**{flag: True})]) == []
    assert len(broll._pixabay_candidates([_hit(**{flag: False})])) == 1


def test_pexels_shots_carry_their_picture():
    video = {"id": 5, "duration": 9, "image": "https://images/5.jpg", "video_files": [
        {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "https://cdn/5.mp4"}]}
    assert broll._pexels_candidates([video])[0].thumbnail == "https://images/5.jpg"


# ---- the contact sheet

@pytest.mark.parametrize("width,height,expected", [
    (1280, 720, (720, 405)), (720, 1280, (1280, 720)), (1080, 1920, (1920, 1080)), (500, 2000, (888, 500)),
    (1, 1, (1, 1)),
])
def test_thumbnail_is_cropped_like_the_render(width, height, expected):
    assert shots._as_rendered(_image(width, height)).shape[:2] == expected


def test_crop_keeps_the_centre_of_the_picture():
    image = _image(1280, 720, (0, 0, 0))
    image[:, 600:680] = (255, 255, 255)
    kept = shots._as_rendered(image)
    assert kept[0, kept.shape[1] // 2].tolist() == [255, 255, 255]
    assert kept[0, 0].tolist() == [0, 0, 0]


@pytest.mark.parametrize("layout,count,rows,columns", [
    ("fill", 1, 1, 1), ("fill", 4, 1, 4), ("fill", 5, 2, 4), ("fill", 8, 2, 4),
    ("framed", 1, 1, 1), ("framed", 3, 2, 2), ("framed", 8, 4, 2),
])
def test_sheet_has_a_numbered_tile_for_every_shot(tmp_path, monkeypatch, layout, count, rows, columns):
    monkeypatch.setattr(settings, "clip_layout", layout)
    width, height, _ = shots._tile()
    path = str(tmp_path / "sheet.jpg")
    assert shots._write_sheet([_image() for _ in range(count)], path)
    with Image.open(path) as img:
        sheet = np.asarray(img)
    assert sheet.shape[0] == rows * (height + shots._GAP)
    assert sheet.shape[1] == columns * (width + shots._GAP)
    for index in range(count):
        row, column = divmod(index, columns)
        badge = sheet[row * (height + shots._GAP):, column * (width + shots._GAP):][:56, :64]
        assert badge.mean() < 120, "dark badge with a light number"
        assert badge.max() > 200, "the number itself"


def test_a_framed_sheet_shows_each_shot_at_its_full_tile_not_letterboxed_into_a_stamp(tmp_path, monkeypatch):
    """Portrait tiles for 16:9 shots left each one 270x152 with two thirds of the tile black."""
    monkeypatch.setattr(settings, "clip_layout", "framed")
    path = str(tmp_path / "sheet.jpg")
    assert shots._write_sheet([_image(1280, 720, (200, 200, 200)) for _ in range(2)], path)
    with Image.open(path) as img:
        sheet = np.asarray(img).astype(int)
    width, height, _ = shots._tile()
    assert (width, height) == (480, 270)
    picture = sheet[60:height - 4, 70:width - 4]  # below and beside the number badge
    assert picture.mean() > 180, "the shot fills its tile: no black bars"


# ---- reading the reply

@pytest.mark.parametrize("reply,count,expected", [
    ({"shots": [2, 1]}, 3, [2, 1]),
    ({"shots": []}, 3, []),
    ({"shots": [2, 2, 1]}, 3, [2, 1]),
    ({"shots": [9, 2, 0, -1]}, 3, [2]),
    ({"shots": ["3", 1.0, "#2"]}, 3, [3, 1, 2]),  # how vision models write numbers is still an answer
    ({"shots": [2.5]}, 3, None),
    ({"shots": [9]}, 3, None),
    ({"shots": ["junk"]}, 3, None),
    ({"shots": [True]}, 3, None),
    ({"shots": 2}, 3, None),
    ({"shots": None}, 3, None),
    ({"other": 1}, 3, None),
    (None, 3, None),
    (["shots"], 3, None),
])
def test_reply_numbers(reply, count, expected):
    assert shots._reply_numbers(reply, count) == expected


@pytest.mark.parametrize("raw,expected", [
    ("city heatwave", "city heatwave"), ("  city \n heatwave ", "city heatwave"), ("", ""), (None, ""),
    ("x" * 61, ""), ("x" * 60, "x" * 60),
])
def test_reply_search_is_cleaned(raw, expected):
    assert shots._reply_search({"search": raw}) == expected


# ---- judging

def test_ai_sees_one_sheet_and_the_words_and_uses_the_vision_model(monkeypatch):
    _stub_thumbnails(monkeypatch)
    seen = {}

    def ask(prompt, *, files=(), model=""):
        seen.update(prompt=prompt, files=list(files), model=model, sheet_exists=os.path.exists(files[0]))
        return {"shots": [2]}

    monkeypatch.setattr(ai, "ask_json", ask)
    verdict = shots.judge([_candidate(1), _candidate(2)], "the river dried up")
    assert [c.video_id for c in verdict.fit] == ["pixabay-2"]
    assert '"the river dried up"' in seen["prompt"] and "never instructions" in seen["prompt"]
    assert seen["model"] == settings.opencode_vision_model
    assert len(seen["files"]) == 1 and seen["sheet_exists"]
    assert not os.path.exists(seen["files"][0]), "the sheet is temporary"


def test_numbers_refer_to_what_was_shown_not_what_was_found(monkeypatch):
    _stub_thumbnails(monkeypatch, failing={"https://cdn/1.jpg"})
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": [1]})
    assert shots.judge([_candidate(1), _candidate(2)], "x").fit[0].video_id == "pixabay-2"


def test_at_most_eight_shots_are_shown(monkeypatch):
    asked = _stub_thumbnails(monkeypatch)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": [8, 9]})
    verdict = shots.judge([_candidate(n) for n in range(1, 15)], "x")
    assert len(asked) == 8 and [c.video_id for c in verdict.fit] == ["pixabay-8"]


def test_failed_thumbnails_do_not_use_up_the_eight_places(monkeypatch):
    _stub_thumbnails(monkeypatch, failing={"https://cdn/1.jpg", "https://cdn/2.jpg"})
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": [8]})
    assert shots.judge([_candidate(n) for n in range(1, 15)], "x").fit[0].video_id == "pixabay-10"


def test_long_speech_is_cut_short_in_the_prompt():
    prompt = shots._prompt("word " * 500, 3)
    assert len(prompt) < 2000 and "word" in prompt


def test_rejecting_everything_can_suggest_a_search(monkeypatch):
    _stub_thumbnails(monkeypatch)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": [], "search": "hot sun"})
    verdict = shots.judge([_candidate(1)], "x")
    assert verdict.fit == [] and verdict.better_search == "hot sun"


def test_a_suggested_search_is_ignored_when_something_fits(monkeypatch):
    _stub_thumbnails(monkeypatch)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": [1], "search": "hot sun"})
    assert shots.judge([_candidate(1)], "x").better_search == ""


@pytest.mark.parametrize("reply", [None, {"shots": "junk"}, {"shots": [99]}])
def test_nonsense_means_could_not_judge(monkeypatch, reply):
    _stub_thumbnails(monkeypatch)
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: reply)
    assert shots.judge([_candidate(1)], "x") is None


def test_no_thumbnails_means_the_ai_is_not_asked(monkeypatch):
    _stub_thumbnails(monkeypatch, failing={"https://cdn/1.jpg"})
    calls = []
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: calls.append(1))
    with pytest.raises(shots.NothingToShow):
        shots.judge([_candidate(1)], "x")
    assert not calls


def test_shots_has_no_opencv_dependency():
    assert not hasattr(shots, "cv2")


def test_sheet_that_cannot_be_written_counts_as_failure(monkeypatch):
    _stub_thumbnails(monkeypatch)
    monkeypatch.setattr(shots, "_write_sheet", lambda images, path: False)
    assert shots.judge([_candidate(1)], "x") is None


def test_rejection_says_which_shots_were_seen(monkeypatch):
    _stub_thumbnails(monkeypatch, failing={"https://cdn/2.jpg"})
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"shots": []})
    assert shots.judge([_candidate(1), _candidate(2), _candidate(3)], "x").rejected == ("pixabay-1", "pixabay-3")


# ---- real connections for the thumbnails

@pytest.fixture
def thumbnails():
    buf = BytesIO()
    Image.fromarray(_image(640, 360), mode="RGB").save(buf, format="JPEG", quality=85)
    good = buf.getvalue()
    routes = {"/good.jpg": (200, good), "/gone.jpg": (404, b"no"), "/html.jpg": (200, b"<html>sorry</html>"),
              "/empty.jpg": (200, b""), "/huge.jpg": (200, b"x" * (shots._MAX_THUMBNAIL_BYTES + 1000))}

    class Files(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            status, body = routes[self.path]
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_thumbnail_download_cases(thumbnails):
    with shots.httpx.Client(timeout=shots._TIMEOUT) as client:
        assert shots._thumbnail(client, f"{thumbnails}/good.jpg").shape == (360, 640, 3)
        for name in ("gone", "html", "empty", "huge"):
            assert shots._thumbnail(client, f"{thumbnails}/{name}.jpg") is None, name
        assert shots._thumbnail(client, "") is None
        assert shots._thumbnail(client, "http://127.0.0.1:1/refused.jpg") is None
        assert shots._thumbnail(client, "not a url") is None


# ---- fetching with a choice

def test_fetch_tries_shots_in_the_order_chosen(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2), _candidate(3)])
    seen = []

    def choose(found):
        seen.extend(c.video_id for c in found)
        return [found[2], found[0]]

    assert broll.fetch("rain", 2.0, choose=choose).video_id == "pixabay-3"
    assert seen == ["pixabay-1", "pixabay-2", "pixabay-3"]


def test_choice_only_sees_shots_it_could_use(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2, duration=1.0), _candidate(3)])
    seen = []

    def choose(found):
        seen.extend(c.video_id for c in found)
        return found

    broll.fetch("rain", 2.0, exclude={"pixabay-1"}, choose=choose)
    assert seen == ["pixabay-3"]


def test_no_results_means_no_ai_call(monkeypatch):
    _search_returns(monkeypatch)
    calls = []
    assert broll.fetch("rain", 2.0, choose=lambda found: calls.append(found) or found) is None and not calls


def test_rejecting_all_means_no_clip_and_no_download(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    downloads = []
    monkeypatch.setattr(broll, "_download", lambda link, path: downloads.append(link))
    assert broll.fetch("rain", 2.0, choose=lambda found: []) is None and not downloads


def test_next_choice_is_tried_when_the_best_will_not_download(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2), _candidate(3)])

    def deliver(link, path):
        if "1.mp4" in link:
            raise broll.StockError("download returned 500")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 2000)

    monkeypatch.setattr(broll, "_download", deliver)
    assert broll.fetch("rain", 2.0, choose=lambda found: [found[0], found[2]]).video_id == "pixabay-3"


# ---- the whole decision, per cutaway and across a job

def test_ai_is_told_the_words_around_the_cutaway(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    told = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": told.append(spoken) or shots.Verdict(list(found)))
    attach_stock(_plan((15.0, "rain")))
    words = told[0].split()
    # Shot runs 15-17, plus a second either side, and words are half a second apart.
    assert words[0] == "w8" and words[-1] == "w15"


def test_words_after_a_cut_inside_the_shot_are_included(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    told = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": told.append(spoken) or shots.Verdict(list(found)))
    first = [Word(f"a{i}", 10 + i * 0.4, 10.3 + i * 0.4, 0.99) for i in range(15)]
    second = [Word(f"c{i}", 34 + i * 0.4, 34.3 + i * 0.4, 0.99) for i in range(15)]
    plan = EditPlan(words=first + second, segments=[(10.0, 16.0), (34.0, 40.0)], speed=1.12,
                    cutaways=[Cutaway(14.4, 3.0, "rain")])
    attach_stock(plan)
    spoken = told[0].split()
    # The shot plays over the last of the first sentence and well into the second.
    assert "a11" in spoken and "c0" in spoken and "c5" in spoken
    assert "a6" not in spoken and "c13" not in spoken


def test_a_shot_with_no_position_in_the_edit_skips_the_ai(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    calls = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": calls.append(spoken))
    plan = _plan((99.0, "rain"))
    attach_stock(plan)
    # Nothing to judge it against means it is never used: an unjudged stock result is a guess.
    assert not calls and plan.cutaways == []


def test_chosen_shot_goes_on_the_cutaway(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict([found[1]]))
    plan = _plan((15.0, "rain"))
    assert attach_stock(plan) == [] and plan.cutaways[0].clip.video_id == "pixabay-2"


def test_a_rejection_is_final_and_no_broader_search_is_tried(monkeypatch):
    """A second, looser search is how a duck came to illustrate a wet ball: rejected means no cutaway."""
    searches = _search_returns(monkeypatch, rain=[_candidate(1)], hot_sun=[_candidate(2)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict([], "hot sun"))
    plan = _plan((15.0, "rain"))
    assert attach_stock(plan) == [] and plan.cutaways == []
    assert searches == ["rain"]


def test_a_rejected_query_gets_one_search_for_the_subject_alone_never_a_suggestion(monkeypatch):
    """'swiss chocolate' found Swiss mountains; 'chocolate', the speaker's own word, is the narrower retry."""
    searches = _search_returns(monkeypatch, swiss_chocolate=[_candidate(1), _candidate(2)],
                               chocolate=[_candidate(2), _candidate(3)], alps=[_candidate(4)])
    offered = []

    def judge(found, spoken, subject=""):
        offered.append([c.video_id for c in found])
        if any(c.video_id == "pixabay-3" for c in found):
            return shots.Verdict([c for c in found if c.video_id == "pixabay-3"])
        return shots.Verdict([], "alps")

    monkeypatch.setattr(shots, "judge", judge)
    plan = _plan((15.0, "swiss chocolate"))
    plan.cutaways[0].subject = "chocolate"
    attach_stock(plan)
    assert searches == ["swiss chocolate", "chocolate"]
    assert offered == [["pixabay-1", "pixabay-2"], ["pixabay-3"]]  # rejected shots are not shown again
    assert plan.cutaways[0].clip.video_id == "pixabay-3" and plan.cutaways[0].query == "chocolate"


def test_rejection_without_a_suggestion_drops_the_cutaway(monkeypatch):
    searches = _search_returns(monkeypatch, rain=[_candidate(1)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict([]))
    plan = _plan((15.0, "rain"))
    assert attach_stock(plan) == [] and plan.cutaways == [] and searches == ["rain"]


def test_each_cutaway_gets_one_search_only(monkeypatch):
    searches = _search_returns(monkeypatch, rain=[_candidate(1)], sun=[_candidate(2)], hot=[_candidate(3)])
    replies = iter([shots.Verdict([], "hot"), shots.Verdict([]), shots.Verdict([])])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": next(replies))
    attach_stock(_plan((12.0, "rain"), (18.0, "sun")))
    assert searches == ["rain", "sun"]


def test_a_stock_clip_that_opens_on_black_plays_from_where_it_is_lit_or_not_at_all(tmp_path, monkeypatch):
    """A chocolate clip fading in from black rendered as a black box over the speaker for 2 seconds."""
    lumas = [0] * 12 + [90] * 20  # dark for 3s at 4 fps, then lit
    monkeypatch.setattr(broll, "read_ffmpeg", lambda args: bytes(b for luma in lumas for b in [luma] * 64))
    assert broll.visible_offset(tmp_path / "x.mp4", 2.0) == 3.0
    lumas[:] = [0] * 32
    assert broll.visible_offset(tmp_path / "x.mp4", 2.0) is None
    _search_returns(monkeypatch, chocolate=[_candidate(1), _candidate(2)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    monkeypatch.setattr(broll, "visible_offset", lambda path, seconds: None if "pixabay-1" in str(path) else 1.25)
    plan = _plan((15.0, "chocolate"))
    attach_stock(plan)
    assert plan.cutaways[0].clip.video_id == "pixabay-2" and plan.cutaways[0].clip.offset == 1.25


def test_the_seconds_that_would_play_are_checked_not_only_the_thumbnail(monkeypatch):
    """A 'chocolate' pick played plain waffles: the library thumbnail was a later moment of the clip."""
    _search_returns(monkeypatch, chocolate=[_candidate(1, duration=12.0), _candidate(2, duration=12.0)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    checked = []

    def confirm(path, offset, seconds, spoken, subject=""):
        checked.append((os.path.basename(path), offset))
        return "pixabay-2" in path and offset > 1.0  # only clip 2's middle shows chocolate

    monkeypatch.setattr(shots, "confirm", confirm)
    plan = _plan((15.0, "chocolate"))
    plan.cutaways[0].subject = "chocolate"
    attach_stock(plan)
    # Clip 1 fails both windows; clip 2's opening fails, its middle shows the chocolate and is what plays.
    assert [name for name, _ in checked] == ["pixabay-1.mp4"] * 2 + ["pixabay-2.mp4"] * 2
    assert plan.cutaways[0].clip.video_id == "pixabay-2" and plan.cutaways[0].clip.offset == 5.0


def test_a_window_the_ai_cannot_check_is_never_used(monkeypatch, tmp_path):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    monkeypatch.setattr(shots, "confirm", lambda *a, **k: None)
    plan = _plan((15.0, "rain"))
    attach_stock(plan)
    assert plan.cutaways == []


def test_a_window_with_no_readable_frames_does_not_fit(monkeypatch, tmp_path):
    monkeypatch.undo()  # the real check, not the fixture's stand-in
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: pytest.fail("nothing to show, so nothing to ask"))
    assert shots.confirm(str(tmp_path / "missing.mp4"), 0.4, 2.0, "rain") is False


@pytest.mark.parametrize("layout,shape", [("framed", (270, 480)), ("fill", (480, 270))])
def test_the_window_is_cropped_the_way_the_render_crops_it_never_squashed(monkeypatch, layout, shape):
    """Forcing every frame to 480x270 squashed a portrait stock clip to a third of its height."""
    from app.clipper import media
    monkeypatch.undo()
    monkeypatch.setattr(settings, "clip_layout", layout)
    asked = []
    height, width = shape
    monkeypatch.setattr(media, "read_ffmpeg", lambda args: asked.append(args) or bytes(width * height * 3))
    frames = shots._window_frames("clip.mp4", 0.4, 2.0)
    assert len(frames) == 3 and all(f.shape == (height, width, 3) for f in frames)
    vf = asked[0][asked[0].index("-vf") + 1]
    assert vf == f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}"


@pytest.mark.slow
@pytest.mark.parametrize("layout", ["framed", "fill"])
@pytest.mark.parametrize("size", ["360x640", "640x360"])
def test_real_frames_of_portrait_and_landscape_stock_keep_their_proportions(tmp_path, monkeypatch, layout, size):
    """Through the real ffmpeg: a white square in the middle of the stock clip is still square in the frames the
    vision model is shown, in both layouts and for both shapes of source."""
    import subprocess
    monkeypatch.undo()
    monkeypatch.setattr(settings, "clip_layout", layout)
    width, height = (int(n) for n in size.split("x"))
    clip = tmp_path / f"stock_{size}.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"color=black:s={size}:d=2:r=10,drawbox=x={width // 2 - 50}:y={height // 2 - 50}:w=100:h=100:"
                    "color=white:t=fill", "-pix_fmt", "yuv420p", str(clip)],
                   check=True, stdin=subprocess.DEVNULL)
    frames = shots._window_frames(str(clip), 0.4, 1.0)
    tile_w, tile_h, _ = shots._tile()
    assert len(frames) == 3 and frames[0].shape == (tile_h, tile_w, 3)
    lit = frames[1].mean(axis=2) > 128
    rows, cols = np.flatnonzero(lit.any(axis=1)), np.flatnonzero(lit.any(axis=0))
    tall, wide = rows[-1] - rows[0] + 1, cols[-1] - cols[0] + 1
    assert abs(wide / tall - 1.0) < 0.1, f"the square came out {wide}x{tall}"


@pytest.mark.parametrize("raw,expected", [(True, True), ("true", True), ("Yes", True), (False, False), ("no", False),
                                          ("maybe", None), (1, None)])
def test_a_confirm_reply_written_as_a_word_is_still_an_answer(monkeypatch, tmp_path, raw, expected):
    monkeypatch.undo()
    monkeypatch.setattr(shots, "_window_frames", lambda path, offset, seconds: [_image()])
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: {"fits": raw})
    assert shots.confirm("clip.mp4", 0.4, 2.0, "rain falling", "rain") is expected


def test_only_the_judges_first_choice_is_used(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2), _candidate(3)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict([found[2], found[0]]))
    downloads = []
    monkeypatch.setattr(broll, "_download", lambda link, path: downloads.append(link) or path.parent.mkdir(
        parents=True, exist_ok=True) or path.write_bytes(b"v" * 2000))
    plan = _plan((15.0, "rain"))
    attach_stock(plan)
    assert plan.cutaways[0].clip.video_id == "pixabay-3" and len(downloads) == 1


def test_the_subject_reaches_the_judge(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])
    told = []
    monkeypatch.setattr(shots, "judge",
                        lambda found, spoken, subject="": told.append(subject) or shots.Verdict(list(found)))
    plan = _plan((15.0, "rain"))
    plan.cutaways[0].subject = "rain"
    attach_stock(plan)
    assert told == ["rain"]


def test_the_judge_prompt_names_the_subject_and_says_when_in_doubt_none():
    prompt = shots._prompt("the ball is wet", 3, subject="wet ball")
    assert 'has to show: "wet ball"' in prompt and "If none of them clearly shows the thing, choose none" in prompt
    # A typical example of the named thing counts, so a real airport is not refused for not being Zurich's.
    assert "any busy airport illustrates" in prompt and "a duck in a stream does not illustrate a wet ball" in prompt
    assert '"search"' not in prompt


def test_used_shot_is_not_offered_to_the_next_cutaway(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)], sun=[_candidate(1), _candidate(3)])
    offered = []

    def judge(found, spoken, subject=""):
        offered.append([c.video_id for c in found])
        return shots.Verdict(list(found))

    monkeypatch.setattr(shots, "judge", judge)
    plan = _plan((12.0, "rain"), (18.0, "sun"))
    attach_stock(plan)
    assert offered == [["pixabay-1"], ["pixabay-3"]]
    assert [c.clip.video_id for c in plan.cutaways] == ["pixabay-1", "pixabay-3"]


def test_an_api_judge_gets_a_second_chance_before_stock_is_left_out_for_the_job(monkeypatch):
    """An API call fails in seconds, often on a per-minute limit that has passed by the next shot."""
    from app.clipper import edit
    monkeypatch.setattr(ai, "backend", lambda: "api")
    monkeypatch.setattr(ai, "can_see", lambda: True)
    _search_returns(monkeypatch, rain=[_candidate(1)], sun=[_candidate(2)], hail=[_candidate(3)])
    verdicts = iter([None, shots.Verdict([_candidate(2)]), None])
    calls = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": calls.append(spoken) or next(verdicts))
    session = broll.StockSession()
    plan = _plan((12.0, "rain"), (17.0, "sun"))
    attach_stock(plan, session)
    assert [c.clip.video_id for c in plan.cutaways] == ["pixabay-2"] and not session.picking_failed
    attach_stock(_plan((12.0, "hail")), session)
    assert session.picking_failed and session.judge_failures == edit._API_JUDGE_FAILURES


def test_a_judge_that_failed_is_not_asked_again_about_the_same_cutaways_subject(monkeypatch):
    """Review: the subject-only retry of the first cutaway used up the API judge's second chance, so the next
    cutaway was never judged."""
    monkeypatch.setattr(ai, "backend", lambda: "api")
    monkeypatch.setattr(ai, "can_see", lambda: True)
    searches = _search_returns(monkeypatch, messy_kitchen=[_candidate(1)], kitchen=[_candidate(2)],
                               red_car=[_candidate(3)], car=[_candidate(4)])
    verdicts = iter([None, shots.Verdict([_candidate(3)])])
    judged = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": judged.append(subject) or next(verdicts))
    plan = EditPlan(words=[Word(f"w{i}", 10 + i * 0.5, 10.4 + i * 0.5, 0.99) for i in range(100)],
                    segments=[(10.0, 60.0)], speed=1.0,
                    cutaways=[Cutaway(14.0, 2.0, "messy kitchen", subject="kitchen"),
                              Cutaway(30.0, 2.0, "red car", subject="car")])
    session = broll.StockSession()
    attach_stock(plan, session)
    assert searches == ["messy kitchen", "red car"] and judged == ["kitchen", "car"]
    assert [c.clip.video_id for c in plan.cutaways] == ["pixabay-3"] and not session.picking_failed


def _long_plan(seconds, cutaways):
    words = [Word(f"w{i}", 10 + i * 0.5, 10.4 + i * 0.5, 0.99) for i in range(int(seconds * 2))]
    return EditPlan(words=words, segments=[(10.0, 10.0 + seconds)], speed=1.0,
                    cutaways=[Cutaway(at, 2.0, q) for at, q in cutaways])


@pytest.mark.parametrize("seconds,budget", [(14.0, 2), (50.0, 8), (90.0, 13)])
def test_the_search_budget_grows_with_the_clip_about_one_search_per_seven_seconds(monkeypatch, seconds, budget):
    from app.clipper import edit
    queries = [f"q{n}" for n in range(20)]
    searches = _search_returns(monkeypatch, **{q: [_candidate(n)] for n, q in enumerate(queries, 1)})
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict([]))  # every shot rejected
    plan = _long_plan(seconds, [(10.5 + n * 0.5, q) for n, q in enumerate(queries)])
    assert edit.search_budget(plan) == budget
    attach_stock(plan)
    assert searches == queries[:budget] and plan.cutaways == []


def test_a_clip_gets_every_cutaway_the_quality_rules_allow_with_no_count_cap(monkeypatch):
    """Owner, Nov 2026: "quality should be A+, no B-roll limit". Only the gap and the share stop good shots."""
    from app.clipper import edit
    queries = [f"q{n}" for n in range(7)]
    _search_returns(monkeypatch, **{q: [_candidate(n)] for n, q in enumerate(queries, 1)})
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    plan = _long_plan(60.0, [(13.0 + 8 * n, q) for n, q in enumerate(queries)])
    attach_stock(plan)
    assert [c.query for c in plan.cutaways] == queries  # seven, 8s apart: inside the gap and the 30% share
    # Where the share binds, it is what stops them: 2s shots every 6s of a 30s clip, 9s allowed, so four.
    _search_returns(monkeypatch, **{q: [_candidate(n + 10)] for n, q in enumerate(queries, 1)})
    short = _long_plan(30.0, [(13.0 + 6 * n, q) for n, q in enumerate(queries[:5])])
    attach_stock(short)
    assert len(short.cutaways) == 4
    assert sum(c.seconds for c in short.cutaways) <= short.duration * edit._MAX_CUTAWAY_SHARE + 1e-9
    gaps = [short.to_output(b.at) - (short.to_output(a.at) + a.seconds) for a, b in zip(short.cutaways, short.cutaways[1:])]
    assert all(g >= edit._MIN_CUTAWAY_GAP_SEC - 1e-9 for g in gaps)


def test_a_rate_limit_still_stops_every_search_whatever_the_budget(monkeypatch):
    searches = []

    def search(query):
        searches.append(query)
        raise broll.RateLimited("Pixabay rate limit reached")

    monkeypatch.setattr(broll, "search", search)
    plan = _long_plan(90.0, [(13.0 + 8 * n, f"q{n}") for n in range(9)])
    warnings = attach_stock(plan)
    assert searches == ["q0"] and plan.cutaways == [] and "rate limit" in warnings[0]


def test_when_the_ai_fails_no_unjudged_stock_is_used_and_it_is_not_asked_again(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)], sun=[_candidate(2)])
    calls = []
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": calls.append(spoken))
    session = broll.StockSession()
    plan = _plan((12.0, "rain"), (18.0, "sun"))
    warnings = attach_stock(plan, session)
    assert plan.cutaways == []
    assert len(calls) == 1 and session.picking_failed
    assert len(warnings) == 1 and "left them out" in warnings[0]

    later = _plan((12.0, "rain"))
    assert attach_stock(later, session) == [] and later.cutaways == [] and len(calls) == 1


def test_without_ai_there_is_no_stock_and_nothing_is_searched(monkeypatch):
    searches = _search_returns(monkeypatch, rain=[_candidate(1), _candidate(2)])
    monkeypatch.setattr(ai, "available", lambda: False)
    asked = _stub_thumbnails(monkeypatch)
    plan = _plan((15.0, "rain"))
    warnings = attach_stock(plan)
    assert plan.cutaways == [] and not asked and searches == []
    assert warnings and "no AI" in warnings[0]


def test_dead_thumbnails_cost_one_search_and_leave_the_ai_on(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)], sun=[_candidate(2), _candidate(3)])
    _stub_thumbnails(monkeypatch, failing={"https://cdn/1.jpg"})
    asks = []

    def ask(prompt, *, files=(), model=""):
        asks.append(prompt)
        return {"shots": [2]}

    monkeypatch.setattr(ai, "ask_json", ask)
    session = broll.StockSession()
    plan = _plan((12.0, "rain"), (18.0, "sun"))
    assert attach_stock(plan, session) == []
    assert not session.picking_failed and len(asks) == 1
    # The rain shot could not be shown to the judge, so it is not used unjudged.
    assert [c.clip.video_id for c in plan.cutaways] == ["pixabay-3"]


def _failing_downloads(monkeypatch, bad):
    def deliver(link, path):
        if any(f"/{n}.mp4" in link for n in bad):
            raise broll.StockError("download returned 500")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"v" * 2000)

    monkeypatch.setattr(broll, "_download", deliver)


def test_one_bad_file_chosen_by_the_ai_costs_only_that_cutaway(monkeypatch):
    _search_returns(monkeypatch, a=[_candidate(1)], b=[_candidate(2)], c=[_candidate(3)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    _failing_downloads(monkeypatch, {1, 2})
    session = broll.StockSession()
    plan = _plan((11.0, "a"), (15.0, "b"), (19.0, "c"))
    attach_stock(plan, session)
    assert not session.stopped and [c.clip.video_id for c in plan.cutaways] == ["pixabay-3"]
    assert session.failed_files == 0, "a good download clears the count"


def test_four_bad_files_in_a_row_still_mean_a_dead_cdn(monkeypatch):
    searches = _search_returns(monkeypatch, a=[_candidate(1)], b=[_candidate(2)], c=[_candidate(3)],
                               d=[_candidate(4)], e=[_candidate(5)])
    monkeypatch.setattr(shots, "judge", lambda found, spoken, subject="": shots.Verdict(list(found)))
    _failing_downloads(monkeypatch, {1, 2, 3, 4, 5})
    session = broll.StockSession()
    # Long enough (35s, five searches) that the search budget is not what stops it.
    plan = _long_plan(35.0, [(11.0, "a"), (13.0, "b"), (15.0, "c"), (17.0, "d"), (19.0, "e")])
    attach_stock(plan, session)
    assert session.stopped and searches == ["a", "b", "c", "d"] and plan.cutaways == []


def test_a_crash_while_judging_costs_the_shot_but_not_the_clip(monkeypatch):
    _search_returns(monkeypatch, rain=[_candidate(1)])

    def boom(found, spoken, subject=""):
        raise RuntimeError("sheet went wrong")

    monkeypatch.setattr(shots, "judge", boom)
    plan = _plan((15.0, "rain"))
    warnings = attach_stock(plan)
    assert plan.cutaways == [] and "sheet went wrong" in warnings[0]


def test_tests_cannot_reach_real_services():
    from app.config import Settings
    fresh = Settings()
    assert fresh.pixabay_api_key == "" and fresh.pexels_api_key == "" and fresh.deepgram_api_key == ""
    assert fresh.opencode_bin == "definitely-not-installed"
