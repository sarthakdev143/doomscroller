"""The editor's transcript editing in the browser (saas/web/static/js/editor): cutting and restoring words, adding
the sentences around the clip, what the page posts, and how a cut carries the memes and the trim with it.

The modules are pure and run under node here; tests/test_editor_mirrors.py checks their numbers against the engine.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EDITOR_JS = ROOT / "saas" / "web" / "static" / "js" / "editor"
NODE = shutil.which("node")

SPEC = textwrap.dedent("""
    import assert from "node:assert/strict";
    import * as t from "./transcript.js";
    import * as s from "./state.js";
    import * as c from "./captions.js";

    // GET /edit's transcript: a sentence before the clip, the clip's three (its edit dropped the filler "Um,"),
    // and one after. Words are 0.4 s with 0.1 s between them and 0.6 s between sentences.
    const said = ["Before we start.", "Can you eat this?", "Um, I think so.", "Ten thousand calories.", "Next stop."];
    const words = [];
    const sentences = [];
    let at = 1.0;
    for (const line of said) {
      const first = words.length;
      for (const text of line.split(" ")) {
        words.push({ text, start_s: at, end_s: at + 0.4, i: null });
        at += 0.5;
      }
      sentences.push([first, words.length - 1]);
      at += 0.5;
    }
    // The clip: sentences 1-3 without "Um," (word 7), so its cut is [[3, 6], [8, 13]].
    const firstSegs = t.editSegments(words, [3, 4, 5, 6, 8, 9, 10, 11, 12, 13], 0.12, 0, 30);
    let n = 0;
    for (const w of [3, 4, 5, 6, 8, 9, 10, 11, 12, 13]) words[w].i = n++;
    const tr = t.readTranscript({ words, sentences, cut: [[3, 6], [8, 13]], segments: firstSegs, speed: 1, timed: true,
                                  gap_s: 0.12, excerpt_s: 30, extra_s: 0.45, max_s: 20 });
    assert.deepEqual(tr.cut, [[3, 6], [8, 13]]);

    // The clip's own cut plays its own segments; a new one is recut exactly as the engine cuts.
    const own = t.cutModel(tr, tr.cut);
    assert.deepEqual(own.segments, firstSegs);
    assert.equal(own.endChanged, false);
    assert.ok(Math.abs(own.length - (t.total(firstSegs) + 0.45)) < 1e-9, "the held ending stays while the end does");
    assert.deepEqual(own.words.map((w) => w.w), [3, 4, 5, 6, 8, 9, 10, 11, 12, 13]);

    // Deleting a word cuts it at word edges on the 30 fps grid; restoring brings back what the edit dropped.
    const noThink = t.setRange(tr.cut, 9, 9, false);
    assert.deepEqual(noThink, [[3, 6], [8, 8], [10, 13]]);
    const m1 = t.cutModel(tr, noThink);
    for (const [a, b] of m1.segments) for (const x of [a, b]) assert.ok(Math.abs(x * 30 - Math.round(x * 30)) < 1e-9);
    assert.ok(!m1.segments.some(([a, b]) => a <= words[9].start_s + 0.2 && words[9].start_s + 0.2 <= b));
    assert.deepEqual(t.setRange(tr.cut, 7, 7, true), [[3, 13]], "the filler comes back");
    assert.deepEqual(t.removed(tr, tr.cut), [[7, 7]]);

    // The sentences around the clip wait to be added, nearest first; adding one changes how the clip ends.
    assert.deepEqual(t.context(tr, tr.cut), { before: [[0, 2]], after: [[14, 15]] });
    const longer = t.setRange(tr.cut, 14, 15, true);
    const m2 = t.cutModel(tr, longer);
    assert.equal(m2.endChanged, true);
    assert.ok(Math.abs(m2.length - (m2.seconds + t.END_HOLD)) < 1e-9, "a new ending holds only the run-on");
    assert.deepEqual(t.wholeSentences(tr, 9, 9), [7, 10]);
    assert.deepEqual(t.sentenceOf(tr, 12), [11, 13]);

    // A transcript without sentences gets them from punctuation and pauses.
    assert.deepEqual(t.sentencesOf(words).slice(0, 2), [[0, 2], [3, 6]]);

    // Cut time and excerpt time map both ways at the clip's speed, and a moment in a cut gap snaps forward.
    assert.ok(Math.abs(t.toSource(own.segments, 1, t.toCut(own.segments, 1, 3.3)) - 3.3) < 1e-9);
    assert.equal(t.toCut([[1, 2], [3, 4]], 2, 2.5), 0.5);
    assert.equal(t.toCut([[1, 2]], 1, 9), null);

    // The state: its cut, caption fixes by transcript number, and the spec it posts.
    const limits = s.readLimits({ min_clip_s: 3, meme_duration_s: [0.5, 4], cut_tolerance_s: 2 });
    const ctx = { duration: own.length, words: [], limits, logoAvailable: false, defaults: null, memes: null,
                  transcript: tr, style: "karaoke" };
    const base = s.effective({}, ctx);
    assert.deepEqual(base.cut, { keep: [[3, 6], [8, 13]] });
    assert.equal(base.captions.style, "karaoke", "the clip's own look until another is picked");
    assert.deepEqual(s.toSpec(base, { base, serverKeys: new Set(), ctx }), {});
    // A stored fix by caption number becomes a fix by transcript number, so it follows its word through any cut.
    const stored = s.effective({ captions: { edits: [{ i: 5, text: "Thought" }] } }, ctx);
    assert.deepEqual(stored.captions.edits, [{ w: 9, text: "Thought" }]);

    const st = s.clone(base);
    st.memes = [s.fitMeme({ id: "m1", start_s: own.words.find((w) => w.w === 12).start_s, duration_s: 1, sound: true },
                          { ...ctx, model: own })];
    st.trim = { start_s: own.words[1].start_s, end_s: own.length };
    // Cutting "Can you" (words 3-4) moves the meme with its word and keeps the trim on the word it starts on.
    const after = s.applyKeep(st, t.setRange(st.cut.keep, 3, 3, false), ctx);
    assert.ok(Math.abs(st.memes[0].start_s - after.words.find((w) => w.w === 12).start_s) < 1e-3);
    assert.ok(Math.abs(st.trim.start_s - after.words.find((w) => w.w === 4).start_s) < 1e-3);
    assert.equal(st.trim.end_s, Math.round(after.length * 1000) / 1000, "a trim to the end stays at the end");
    // Cutting the meme's words: it waits (and is not sent); bringing them back returns it to its moment.
    s.applyKeep(st, t.setRange(st.cut.keep, 11, 13, false), ctx);
    assert.equal(st.memes[0].gone, true);
    assert.deepEqual(s.specPart("memes", st.memes, ctx), []);
    const back = s.applyKeep(st, t.setRange(st.cut.keep, 11, 13, true), ctx);
    assert.equal(st.memes[0].gone, undefined);
    assert.ok(Math.abs(st.memes[0].start_s - back.words.find((w) => w.w === 12).start_s) < 1e-3);

    s.setEdit(st, tr.words[9], "Think", limits.captionChars);
    st.captions.style = "pop";
    const spec = s.toSpec(st, { base, serverKeys: new Set(), ctx });
    assert.deepEqual(spec.cut, { keep: [[4, 6], [8, 13]] });
    assert.deepEqual(spec.captions, { enabled: true, edits: [{ w: 9, text: "Think" }], style: "pop" });
    assert.deepEqual(spec.memes, [{ id: "m1", start_s: st.memes[0].start_s, duration_s: 1, sound: true }]);
    // Back to the clip's own words: no cut is sent (the engine keeps the segments it rendered with).
    s.applyKeep(st, tr.cut, ctx);
    assert.equal(s.toSpec(st, { base, serverKeys: new Set(), ctx }).cut, undefined);

    // Captions in the preview: grouped as the renderer groups them, each word said, saying or waiting.
    const groups = c.timedGroups(own.words, "bold");
    assert.deepEqual(groups.map((g) => g.words.map((w) => w.w)), [[3, 4, 5], [6], [8, 9, 10], [11, 12, 13]]);
    const g = groups[0];
    assert.equal(c.groupAt(groups, g.start + 0.01), 0);
    assert.equal(c.groupAt(groups, -1), -1);
    assert.deepEqual(c.wordStates(g, g.words[1].start_s + 0.1).map((x) => x.state), ["said", "now", "waiting"]);
    assert.deepEqual([...c.emphasised(["Ten", "thousand", "calories."])], [1], "the long content word, with no number");
    assert.deepEqual([...c.emphasised(["10,000", "calories"])], [0]);
    console.log("ok");
