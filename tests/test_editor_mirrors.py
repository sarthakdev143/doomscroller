"""The editor page's previews against the engine: the same numbers on both sides of the seam.

The page recomputes a transcript cut (saas/web/static/js/editor/transcript.js) to preview it before any render, frames
the clean source for every format (frame.js) and draws the captions in the chosen look (captions.js). Each mirrors
engine code, and these run the page's modules under node beside the Python they mirror, so a change to one side that
the other did not get fails here instead of in a customer's preview.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.clipper import canvas as canvases
from app.clipper import caption_styles, captions, editor, render, timeline
from app.clipper.media import MediaInfo
from app.clipper.transcribe import Word
from app.config import settings

ROOT = Path(__file__).resolve().parents[1]
EDITOR_JS = ROOT / "saas" / "web" / "static" / "js" / "editor"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node not installed")


def _node(tmp_path: Path, script: str, payload: dict) -> dict:
    for name in ("transcript.js", "frame.js", "captions.js"):
        shutil.copyfile(EDITOR_JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "input.json").write_text(json.dumps(payload), encoding="utf-8")
    (tmp_path / "run.js").write_text(script, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "run.js")], capture_output=True, text=True, cwd=tmp_path,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _words():
    """Speech with uneven pauses, fillers and the odd long gap, on non-round times (as a transcript gives them)."""
    out, t = [], 3.217
    for n in range(60):
        length = 0.18 + (n * 37 % 23) / 60
        out.append(Word(f"w{n}" + ("." if n % 7 == 6 else ""), round(t, 3), round(t + length, 3)))
        t += length + (0.05 if n % 7 != 6 else 0.45 + (n % 3) * 0.3) + (n % 5) * 0.013
    return out


CUTS = [
    [[0, 59]],
    [[0, 10], [13, 40], [42, 59]],
    [[5, 5], [7, 9], [30, 33]],
    [[1, 2], [3, 30]],
    [[20, 59]],
    [[0, 0], [59, 59]],
]


def test_the_page_cuts_a_transcript_exactly_as_the_engine(tmp_path):
    words = _words()
    gap, excerpt_s = 0.12, words[-1].end + 2.0
    payload = {"words": [{"start_s": w.start, "end_s": w.end, "text": w.text} for w in words], "cuts": CUTS,
               "gap": gap, "excerpt": excerpt_s}
    out = _node(tmp_path, """
        import fs from "node:fs";
        import * as t from "./transcript.js";
        const p = JSON.parse(fs.readFileSync("input.json", "utf8"));
        const segs = p.cuts.map((keep) => t.editSegments(p.words, t.flat(keep), p.gap, 0, p.excerpt));
        const grid = [0.25, 0.75, 1.75, 2.25, 37.5 / 30, 1 / 60, 0.1, 99.999];
        console.log(JSON.stringify({ segs, grid: grid.map(t.onGrid) }));
    """, payload)
    for keep, js in zip(CUTS, out["segs"]):
        kept = [i for a, b in keep for i in range(a, b + 1)]
        py = timeline.edit_segments(words, kept, gap, start=0.0, end=excerpt_s)
        assert [list(s) for s in py] == js, keep
    assert out["grid"] == [timeline.on_grid(x) for x in (0.25, 0.75, 1.75, 2.25, 37.5 / 30, 1 / 60, 0.1, 99.999)]


def test_the_page_and_the_engine_agree_on_a_cut_from_a_manifest(monkeypatch, tmp_path):
    """The whole path: the manifest's own words, through GET /edit's transcript, to the page's cut and timeline."""
    from saas.jobs.editor import transcript_view  # the web layer's view, as the page receives it

    words = _words()
    inside = [w for w in words if 10.0 <= w.start < 30.0]
    first = words.index(inside[0])
    edit_segments = timeline.edit_segments(inside, list(range(len(inside))), 0.12, start=10.0, end=30.0)
    manifest = {"words": [{"text": w.text, "start": w.start, "end": w.end} for w in words], "timed": True,
                "edit": {"segments": [list(s) for s in edit_segments], "speed": 1.12, "words": []},
                "duration_s": timeline.total_duration(edit_segments) / 1.12 + 0.6, "edit_gap_s": 0.12,
                "signals": {"duration": words[-1].end + 2.0}, "options": {"max_clip_seconds": 60}}
    view = transcript_view(manifest)
    keep = [[first, first + 5], [first + 8, first + len(inside) + 3]]
    out = _node(tmp_path, """
        import fs from "node:fs";
        import * as t from "./transcript.js";
        const p = JSON.parse(fs.readFileSync("input.json", "utf8"));
        const tr = t.readTranscript(p.view);
        const m = t.cutModel(tr, p.keep);
        const own = t.cutModel(tr, tr.cut);
        console.log(JSON.stringify({ segs: m.segments, length: m.length, ownLength: own.length, ownSegs: own.segments,
          cut: tr.cut, words: m.words.map((w) => [w.w, w.start_s]) }));
    """, {"view": view, "keep": keep})
    assert out["segs"] == [list(s) for s in editor.timed_cut(manifest, keep)]
    length, _ = editor.cut_timeline(manifest, editor.timed_cut(manifest, keep), keep)
    assert out["length"] == pytest.approx(length, abs=1e-9)
    # The clip's own cut is its own segments, never a recut, and the length the clip has.
    assert out["cut"] == editor.original_keep(manifest) and out["ownSegs"] == manifest["edit"]["segments"]
    assert out["ownLength"] == pytest.approx(manifest["duration_s"], abs=1e-9)
    edit = editor.EditPlan(words=[], segments=editor.timed_cut(manifest, keep), speed=1.12)
    for w, start in out["words"]:
        assert start == pytest.approx(edit.to_output(words[w].start), abs=1e-9)


