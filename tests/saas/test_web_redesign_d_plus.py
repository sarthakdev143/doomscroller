"""Landing direction D with its two optional screens (/preview/d-plus/): the publish package after "Ready to post."
and five questions after the price. Both live behind d.html's d_plus flag, so approving them is flipping it.

What must hold:
- the approved page is untouched: with the flag off, d.html renders exactly what the approved source renders
  (tests/saas/fixtures/d_approved.html, commit b0d09b7), in every mode of the way in, and it never loads plus.js;
- the variant is a noindex preview, never in the sitemap or a default export, with both screens, one line each;
- the package is the product's own: the approved Shorts, their pipeline titles, descriptions and hashtags (bound to
  the approved files by sha256, and checked against the manifests themselves when they are on this machine), the
  hashtags exactly as saas/jobs/package.py would hand them over, and suggested times from the schedule rules,
  filled in the browser (no clock time in the HTML);
- every answer is what the code, the measurements and config say, checked against them rather than against another
  page's wording: the sources from config; each plan's real upload cap (the catalog, capped by SAAS_MAX_UPLOAD_MB);
  the job time bracketing the whole-job medians in docs/saas/costs-and-pricing.md; word captions for English only
  (Hindi gets its hook and summary lines, per standalone.py and the contract); API and MCP on every paid plan;
- the package's suggested times start at the clip's index in its own job, as package.py offsets them;
- accessible: the Copy button keeps its name, a status line says what a tap did, a folded button is out of the tab
  order, find in page can open an answer; short screens get their own layout, touching only the new screens;
- CSP-clean, the brand from config, every control tracked, nothing moved by a CSS transition (the recordings step
  a fake clock), and a calm and a no-script path for both screens.
"""
from __future__ import annotations

import hashlib
import html as htmllib
import importlib.util
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "saas" / "web"
JS_D = WEB / "static" / "js" / "d"
CSS_D = WEB / "static" / "css" / "redesign-d.css"
APPROVED = Path(__file__).resolve().parent / "fixtures" / "d_approved.html"
MEDIA = WEB / "static" / "media" / "d"
SHORTS_CFG = ROOT / "scripts" / "landing_film" / "shorts.json"
SEED = ROOT / "saas" / "billing" / "seed_catalog.json"
LINES = ("Long video in.", "We find the moments worth posting.", "Cut on the sentence.", "Every word, captioned.",
         "Ready to post.", "Everything you need to post.", None, "Before you ask.", "Join the waitlist.")
TRACKS = ("open", "moments", "cut", "captioned", "ready", "package", "price", "faq", "join")


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = tmp_path_factory.mktemp("preview-d-plus") / "public"
    _exporter().export(out, brand="Zebracut", public_url="https://z.pages.dev", support_email="hi@zebracut.test",
                       turnstile="1x00000000000000000000AA", previews=True)
    return out


@pytest.fixture(scope="module")
def plus(site):
    return (site / "preview" / "d-plus" / "index.html").read_text(encoding="utf-8")


