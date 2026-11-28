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
- every answer is what the docs and config already say (sources and upload cap from config, the job time from
  docs/saas/MCP.md, Hindi from the contract, API and MCP on every paid plan in the catalog);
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


def test_five_questions_from_the_docs(plus):
    from saas.config import settings
    from saas.web import routes

    faq = plus[plus.index('data-d-plus="faq"'):plus.index('data-track-section="join"')]
    items = re.findall(r'<details class="d-faq__item" name="d-faq" data-d-q>\s*<summary class="d-faq__q" '
                       r'data-track="d-faq-(\w+)">(.*?)</summary>\s*<div class="d-faq__a" data-d-a>'
                       r'<p class="d-faq__in">(.*?)</p></div>\s*</details>', faq, re.S)
    assert [i[0] for i in items] == ["rights", "sources", "time", "languages", "api"]
    answers = {key: _text(a) for key, _q, a in items}
    for _key, q, a in items:
        assert len(_text(q).split()) <= 8 and _text(q).endswith("?")
        assert 1 <= len(re.findall(r"[.!?](?:\s|$)", _text(a))) <= 2, a
    mcp = (ROOT / "docs" / "saas" / "MCP.md").read_text(encoding="utf-8")
    contract = (ROOT / "docs" / "saas" / "CONTRACT.md").read_text(encoding="utf-8")
    terms = (WEB / "templates" / "legal" / "terms.html").read_text(encoding="utf-8")
    assert "permission to use" in terms and "A credit line on a clip is not permission" in terms
    assert "permission to use" in answers["rights"] and "not permission" in answers["rights"]
    sources = routes.landing_context(pricing=None, static=True)
    names, cap = sources["sources"], sources["max_upload"]
    assert answers["sources"].startswith(f"{names[0]}, and {len(names) - 1} other sites such as {names[1]} and")
    assert cap in answers["sources"] and settings.max_upload_mb >= 1024
    assert "Jobs usually take 2-15 minutes" in mcp and answers["time"] == "Usually 2 to 15 minutes."
    assert "English via Deepgram, Hindi via Sarvam" in contract and answers["languages"].startswith("English and Hindi.")
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    paid = [p for p in cat["plans"] if p.get("public") and p["slug"] != "free"]
    assert paid and all(p["features"]["api"] and p["features"]["mcp"] for p in paid), "on any paid plan"
    assert not next(p for p in cat["plans"] if p["slug"] == "free")["features"]["mcp"]
    assert "any paid plan" in mcp and "any paid plan" in answers["api"]
    for absent in ("<app-host>", "/api/v1", "/mcp", "ChatGPT"):
        assert absent not in answers["api"], "no placeholder address, and no client that needs a bridge"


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
