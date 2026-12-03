"""The AI budget of one typical SaaS job, measured on the real pipeline code with a fake transport.

A 10-minute English talk, three clips, stock footage and memes on: ``standalone.clip_to_directory`` runs for real
(picking, the payoff check, each clip's edit pass, the caption check, the stock judge and confirm, the reaction check),
with only the network, ffmpeg and the render stubbed. Every request goes to the fake transport, which answers like a
model would and reports usage as a provider does (about 4 characters a token, one per 28x28 patch of a picture), so
``meter["llm"]`` is the real metering path. No request leaves the machine and no real key is used.

Run with ``-s`` to print the per-call table."""
from __future__ import annotations

import json
import re
from pathlib import Path

import numpy as np
import pytest

from app.clipper import ai, broll, edit, memes, produce, shots, standalone, subtitles
from app.clipper.media import MediaInfo
from app.clipper.signals import Signals
from app.clipper.transcribe import Transcript, Word
from app.config import settings

GROQ = "https://api.groq.com/openai/v1"
INFO = MediaInfo(duration=600.0, width=1280, height=720, fps=30.0, has_audio=True)
_LINES = (
    "The city of Zurich has a huge airport that handles 30 million travellers.",
    "Every morning the bakery sells fresh chocolate to hundreds of hungry tourists.",
    "Nobody expected the old train to arrive exactly on time that day.",
    "Scientists measured the glacier and found it lost 40 metres of ice.",
    "My grandmother still swears the secret is cooking the rice very slowly.",
    "Then the dog stole the entire birthday cake right off the table.",
    "Engineers built the bridge in only 18 months using recycled steel beams.",
    "Honestly that was the funniest thing I have ever seen in my life.",
)
_SECONDS_PER_WORD = 0.4


def _talk() -> list[Word]:
    words, at = [], 0.0
    while at < INFO.duration - 10:
        for line in _LINES:
            for token in line.split():
                words.append(Word(token, round(at, 2), round(at + _SECONDS_PER_WORD - 0.05, 2)))
                at += _SECONDS_PER_WORD
            at += 0.3
    return [w for w in words if w.end <= INFO.duration - 5]


def _numbered(text: str) -> list[tuple[int, str]]:
    return [(int(n), line) for n, line in re.findall(r"^\[(\d+)\] (.+)$", text, re.MULTILINE)]


def _kind(prompt: str, images: int) -> str:
    if images:
        if "burned-in captions" in prompt:
            return "caption check (vision)"
        if "stock video shots" in prompt:
            return "stock judge (vision)"
        return "stock confirm (vision)"
    for marker, kind in (("You choose the moments", "pick moments"), ("must work as a complete short", "payoff check"),
                         ("needs an on-screen hook", "hook rewrite"), ("short-form video editor cutting", "edit pass"),
                         ("A reaction GIF with that mood", "reaction check"), ("lines of speech in Hindi", "gloss check")):
        if marker in prompt:
            return kind
    return "other"


def _answer(kind: str, prompt: str) -> str:
    if kind == "pick moments":
        count = int(re.search(r"Give up to (\d+) clips", prompt).group(1))
        taken = {int(n) for a, b in re.findall(r"(\d+)-(\d+)", prompt.split("no clip may include them:")[-1][:200])
                 for n in range(int(a), int(b) + 1)} if "no clip may include them" in prompt else set()
        clips, first = [], 2
        while len(clips) < count and first + 6 < len(_numbered(prompt)):
            if not taken & set(range(first, first + 6)):
                clips.append({"first": first, "last": first + 5, "title": f"Why Zurich never sleeps {first}",
                              "hook": "Why Zurich never sleeps", "reveal": "the airport twist",
                              "description": "A city that never stops moving.", "tags": ["travel", "zurich"],
                              "score": 88, "why": "a complete story"})
            first += 12
        return json.dumps({"clips": clips})
    if kind == "payoff check":
        return json.dumps({"clips": [{"clip": int(k), "last": int(last)}
                                     for k, last in re.findall(r"^Clip (\d+): sentences \d+-(\d+)", prompt, re.M)]})
    if kind == "edit pass":
        blocks = re.split(r"^Clip \d+ sentences:$", prompt.split("Video title:")[-1], flags=re.M)[1:]
        edits = [_edit(_numbered(block)) for block in blocks]
        if not edits:
            return json.dumps(_edit(_numbered(prompt.split("Sentences:")[-1])))
        return json.dumps({"clips": [{"clip": n, **e} for n, e in enumerate(edits, 1)]})
    if kind == "reaction check":
        return json.dumps({"keep": [1]})
    if kind == "hook rewrite":
        return json.dumps({"hooks": ["Why Zurich never sleeps"] * 6})
    if kind == "caption check (vision)":
        return json.dumps({"captions": False})
    if kind == "stock judge (vision)":
        return json.dumps({"shots": [1]})
    if kind == "stock confirm (vision)":
        return json.dumps({"fits": True})
    return "{}"