""")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_editing_by_transcript_in_the_page(tmp_path):
    for name in ("transcript.js", "state.js", "captions.js", "util.js"):
        shutil.copyfile(EDITOR_JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, cwd=tmp_path,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_the_page_offers_every_look_the_engine_draws():
    from saas.jobs.service import CAPTION_STYLES

    page = (ROOT / "saas" / "web" / "templates" / "app" / "editor.html").read_text(encoding="utf-8")
    js = (EDITOR_JS / "captions.js").read_text(encoding="utf-8")
    for name in CAPTION_STYLES:
        assert f'"{name}"' in page and f"  {name}: {{" in js, name
        assert (ROOT / "saas" / "web" / "static" / "media" / "caption-styles" / f"{name}-en-still.webp").is_file()
        assert (ROOT / "saas" / "web" / "static" / "media" / "caption-styles" / f"{name}-hi-still.webp").is_file()


CAPTION_SPACES = textwrap.dedent("""
    import assert from "node:assert/strict";

    // The smallest DOM the caption layer needs: elements, text nodes and dataset/style.
    class El {
      constructor(tag) { this.tagName = tag.toUpperCase(); this.childNodes = []; this.dataset = {}; this.className = "";
        this.style = { setProperty: (k, v) => { this.style[k] = v; } }; }
      append(...xs) { for (const x of xs) this.childNodes.push(typeof x === "string" ? { nodeType: 3, data: x } : x); }
      set textContent(v) { this.childNodes = v ? [{ nodeType: 3, data: String(v) }] : []; }
      get textContent() { return this.childNodes.map((c) => (c.nodeType === 3 ? c.data : c.textContent)).join(""); }
    }
    globalThis.document = { createElement: (tag) => new El(tag) };
    const c = await import("./captions.js");

    const lines = {
      latin: ["That", "box", "alone", "is", "eight", "hundred", "calories."],
      devanagari: ["यह", "प्रधानमंत्री", "ने", "सबको", "समझाया।"],
    };
    for (const [script, texts] of Object.entries(lines)) {
      const words = texts.map((text, n) => ({ text, start_s: n * 0.5, end_s: n * 0.5 + 0.4 }));
      for (const style of c.STYLE_NAMES) {
        const box = new El("p");
        const layer = new c.CaptionLayer(box);
        layer.set(words, style);
        for (const word of words) {
          // Every moment a word is said: while it lands (pop's overshoot) and once it has settled.
          for (const t of [word.start_s + 0.05, word.start_s + 0.3]) {
            layer.paint(t);
            const [line] = box.childNodes;
            const kids = line.childNodes;
            const spans = kids.filter((k) => k.tagName === "SPAN");
            assert.ok(spans.length >= 1, `${script} ${style}`);
            // Word, then exactly one plain space (or the line break), then the next word: never two words touching,
            // never a space inside a word's own span (a styled or scaled span would swallow it).
            for (let k = 0; k < kids.length; k += 1) {
              const node = kids[k];
              if (node.tagName === "SPAN") {
                assert.equal(node.textContent, node.textContent.trim(), `${style}: a word carries no space of its own`);
                assert.ok(!(kids[k + 1] && kids[k + 1].tagName === "SPAN"), `${script} ${style}: words touch at ${t}`);
              } else if (node.nodeType === 3) {
                assert.equal(node.data, " ", `${style}: one plain space between words`);
              } else {
                assert.equal(node.tagName, "BR");
              }
            }
            const shown = spans.map((s) => s.textContent).join(" ");
            const breaks = kids.filter((k) => k.tagName === "BR").length;
            assert.equal(line.textContent.length + breaks, shown.length, `${script} ${style}: every gap is a space`);
            const now = spans.filter((s) => s.dataset.state === "now");
            assert.equal(now.length, 1, `${script} ${style}: one word is being said at ${t}`);
          }
        }
      }
    }
    console.log("ok");