def _text(page: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _ctx(**extra):
    from saas.web import redesign, routes

    ctx = routes.common_context("/preview/d/", "https://z.pages.dev")
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(static_export=True, analytics={"ga4": "", "clarity": ""}, **extra)
    return ctx


def _module(**extra):
    from saas.templating import templates

    return templates.env.get_template("redesign/d.html").make_module(_ctx(**extra))


def _shorts() -> list[dict]:
    path = MEDIA / "shorts.json"
    if not path.is_file():
        pytest.skip("the Shorts are not committed")
    return json.loads(path.read_text(encoding="utf-8"))["shorts"]


# ---- the approved page --------------------------------------------------------------------------------------------

def test_the_approved_page_renders_exactly_as_approved():
    """Flag off, every mode of the way in: the same bytes as the approved source, through the same env and context."""
    from saas.templating import templates

    env = templates.env
    approved = env.from_string(APPROVED.read_text(encoding="utf-8"))
    for mode, google in (("waitlist", False), ("live", True), ("live", False)):
        ctx = _ctx(launch_mode=mode, google_only=google)
        now = env.get_template("redesign/d.html").render(ctx)
        assert now == approved.render(ctx), (mode, google)
        assert "data-d-plus" not in now and "d-pack" not in now and "d-faq" not in now
        assert now != env.get_template("redesign/d.html").render({**ctx, "d_plus": True})


def test_the_approved_page_never_loads_the_new_module(site):
    scenes = (JS_D / "scenes.js").read_text(encoding="utf-8")
    main = (JS_D / "main.js").read_text(encoding="utf-8")
    assert "plus.js" not in main, "no static import: the approved page must not fetch it"
    guard = scenes[scenes.index('if (document.querySelector("[data-d-plus]"))'):]
    assert guard.index('import("./plus.js")') < 120, "the dynamic import sits behind the d_plus guard"
    exported = (site / "static" / "js" / "d" / "scenes.js").read_text(encoding="utf-8")
    assert re.search(r'import\("\./plus\.js\?v=[0-9a-f]{10}"\)', exported), "versioned like every module"
    approved = (site / "preview" / "d" / "index.html").read_text(encoding="utf-8")
    assert "data-d-plus" not in approved


# ---- the variant --------------------------------------------------------------------------------------------------

def test_the_variant_is_a_noindex_preview(site, plus, tmp_path):
    exporter = _exporter()
    assert ("redesign/d.html", "preview/d-plus/index.html", "/preview/d-plus/") in exporter.PREVIEWS
    assert all(len(p) == 3 for p in exporter.PREVIEWS)
    assert exporter.PREVIEW_FLAGS == {"/preview/d-plus/": {"d_plus": True}}
    assert '<meta name="robots" content="noindex, nofollow">' in plus
    for marker in ("{{", "{%", "{#", "Undefined"):
        assert marker not in plus, marker
    assert "/preview/" not in (site / "sitemap.xml").read_text(encoding="utf-8")
    plain = tmp_path / "plain"
    exporter.export(plain, brand="Zebracut", public_url="https://z.pages.dev")
    assert not (plain / "preview").exists()


def test_nine_screens_one_line_each(plus):
    from saas.web import redesign

    per_minute = redesign.d_context(WEB / "static", lambda u: u)["per_minute"]
    sections = re.findall(r'<section class="d-scene[^"]*"[^>]*>(.*?)</section>', plus, re.S)
    assert len(sections) == 9
    assert re.findall(r'data-track-section="(\w+)"', plus) == list(TRACKS)
    for want, sec in zip(LINES, sections):
        assert "<section" not in sec, "no nested sections"
        headings = re.findall(r"<h([12])[^>]*>(.*?)</h\1>", sec, re.S)
        assert len(headings) == 1, sec[:300]
        line = _text(headings[0][1])
        assert line == (want or f"{per_minute} a minute."), line
        assert len(line.split()) <= 8
    main = plus[plus.index("<main"):plus.index("</main>")]
    assert main.count("<form") == 1 and main.index("<form") > main.index('data-track-section="join"')
    assert len(re.findall(r'<input[^>]*type="range"', main)) == 1
    assert not re.search(r"\b\d{1,2}:\d{2}\b", _text(main)), "no clock time in the HTML: the browser fills it in"


def test_the_package_is_the_products_own(plus):
    from saas.jobs import package

    shorts = _shorts()
    approved = {s["id"]: s for s in json.loads(SHORTS_CFG.read_text(encoding="utf-8"))["shorts"]}
    data = _module().d_packages
    pack = plus[plus.index('data-d-plus="pack"'):plus.index('data-track-section="price"')]
    sets = re.findall(r'<div class="d-pack__set"[^>]*>.*?<p class="d-pack__credit">.*?</p>', pack, re.S)
    assert len(sets) == len(shorts) == 3, "every approved Short has its package"
    for i, (short, block) in enumerate(zip(shorts, sets)):
        entry = data[short["id"]]
        assert entry["sha256"] == approved[short["id"]]["sha256"], "bound to the approved file"
        assert htmllib.unescape(re.search(r'data-title="([^"]*)"', block).group(1)) == short["title"]
        assert f'data-card="{i}"' in block
        assert (' hidden>' in block[:block.index(">") + 1]) == (i > 0), "without a script only the first shows"
        text = _text(block)
        assert short["title"] in text and short["credit"] in text
        assert entry["description"] in text
        assert " ".join(entry["hashtags"]) in text
        for label in ("Thumbnail", "Title", "Description", "Hashtags", "Suggested times"):
            assert label in text, label
        # what saas/jobs/package.py would hand over for these words: the same hashtags, and copy within YouTube's limits
        clip = SimpleNamespace(title=short["title"], description=entry["description"],
                               hashtags=[h.lstrip("#") for h in entry["hashtags"]])
        assert package._hashtags(clip) == entry["hashtags"]
        yt = package.platform_copy(clip)["youtube_shorts"]
        assert yt["title"] == short["title"] and yt["description"].startswith(entry["description"])
        assert 'data-track="d-pack-copy"' in block and "Copy title" in block
    assert re.search(r'<figcaption class="d-pack__cap"><span class="d-pack__label">MP4</span> 1080 &times; 1920, '
                     r'<span data-d-pack-dur>27</span> s</figcaption>', pack)
    assert pack.count("<video") == 1, "one video element: the shown Short's file"
    assert 'data-track="d-pack-next"' in pack
    rules = json.loads(re.search(r"data-schedule='([^']+)'", pack).group(1))
    from saas.jobs import schedule

    assert rules["weekday"] == schedule.RULES["youtube_shorts"]["weekday"]
    assert rules["weekend"] == schedule.RULES["youtube_shorts"]["weekend"]


def _footage_dirs() -> list[Path]:
    dirs = [ROOT / "content" / "site-previews" / "d-footage"]
    if ROOT.parent.name == "worktrees":  # a worktree: the runtime content lives in the main checkout
        dirs.append(ROOT.parents[2] / "content" / "site-previews" / "d-footage")
    return [d for d in dirs if d.is_dir()]


def test_the_package_matches_the_pipeline_manifests():
    """Only where the showcase runs' manifests are (content/ is runtime state, never in git or CI)."""
    dirs = _footage_dirs()
    if not dirs:
        pytest.skip("the showcase manifests are not on this machine")
    titles = {s["id"]: s["title"] for s in json.loads(SHORTS_CFG.read_text(encoding="utf-8"))["shorts"]}
    for sid, entry in _module().d_packages.items():
        manifest = dirs[0] / entry["manifest"]
        m = json.loads(manifest.read_text(encoding="utf-8"))
        assert m["title"] == titles[sid]
        assert m["description"] == entry["description"] and m["hashtags"] == entry["hashtags"]
        clip = manifest.parent / m["clip"]
        assert hashlib.sha256(clip.read_bytes()).hexdigest() == entry["sha256"], sid


def _answers(page: str) -> dict:
    faq = page[page.index('data-d-plus="faq"'):page.index('data-track-section="join"')]
    items = re.findall(r'<details class="d-faq__item" name="d-faq" data-d-q>\s*<summary class="d-faq__q" '
                       r'data-track="d-faq-(\w+)">(.*?)</summary>\s*<div class="d-faq__a" data-d-a>'
                       r'<p class="d-faq__in">(.*?)</p></div>\s*</details>', faq, re.S)
    return {key: (_text(q), _text(a)) for key, q, a in items}


def test_five_questions_say_only_what_is_true(plus):
    """Each answer against the code, the measurements or config it rests on, not against another page's wording."""
    from saas.config import settings
    from saas.web import routes

    qa = _answers(plus)
    assert list(qa) == ["rights", "sources", "time", "languages", "api"]
    answers = {k: a for k, (_q, a) in qa.items()}
    for q, a in qa.values():
        assert len(q.split()) <= 8 and q.endswith("?")
        assert 1 <= len(re.findall(r"[.!?](?:\s|$)", a)) <= 2, a
    docs = ROOT / "docs" / "saas"
    contract = (docs / "CONTRACT.md").read_text(encoding="utf-8")
    mcp = (docs / "MCP.md").read_text(encoding="utf-8")
    costs = (docs / "costs-and-pricing.md").read_text(encoding="utf-8")
    terms = (WEB / "templates" / "legal" / "terms.html").read_text(encoding="utf-8")

    # rights: the terms
    assert "permission to use" in terms and "A credit line on a clip is not permission" in terms
    assert "permission to use" in answers["rights"] and "not permission" in answers["rights"]

    # links and uploads: the sources from config, each plan's real cap (catalog, capped by SAAS_MAX_UPLOAD_MB)
    names = routes.landing_context(pricing=None, static=True)["sources"]
    assert answers["sources"].startswith(f"Links from {names[0]} and {len(names) - 1} other sites such as {names[1]} and")
    assert "send anything long as a link" in answers["sources"]
    caps = _exporter().d_uploads(int(settings.max_upload_mb))
    assert f"up to {caps['free']} free, {caps['paid']} on paid plans." in answers["sources"]

    # time: the whole-job medians measured on the render worker (~3 clips), plus the queue
    row = re.search(r"\*\*whole job, ~3 clips\*\* \| \*\*([\d,]+) s \(n=\d+\)\*\* \| \*\*([\d,]+) s", costs)
    english, hindi = (int(x.replace(",", "")) / 60 for x in row.groups())
    low, high = (int(x) for x in re.search(r"About (\d+) to (\d+) minutes", answers["time"]).groups())
    assert low - 2 <= min(english, hindi) and max(english, hindi) <= high, (english, hindi, low, high)
    assert "three Shorts" in answers["time"] and "ahead of you" in answers["time"], "the measured shape, and the queue"
    assert "2-15" not in mcp and "about 20-30 minutes" in mcp, "MCP.md says the same"
    assert "close the tab" in answers["time"]
    worker = (ROOT / "saas" / "jobs" / "worker.py").read_text(encoding="utf-8")
    assert "Claim:" in worker, "jobs run in the worker, not the browser"

    # languages: word captions are English only (standalone.py: timed = language != "hi"; produce.py hides them)
    standalone = (ROOT / "app" / "clipper" / "standalone.py").read_text(encoding="utf-8")
    produce = (ROOT / "app" / "clipper" / "produce.py").read_text(encoding="utf-8")
    assert 'timed = language != "hi"' in standalone
    assert "show_captions = timed if captions is None else (timed and captions)" in produce
    assert "Hindi clips carry no word-by-word captions (`timed` is false): they show the\n  hook and short summary lines" in contract
    assert "is_english_speech or transcript.is_hindi_speech" in standalone, "other speech keeps no words"
    assert answers["languages"].startswith("English, word by word.")
    assert "Hindi clips get their hook and summary lines but no word captions yet" in answers["languages"]
    assert "other languages are clipped without word captions" in answers["languages"]

    # API and MCP: on every paid plan in the catalog, never on the free one
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    paid = [p for p in cat["plans"] if p.get("public") and p["slug"] != "free"]
    assert paid and all(p["features"]["api"] and p["features"]["mcp"] for p in paid), "on any paid plan"
    assert not next(p for p in cat["plans"] if p["slug"] == "free")["features"]["mcp"]
    assert "any paid plan" in mcp and "any paid plan" in answers["api"]
    for absent in ("<app-host>", "/api/v1", "/mcp", "ChatGPT"):
        assert absent not in answers["api"], "no placeholder address, and no client that needs a bridge"


def test_upload_caps_are_each_plans_real_cap(tmp_path):
    """saas/jobs/uploads.py takes min(plan max_upload_mb, SAAS_MAX_UPLOAD_MB): the question says what a visitor gets."""
    exporter = _exporter()
    uploads = (ROOT / "saas" / "jobs" / "uploads.py").read_text(encoding="utf-8")
    assert 'min(int(feats.get("max_upload_mb", 500)), settings.max_upload_mb)' in uploads
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    free = next(p for p in cat["plans"] if p["slug"] == "free")["features"]["max_upload_mb"]
    assert exporter.d_uploads(2048) == {"free": exporter._size(free), "paid": "2 GB"}
    assert exporter.d_uploads(2048)["free"] == "500 MB"
    assert exporter.d_uploads(95) == {"free": "95 MB", "paid": "95 MB"}, "the beta edge: one cap for everyone"
    from saas.templating import templates

    page = templates.env.get_template("redesign/d.html").render(
        {**_ctx(launch_mode="waitlist", google_only=False), "d_plus": True, "d_uploads": exporter.d_uploads(95)})
    assert "Or upload a file, up to 95 MB." in _answers(page)["sources"][1]
    page = templates.env.get_template("redesign/d.html").render(
        {**_ctx(launch_mode="waitlist", google_only=False), "d_plus": True})
    assert _answers(page)["sources"][1].endswith("Or upload a file."), "no cap known: no size named"


def test_package_times_start_at_the_clips_place_in_its_own_job(plus):
    """package.py offsets a clip's times by clip.idx, its index in its own job (clip_NN -> NN - 1), not the shelf's."""
    package = (ROOT / "saas" / "jobs" / "package.py").read_text(encoding="utf-8")
    assert "schedule.suggest(tz, offset=max(0, int(clip.idx or 0)))" in package
    data = _module().d_packages
    for sid, entry in data.items():
        assert entry["idx"] == int(re.search(r"clip_(\d+)_", entry["manifest"]).group(1)) - 1, sid
    assert data["neptune_clip_01_0_29"]["idx"] == 0, "the first clip of its own job, third on the shelf"
    idxs =re.findall(r'data-d-set="\d" data-card="(\d)" data-idx="(\d)"', plus)
    assert idxs == [("0", "0"), ("1", "1"), ("2", "0")]
    js = (JS_D / "plus.js").read_text(encoding="utf-8")
    assert "slots.slice(st.idx, st.idx + 3)" in js


def test_accessible_controls(plus):
    pack = plus[plus.index('data-d-plus="pack"'):plus.index('data-track-section="price"')]
    for tag in re.findall(r"<button class=\"d-pill d-pack__copy\"[^>]*>.*?</button>", pack, re.S):
        assert 'aria-label="Copy title"' in tag, "the name never flips to Copied"
        assert '<span data-d-copy-label aria-hidden="true">Copy title</span>' in tag
    assert pack.count('aria-label="Copy title"') == 3
    assert '<p class="d-pack__status" role="status" data-d-status></p>' in pack
    js = (JS_D / "plus.js").read_text(encoding="utf-8")
    assert "this.say(`Showing: ${st.el.dataset.title}`)" in js, "Next says which Short is showing"
    assert "this.say(ok ? `Title copied: ${text}`" in js
    assert "p.btn.tabIndex = -1" in js, "a folded Copy button is out of the tab order"
    assert 'it.el.addEventListener("toggle"' in js, "find in page opens an answer and it stays open"
    calm = js[js.index("  calm() {"):]
    assert 'document.documentElement.classList.remove("d-dragging")' in calm


def test_short_screens_fit_and_touch_only_the_new_screens():
    css = CSS_D.read_text(encoding="utf-8")
    for query in ("@media (orientation: landscape) and (max-height: 720px)",
                  "@media (orientation: portrait) and (max-width: 900px) and (max-height: 740px)"):
        block = css[css.index(query):]
        block = block[:block.index("\n}\n") + 3] if "\n}\n" in block else block
        assert ".d-pack" in block and ".d-faq" in block, query
        for line_rule in re.findall(r"([^{}]*\.d-line--dom[^{}]*)\{", block):
            assert all("d-scene--pack" in sel or "d-scene--faq" in sel for sel in line_rule.split(",")), line_rule


def test_csp_clean_tracked_and_branded(plus):
    scripts = re.findall(r"<script\b([^>]*)>", plus)
    assert scripts and all('src="' in s for s in scripts), "no inline scripts"
    body = plus[plus.index("<body"):]
    assert 'style="' not in body and not re.search(r"\son[a-z]+=", body)
    assert "Zebracut" in plus and "doomscroller" not in plus.lower()
    assert "doomscroller" not in (JS_D / "plus.js").read_text(encoding="utf-8").lower()
    for tag in re.findall(r"<(?:a|button|summary)\b[^>]*>", body):
        assert "data-track=" in tag, tag
    for track in ("d-pack-copy", "d-pack-next", "d-faq-rights", "d-faq-api"):
        assert f'data-track="{track}"' in plus, track


def test_nothing_moves_on_a_css_transition():
    css = CSS_D.read_text(encoding="utf-8")
    start = css.rindex("/*", 0, css.index("the optional screens (d_plus)"))
    plus_css = re.sub(r"/\*.*?\*/", "", css[start:], flags=re.S)
    assert "transition" not in plus_css and "animation" not in plus_css, "plus.js moves them on its tick"
    js = (JS_D / "plus.js").read_text(encoding="utf-8")
    assert "setTimeout" not in js and "setInterval" not in js, "time is the tick's"
    assert ".catch(" in js, "a refused clipboard is handled, never an unhandled rejection"


def test_calm_and_no_script_paths(plus):
    css = CSS_D.read_text(encoding="utf-8")
    assert re.search(r"\.d-pack__set\[hidden\]\s*\{\s*display: none;", css), "[hidden] beats display: contents"
    assert re.search(r'html:not\(\[data-d\]\) \.d-faq__item\[open\]', css), "an open question shows without a script"
    js = (JS_D / "plus.js").read_text(encoding="utf-8")
    assert "if (!this.s.filmMode || this.s.reduce)" in js, "the calm page turns to the next Short at once"
    assert 'it.el.removeAttribute("name")' in js, "one open at a time is the browser's job until the script runs"