def _edit(lines: list[tuple[int, str]]) -> dict:
    out = {"keep": [n for n, _ in lines], "beats": [], "reactions": [], "broll": []}
    for n, text in lines:
        if "funniest" in text:
            out["reactions"].append({"sentence": n, "phrase": "funniest thing", "mood": "laugh"})
        for thing, phrase, query in (("chocolate", "fresh chocolate", "chocolate box"),
                                     ("bridge", "the bridge", "steel bridge"), ("airport", "huge airport", "busy airport")):
            if thing in text:
                out["broll"].append({"sentence": n, "phrase": phrase, "subject": thing, "query": query, "seconds": 2.5})
        if "glacier" in text:
            out["beats"].append({"sentence": n, "phrase": "40 metres", "text": "40", "label": "metres", "style": "stat"})
    return out


class _Response:
    def __init__(self, body):
        self.status_code, self._body, self.headers = 200, body, {}
        self.text = ""

    def json(self):
        return self._body


@pytest.fixture
def job(monkeypatch, tmp_path):
    """The SaaS's Groq setup and every non-AI stage stubbed; returns the list of calls the fake transport saw."""
    for name, value in {"clip_ai_backend": "api", "clip_ai_api_provider": "openai_compatible",
                        "clip_ai_api_base_url": GROQ, "clip_ai_api_key": "gsk_test_only",
                        "clip_ai_api_model": "openai/gpt-oss-120b", "clip_ai_api_vision_model": "qwen/qwen3.8-27b",
                        "clip_ai_api_effort": "low", "clip_ai_api_vision_effort": "none",
                        "clip_ai_api_max_tokens": 2048, "clip_ai_api_models": "", "clip_ai_api_vision_models": "",
                        "content_dir": str(tmp_path / "content"),
                        "pixabay_api_key": "px_test_only", "pexels_api_key": ""}.items():
        monkeypatch.setattr(settings, name, value)
    for name in ("_low_effort_models", "_reasoning_off_models", "_reasoning_required"):
        monkeypatch.setattr(ai, name, set())
    monkeypatch.setattr(ai, "_reply_caps", {})
    monkeypatch.setattr(ai, "_image_caps", {})
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    ai.reset_capacity()
    calls: list[dict] = []

    def post(url, json=None, headers=None, timeout=None):
        content = json["messages"][-1]["content"]
        parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
        prompt = "".join(p.get("text", "") for p in parts)
        pictures = [p["image_url"]["url"] for p in parts if p.get("type") == "image_url"]
        images = len(pictures)
        kind = _kind(prompt, images)
        reply = _answer(kind, prompt)
        tokens_in = (len(prompt) + len(json["messages"][0]["content"])) // 4 + sum(map(_image_tokens, pictures))
        calls.append({"kind": kind, "model": json["model"], "in": tokens_in, "out": len(reply) // 4})
        return _Response({"model": json["model"], "usage": {"prompt_tokens": tokens_in,
                                                            "completion_tokens": len(reply) // 4},
                          "choices": [{"message": {"content": reply}, "finish_reason": "stop"}]})

    monkeypatch.setattr(ai.httpx, "post", post)

    from app.clipper.ingest import SourceVideo
    src = tmp_path / "talk.mp4"
    src.write_bytes(b"v")
    words = _talk()
    seconds = int(INFO.duration)
    flat = np.zeros(seconds)
    monkeypatch.setattr(standalone, "require_tools", lambda: None)
    monkeypatch.setattr(standalone, "fetch", lambda s: SourceVideo(path=str(src), title="Cities that never sleep",
                                                                    source="local", source_id="talk"))
    monkeypatch.setattr(standalone, "probe", lambda p: INFO)
    monkeypatch.setattr(standalone, "transcribe",
                        lambda p, i, **k: Transcript(words=words, language="en", duration=INFO.duration))
    monkeypatch.setattr(standalone, "analyse", lambda p, i: Signals(INFO.duration, flat, flat, flat, flat, flat, []))
    monkeypatch.setattr(standalone, "make_thumbnail", lambda path, d: None)
    monkeypatch.setattr(standalone, "write_bundle", lambda clip_path, **kw: None)
    monkeypatch.setattr(standalone, "shown_score", lambda *a, **k: {"score": 88.0, "reason": "", "parts": {}})
    monkeypatch.setattr(standalone, "resolve_sfx_pack", lambda explicit, cache: tmp_path / "cc0")
    monkeypatch.setattr(standalone.sfx_mod, "trending", lambda **k: {})

    def run_ffmpeg(args):
        Path(args[-1]).write_bytes(_jpeg())

    monkeypatch.setattr(subtitles, "run_ffmpeg", run_ffmpeg)

    class _Plan:
        duration, tail, music = 28.0, 0.0, ""

    def render_edit(src_, info, signals, moment, words_, out_path, edit_, **kw):
        Path(out_path).write_bytes(b"clip")
        return produce.Produced(plan=_Plan(), edit=edit_)

    monkeypatch.setattr(produce, "render_edit", render_edit)
    monkeypatch.setattr(shots, "_thumbnail", lambda client, link: np.zeros((90, 160, 3), np.uint8))
    monkeypatch.setattr(shots, "_window_frames", lambda *a: [np.zeros((90, 160, 3), np.uint8)] * 3)

    def fetch(query, seconds, *, exclude=(), choose=None, verify=None):
        found = [broll.Candidate(f"{query}-{n}", f"https://stock.example/{n}.mp4", 10.0, thumbnail="t")
                 for n in range(4)]
        picked = choose(found)
        if picked and choose.verify("stock.mp4", 0.0, seconds):
            return broll.StockClip(picked[0].video_id, "stock.mp4", 10.0, author="Ana")
        return None

    monkeypatch.setattr(broll, "fetch", fetch)
    monkeypatch.setattr(memes, "available", lambda: True)
    monkeypatch.setattr(memes, "provider", lambda: "giphy")
    monkeypatch.setattr(memes, "fetch", lambda *a, **k: None)
    return calls


def _jpeg() -> bytes:
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (480, 270)).save(out, format="JPEG")  # the caption check's frames are 480 wide
    return out.getvalue()


def _image_tokens(data_url: str) -> int:
    """A vision model's tokens for one picture: one per 28x28 patch, as Qwen-VL counts them."""
    import base64
    import math
    from io import BytesIO

    from PIL import Image

    with Image.open(BytesIO(base64.b64decode(data_url.split(",", 1)[1]))) as img:
        return math.ceil(img.width / 28) * math.ceil(img.height / 28)


def _table(calls: list[dict]) -> str:
    rows = {}
    for call in calls:
        row = rows.setdefault((call["kind"], call["model"]), [0, 0, 0])
        row[0] += 1
        row[1] += call["in"]
        row[2] += call["out"]
    lines = [f"{'call':<26}{'model':<24}{'n':>3}{'in tok':>9}{'out tok':>9}"]
    lines += [f"{k:<26}{m:<24}{n:>3}{i:>9}{o:>9}" for (k, m), (n, i, o) in rows.items()]
    lines.append(f"{'total':<50}{len(calls):>3}{sum(c['in'] for c in calls):>9}{sum(c['out'] for c in calls):>9}")
    return "\n".join(lines)


def test_one_typical_job_spends_its_calls_where_they_are_worth_it(job, tmp_path):
    result = standalone.clip_to_directory("talk.mp4", tmp_path / "out", count=3, broll=True, memes=True)
    print("\n" + _table(job))
    assert len(result["clips"]) == 3
    llm = result["meter"]["llm"]
    assert sum(v.get("calls", 0) for v in llm.values()) == len(job)  # every call is metered
    kinds = [c["kind"] for c in job]
    # Every safeguard still runs: the caption check, the payoff check, the stock judge and its confirm, the mood check.
    for kind in ("caption check (vision)", "pick moments", "payoff check", "stock judge (vision)",
                 "stock confirm (vision)", "reaction check"):
        assert kind in kinds, kind
    # Three clips' edits in one request (was one each), and every clip still got its own edit: its B-roll was judged.
    assert kinds.count("edit pass") == 1 and kinds.count("stock judge (vision)") == 3
    # Simple judgements go to Groq's small model, so the large one's daily budget is spent on picking and editing.
    assert {c["model"] for c in job if c["kind"] == "reaction check"} == {"openai/gpt-oss-20b"}
    large = [c for c in job if c["model"] == "openai/gpt-oss-120b"]
    # Full-size calls are balanced over both models with the large one weighted first (app/balance.py): picking, the
    # first full-size call, takes it; the payoff check then spreads to the small one.
    assert [c["kind"] for c in large] == ["pick moments", "edit pass"]
    # Before: 15 calls, 18,709 tokens in; 8 of the calls and 10,974 of the tokens on gpt-oss-120b.
    assert len(job) == 13 and sum(c["in"] for c in job) < 16000 and sum(c["in"] for c in large) < 6500


def _moments_of(words, count, seconds=24.0):
    from app.clipper.moments import Moment

    return [Moment(10.0 + n * 60, 10.0 + n * 60 + seconds, kind="speech") for n in range(count)]


def test_the_edit_pass_asks_about_three_clips_at_a_time_as_they_are_reached(monkeypatch):
    words = _talk()
    asked: list[str] = []

    def reply(prompt, **_):
        asked.append(prompt)
        return json.loads(_answer("edit pass", prompt))

    monkeypatch.setattr(ai, "ask_json", reply)
    moments = _moments_of(words, 4)
    run = edit.EditPass(moments)
    plans = [run(moments[0], words, title="t")]
    assert len(asked) == 1 and "cutting 3 clips" in asked[0] and asked[0].count(" sentences:\n[0] ") == 3
    plans += [run(m, words, title="t") for m in moments[1:]]
    assert len(asked) == 2 and "cutting one clip" in asked[1]  # the fourth clip, when it is reached
    # Each clip's own reply reached its own plan: the stock candidate was named in its own clip's words.
    for moment, plan in zip(moments, plans):
        assert all(moment.start <= c.at <= moment.end for c in plan.cutaways)
    assert all(plan.words for plan in plans)


def test_a_clip_the_batched_reply_leaves_out_is_asked_about_alone(monkeypatch):
    words = _talk()
    asked: list[str] = []

    def reply(prompt, **_):
        asked.append(prompt)
        answer = json.loads(_answer("edit pass", prompt))
        if "clips" in answer:
            answer["clips"] = answer["clips"][:1]  # cut off after the first clip
        return answer

    monkeypatch.setattr(ai, "ask_json", reply)
    moments = _moments_of(words, 3)
    plans = edit.build_edits(moments, words, title="t")
    assert len(asked) == 3 and all("cutting one clip" in p for p in asked[1:])
    assert len(plans) == 3 and all(plan.words for plan in plans)


def test_the_payoff_check_lists_each_sentence_once_and_skips_clips_nothing_can_follow(monkeypatch):
    from app.clipper import moments
    from app.clipper.moments import Sentence

    # A pause after sentence 24: nothing after it can be a clip's outcome.
    sentences = [Sentence(i, i * 5.0 + (10 if i > 24 else 0), i * 5.0 + 4.5 + (10 if i > 24 else 0), f"Line {i}.")
                 for i in range(30)]
    prompt = moments._payoff_prompt([(0, 2, 7), (1, 10, 15)], sentences)
    assert "Clip 0: sentences 2-7; what comes next: sentences 8-22" in prompt
    assert "Clip 1: sentences 10-15; what comes next: sentences 16-24" in prompt
    # The two clips' stretches overlap; each sentence is still written once.
    assert all(prompt.count(f"[{i}] Line {i}.") == 1 for i in range(2, 25)) and "[25]" not in prompt
    asked = []
    monkeypatch.setattr(ai, "ask_json", lambda *a, **k: asked.append(a) or None)
    reply = {"clips": [{"first": 20, "last": 24}, {"first": 26, "last": 29}]}
    assert moments._complete_payoffs(reply, sentences, [], 160.0) is reply
    assert asked == []  # one clip stops at the pause, the other ends the talk: both can only be complete