SOURCES = [(1920, 1080), (1280, 720), (720, 1280), (1080, 1080), (1440, 1080), (1080, 1350), (480, 1080)]


def test_the_page_frames_every_format_as_the_renderer(monkeypatch, tmp_path):
    cases = [(aspect, layout, w, h) for aspect in canvases.ASPECTS for layout in ("framed", "fill") for w, h in SOURCES]
    out = _node(tmp_path, """
        import fs from "node:fs";
        import { frameOf, logoBox } from "./frame.js";
        const p = JSON.parse(fs.readFileSync("input.json", "utf8"));
        console.log(JSON.stringify(p.cases.map(([aspect, layout, width, height]) => {
          const f = frameOf(aspect, { layout, width, height });
          return { f, logo: logoBox(f, "bottom-right", 0.12), centre: logoBox(f, null, null) };
        })));
    """, {"cases": cases})
    for (aspect, layout, w, h), js in zip(cases, out):
        monkeypatch.setattr(settings, "clip_aspect", aspect)
        monkeypatch.setattr(settings, "clip_layout", layout)
        info = MediaInfo(duration=60.0, width=w, height=h, fps=30.0, has_audio=True)
        canvas = canvases.current()
        pw, ph = render._picture_size(info)
        f = js["f"]
        where = (aspect, layout, w, h)
        assert (f["width"], f["height"]) == (canvas.width, canvas.height), where
        if ph:
            assert f["picture"] == {"x": (canvas.width - pw) // 2, "y": (canvas.height - ph) // 2, "w": pw, "h": ph}, where
        else:
            assert f["fills"] is True, where
        letterbox = bool(ph) and pw >= canvas.width
        assert f["letterbox"] is letterbox, where
        top = (canvas.height - ph) // 2
        layout_ = canvas.text_layout(top, top + ph, framed=True) if letterbox else canvas.text_layout()
        assert (f["captionY"], f["hookY"], f["brandY"]) == (layout_.caption_y, layout_.hook_y, layout_.brand_y), where
        assert f["meme"]["width"] == canvas.meme_width, where
        # A scaled logo is a share of the short side, in a box half as tall (render.py); the default box is 220x88.
        box_w = max(2, int(round(canvas.short_side * 0.12)) // 2 * 2)
        assert (js["logo"]["w"], js["logo"]["h"]) == (box_w, max(2, int(round(box_w * 0.5)) // 2 * 2)), where
        assert (js["centre"]["w"], js["centre"]["h"]) == render._LOGO_BOX, where
        assert js["centre"]["y"] + js["centre"]["h"] / 2 == canvas.brand_y(top, letterbox), where


def test_the_page_groups_captions_as_the_renderer_in_every_look(tmp_path):
    words = [Word(t, i * 0.4, i * 0.4 + 0.3) for i, t in enumerate(
        "So we drove the Lamborghini all the way to the port, and then? Ten thousand calories. "
        "Absolutely unbelievable, honestly. धीरे धीरे सब ठीक होगा। Done".split())]
    words[6] = Word(words[6].text, words[6].start + 0.9, words[6].end + 0.9)  # a pause opens a new group
    out = _node(tmp_path, """
        import fs from "node:fs";
        import * as c from "./captions.js";
        const p = JSON.parse(fs.readFileSync("input.json", "utf8"));
        const res = {};
        for (const name of c.STYLE_NAMES) {
          const s = c.STYLES[name];
          res[name] = { style: s, groups: c.groupWords(p.words, s.maxWords, s.lineChars).map((g) => g.length) };
        }
        res.lens = p.words.map((w) => c.visualLen(w.text));
        res.breaks = [["Lamborghini", "drove", "far"], ["So", "we"], ["unbelievable", "honestly."]].map((t) => c.lineBreak(t, 16));
        console.log(JSON.stringify(res));
    """, {"words": [{"text": w.text, "start_s": w.start, "end_s": w.end} for w in words]})
    assert set(caption_styles.NAMES) == {k for k in out if k not in ("lens", "breaks")}
    for name, style in caption_styles.STYLES.items():
        js = out[name]["style"]
        assert (js["upper"], js["size"], js["grow"], js["maxWords"], js["lineChars"], js["outline"], js["shadow"]) == \
            (style.uppercase, style.size, style.grow, style.max_words, style.line_chars, style.outline, style.shadow), name
        assert js["highlight"] == style.highlight and js["label"] == style.label, name
        py = [len(g) for g in captions.group_words(words, style.max_words, style.line_chars)]
        assert out[name]["groups"] == py, name
    assert out["lens"] == [captions.visual_len(w.text) for w in words]
    for tokens, split in zip([["Lamborghini", "drove", "far"], ["So", "we"], ["unbelievable", "honestly."]], out["breaks"]):
        lines = captions._line_breaks(tokens, 16)
        assert split == (len(lines[0].split()) if len(lines) > 1 else len(tokens)), tokens