""")


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_caption_words_keep_their_spaces_in_every_look(tmp_path):
    shutil.copyfile(EDITOR_JS / "captions.js", tmp_path / "captions.js")
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(CAPTION_SPACES, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, cwd=tmp_path,
                       stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_a_word_grows_by_its_own_size_never_by_a_transform():
    """A transform scales a word's box without giving it room, so a long word growing covers the space beside it
    ("EIGHTHUNDRED"). The preview grows a word as libass does, by its size, and a box never moves the line."""
    import re

    css = (ROOT / "saas" / "web" / "static" / "css" / "editor.css").read_text(encoding="utf-8")
    rules = re.findall(r"([^{}]*\.ed-cap[^{}]*)\{([^}]*)\}", css)
    assert rules
    for selector, body in rules:
        assert "transform" not in body or "translateY(-50%)" in body, f"{selector.strip()}: {body.strip()}"
    # libass draws each line whole: a grown word widens its line, never pushes itself onto the next.
    line = next(body for selector, body in rules if selector.strip().endswith(".ed-cap__line"))
    assert "white-space: nowrap" in line, "a caption line breaks only where the renderer breaks it"
    frames = re.search(r"@keyframes ed-cap-pop\s*\{(.*?)\n\}", css, re.S).group(1)
    assert "transform" not in frames and "font-size" in frames
    boxed = next(body for selector, body in rules if 'data-style="boxed"' in selector and "now" in selector)
    pad = re.search(r"padding: 0 calc\((\d+) \* var\(--px\)\)", boxed).group(1)
    assert f"margin: 0 calc(-{pad} * var(--px))" in boxed, "the box's padding is taken back, so the line never moves"
