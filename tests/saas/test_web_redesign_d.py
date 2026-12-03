"""Landing direction D (templates/redesign/d.html, static/js/d/, static/css/redesign-d.css), exported only as a
preview: the film (loader, scenes 1-3) and scenes 4-7 (the product's Shorts, their titles and times, the price, the
way in).

What must hold:
- it is a noindex preview that never reaches the live site, the sitemap or a default export;
- the brand comes from config: no literal in the page, its styles or scripts;
- every line of copy is real DOM text, one line per scene, and the film canvas is decorative;
- the loader is the one the owner asked for: a progressbar counting from 000 in fixed digit cells, a 1 px frame of
  four sides, and labels in two corners only;
- a calm version exists: reduced motion and no WebGL 2 get stills from the film, and a page whose script never runs
  is not stuck behind the loader;
- CSP-clean: no inline scripts, handlers or style attributes; nothing loaded from a CDN; only relative imports, and
  no vendored library at all (the opening needs none);
- no yellow in the palette, and the red is the recording red;
- the film's committed cut data agrees with the kept clips, and its media (once shipped) fits the budget and its
  manifest's hashes;
- scenes 4-7 and the two kept extras (tests/saas/test_web_redesign_d_plus.py): one line each; the Shorts are the
  approved files with their pipeline titles and credits; the price,
  the charge rule, the free tier and the posting windows come from the catalog, config and the schedule rules, never
  from the page; the way in follows landing.html (waitlist form, else Google's button, else Start free);
- the media is published only with the previews or with D as the home page (test_web_landing_switch.py), and D does
  not download the base template's fonts;
- the footage's words (credits, still descriptions) come from the media manifests, so these tests hold for any footage.
"""
from __future__ import annotations

import colorsys
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "saas" / "web"
JS_D = WEB / "static" / "js" / "d"
CSS_D = WEB / "static" / "css" / "redesign-d.css"
TEMPLATE = WEB / "templates" / "redesign" / "d.html"
MEDIA = WEB / "static" / "media" / "d"
FILM = ROOT / "scripts" / "landing_film" / "film.json"
EDL = ROOT / "scripts" / "showcase" / "edit_decision_list.json"
LINES = ("Long video in.", "We find the moments worth posting.", "Cut on the sentence.")
SEED = ROOT / "saas" / "billing" / "seed_catalog.json"
SHORTS_CFG = ROOT / "scripts" / "landing_film" / "shorts.json"


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = tmp_path_factory.mktemp("preview-d") / "public"
    _exporter().export(out, brand="Zebracut", public_url="https://z.pages.dev", support_email="hi@zebracut.test",
                       turnstile="1x00000000000000000000AA", previews=True)
    return out


@pytest.fixture(scope="module")
def html(site):
    return (site / "preview" / "d" / "index.html").read_text(encoding="utf-8")


def _text(html: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


# ---- the page --------------------------------------------------------------------------------------------------

def test_a_noindex_preview_that_stays_out_of_the_live_site(site, html, tmp_path):
    assert '<meta name="robots" content="noindex, nofollow">' in html
    assert '<body class="page-d d-first">' in html, "D, with its first screen painted before the film (d_plus)"
    for marker in ("{{", "{%", "{#", "Undefined"):
        assert marker not in html, marker
    assert "/preview/" not in (site / "sitemap.xml").read_text(encoding="utf-8")
    plain = tmp_path / "plain"
    _exporter().export(plain, brand="Zebracut", public_url="https://z.pages.dev")
    assert not (plain / "preview").exists()
    assert ("redesign/d.html", "preview/d/index.html", "/preview/d/") in _exporter().PREVIEWS


def test_the_brand_comes_from_config(html):
    assert "Zebracut" in html and "doomscroller" not in html.lower()
    for f in [TEMPLATE, CSS_D, *JS_D.glob("*.js")]:
        assert "doomscroller" not in f.read_text(encoding="utf-8").lower(), f.name
    # the brand is a corner label, and nowhere in the copy: the logo's mark (decorative, no name in it), then the
    # name from config
    corner = re.search(r'<p class="d-corner d-corner--tl d-brand">(<svg [^>]*>.*?</svg>)<span>Zebracut</span></p>', html)
    assert corner, "the brand corner: the mark, then the configured name"
    assert 'aria-hidden="true"' in corner.group(1) and "Zebracut" not in corner.group(1)
    assert "#e8352c" in corner.group(1), "the blade is the recording red"


def _per_minute() -> str:
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    credits = {k["slug"]: k["credits"] for k in cat["packs"] if k["published"]}
    per = min(pr["amount_minor"] / credits[pr["item_slug"]] for pr in cat["prices"]
              if pr["item_kind"] == "pack" and pr["item_slug"] in credits and pr["currency"] == "USD")
    return f"${per / 100:.4f}"  # the root copy is in dollars, to a hundredth of a cent


def test_one_line_of_real_text_per_scene(html):
    sections = re.findall(r'<section class="d-scene[^"]*"[^>]*>(.*?)</section>', html, re.S)
    lines = LINES + ("Every word, captioned.", "Ready to post.", "Everything you need to post.",
                     f"{_per_minute()} a minute.", "Before you ask.", "Join the waitlist.")
    assert len(sections) == 9, "the film's three scenes, scenes 4-7 and the two kept extras"
    for line, sec in zip(lines, sections):
        headings = re.findall(r"<h([12])[^>]*>(.*?)</h\1>", sec, re.S)
        assert len(headings) == 1, sec[:300]
        assert _text(headings[0][1]) == line
        assert len(line.split()) <= 8
    for line, sec in zip(LINES, sections):
        headings = re.findall(r"<h([12])[^>]*>(.*?)</h\1>", sec, re.S)
        assert len(headings) == 1, sec
        assert _text(headings[0][1]) == line
        assert not re.search(r"<p[\s>]", sec), "no paragraph in a scene: one line per screen"
        assert len(line.split()) <= 8
    assert html.count("<h1") == 1 and "Long video in.</span></h1>" in html
    text = _text(html)
    for line in LINES:
        assert line in text
    # nothing else on the screen: no nav, no transcript, no timecode; the only form is the way in, the only other
    # control the price's one range
    main = html[html.index("<main"):html.index("</main>")]
    assert "<nav" not in main
    assert main.count("<form") == 1 and main.index("<form") > main.index('data-track-section="join"')
    assert len(re.findall(r'<input[^>]*type="range"', main)) == 1
    film = main[:main.index('class="d-after"')]
    assert "<input" not in film and "<form" not in film and "<button" not in film
    assert not re.search(r"\b\d{1,2}:\d{2}(\.\d)?\b", _text(main)), "no timecodes"


def test_every_section_and_control_is_tracked(html):
    for track in ("open", "moments", "cut", "captioned", "ready", "price", "join"):
        assert f'data-track-section="{track}"' in html, track
    for track in ("d-footer-privacy", "d-footer-terms", "d-footer-refunds", "d-footer-cookies", "d-sound",
                  "d-price-minutes", "waitlist-submit-end", "d-join-privacy"):
        assert f'data-track="{track}"' in html, track
    for tag in re.findall(r"<(?:a|button)\b[^>]*>", html[html.index("<body"):]):
        assert "data-track=" in tag, tag


def test_the_loader(html):
    # the brand corner is the header's on the live page (d_plus), right after the loader on the approved one
    loader = re.search(r'<div class="d-loader"[^>]*>(.*?)</div>\s*(?:<p class="d-corner d-corner--tl|\{#|<div class="d-stage")',
                       html, re.S)
    assert loader, "the loader"
    assert re.search(r'<header class="d-head"[^>]*>\s*<p class="d-corner d-corner--tl d-brand">', html), "the corner, in the header"
    tag = re.search(r'<div class="d-loader"[^>]*>', html).group(0)
    for attr in ('role="progressbar"', 'aria-valuemin="0"', 'aria-valuemax="100"', 'aria-valuenow="0"',
                 'aria-label="Loading footage"'):
        assert attr in tag, attr
    body = loader.group(1)
    assert body.count("<span data-d-digit>0</span>") == 3, "000 in three fixed cells"
    assert all(f'data-side="{s}"' in body for s in "trbl"), "a frame of four sides"
    corners = re.findall(r'class="d-corner d-corner--(\w+)', html)
    assert sorted(corners) == ["br", "tl"], "labels in two corners only"
    assert "Loading footage</p>" in body
    css = CSS_D.read_text(encoding="utf-8")
    assert re.search(r"\.d-loader__count span\s*\{[^}]*width:\s*0\.\d+em", css), "fixed-width digit cells"
    for side, axis in (("t", "X"), ("r", "Y"), ("b", "X"), ("l", "Y")):
        assert re.search(rf'\[data-side="{side}"\][^}}]*transform: scale{axis}\(0\)', css), side
    loader_js = (JS_D / "loader.js").read_text(encoding="utf-8")
    assert "padStart(3, \"0\")" in loader_js and "this.el.hidden = true" in loader_js, "counts 000-100, ends in a cut"
    assert "opacity" not in loader_js and "transition" not in loader_js, "a cut, not a fade"


def test_d_downloads_only_its_own_fonts(site, html):
    head = html[:html.index("</head>")]
    assert "inter-latin-wght-normal.woff2" in head
    assert "archivo" not in head and "ibm-plex-mono" not in head
    landing = (site / "index.html").read_text(encoding="utf-8")
    assert "archivo-latin-wdth-normal.woff2" in landing, "every other page keeps the base template's preloads"


def test_media_is_preview_only(site, tmp_path):
    plain = tmp_path / "plain"
    _exporter().export(plain, brand="Zebracut", public_url="https://z.pages.dev")
    assert not (plain / "static" / "media" / "d").exists(), "the classic site never carries D's film or Shorts"
    if (MEDIA / "film.json").is_file():
        assert (site / "static" / "media" / "d" / "film.json").is_file()


def _words():
    return _exporter().d_media()[0]


def test_credits_sit_with_the_footage(html):
    import html as htmllib

    words = _words()
    film = html[html.index("data-d-story"):html.index('class="d-after"')]
    credit = re.search(r'<p class="d-credit"[^>]*>(.*?)</p>', film, re.S)
    if not words["credit"]:
        # Owner, 2026-11-29: no "used with permission" line on the page; a footage without a credit shows none.
        assert credit is None and "used with permission" not in html
        assert 'class="d-hero__credit"' not in html and 'class="d-card__credit"' not in html
        return
    assert credit, "the film's credit is part of the film's own block"
    assert _text(htmllib.unescape(credit.group(1))) == _text(htmllib.unescape(str(words["credit"]))), "the manifest's"
    if words["credit"] is _exporter().NASA_FILM["credit"]:
        for name in ("NASA ScienceCasts", "Event Horizon Telescope Collaboration (CC BY 4.0)", "NRAO/AUI/NSF",
                     "MPIfR/ESO/APEX/A. Weiss et al.", "NASA/CXC/CfA/R. Kraft et al.", "R. van der Marel (STScI)"):
            assert name in _text(credit.group(1)), name
    foot = html[html.index('<footer class="d-foot"'):]
    assert _text(htmllib.unescape(str(words["credit"])))[:24] not in _text(foot), "the footer is legal links only"
    if (MEDIA / "shorts.json").is_file():
        import html as htmllib

        page = htmllib.unescape(html)
        for short in json.loads(SHORTS_CFG.read_text(encoding="utf-8"))["shorts"]:
            assert short["credit"] in page, short["id"]
            assert short["title"] in page, short["id"]


def test_the_loader_counts_real_bytes():
    """The renderer (in its worker) fetches the critical pack with byte progress and posts it; the loader counts it."""
    main = (JS_D / "main.js").read_text(encoding="utf-8")
    film = (JS_D / "film.js").read_text(encoding="utf-8")
    stage = (JS_D / "stage.js").read_text(encoding="utf-8")
    frames = (JS_D / "frames.js").read_text(encoding="utf-8")
    assert "loader.set(n / critical)" in main and "stage.bytes.total" in main
    assert "store.packBytes(0)" in film and 't: "progress", pack: 0, bytes: n' in film
    assert 'case "progress":' in stage and "this.onProgress?.(m.bytes, m.total)" in stage
    assert "getReader()" in frames and "onBytes?.(got)" in frames


def test_there_is_a_calm_version(html):
    css = CSS_D.read_text(encoding="utf-8")
    main = (JS_D / "main.js").read_text(encoding="utf-8")
    assert html.count('<picture class="d-still">') == 3
    for n in (1, 2, 3):
        assert f"/static/media/d/desk-s{n}.jpg" in html and f"/static/media/d/phone-s{n}.jpg" in html
    alts = re.findall(r'<picture class="d-still">\s*<source[^>]*>\s*<img [^>]*alt="([^"]*)"', html)
    assert len(alts) == 3
    for alt in alts:
        assert len(alt) > 30, "stills carry real descriptions"
    # a Short's poster is a decorative image under its video; the video itself is what is labelled
    for tag in re.findall(r'<img class="d-poster"[^>]*>', html):
        assert 'alt=""' in tag and 'loading="lazy"' in tag
    for tag in re.findall(r"<video[^>]*>", html):
        assert re.search(r'aria-label="[^"]{12,}"', tag) and "muted" in tag and "playsinline" in tag
    assert 'matchMedia("(prefers-reduced-motion: reduce)")' in main and 'getContext("webgl2")' in main
    assert re.search(r"@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.d-loader\s*\{\s*display: none", css)
    # no script: no loader, the stills, and the first screen's still lit (d_plus paints it dimmed for the film)
    assert "<noscript><style>.d-loader{display:none}.d-still{display:block}.d-first .d-still img{opacity:1}</style></noscript>" \
        in html
    assert "html:not([data-d]) .d-loader" in css and "@keyframes d-giveup" in css, "never stuck behind the loader"
    # the film layout only switches on once the script says so
    assert not re.search(r"^\.d-stage\s*\{[^}]*display:\s*block", css, re.M)
    assert 'html[data-d="film"] .d-stage' in css
    stage = re.search(r'<div class="d-stage"[^>]*>', html).group(0)
    assert 'aria-hidden="true"' in stage


def test_csp_clean_and_vendored_only(html):
    scripts = re.findall(r"<script\b([^>]*)>", html)
    assert scripts and all('src="' in s for s in scripts), "no inline scripts"
    srcs = re.findall(r'<script[^>]*\bsrc="([^"]+)"', html)
    assert all(s.startswith("/static/") or s.startswith("https://challenges.cloudflare.com/") for s in srcs), srcs
    assert "/static/js/d/main.js?v=" in html
    main = html[html.index("<body"):]
    assert 'style="' not in main, "no style attributes: positions live in CSS"
    assert not re.search(r"\son[a-z]+=", main), "no inline handlers"
    assert "importmap" not in html
    for f in JS_D.glob("*.js"):
        text = f.read_text(encoding="utf-8")
        for spec in re.findall(r"""(?:\bfrom\s*|\bimport\s*\(\s*)["']([^"']+)["']""", text):
            assert spec.startswith("./"), (f.name, spec)
        assert "vendor/" not in text, "the opening uses no vendored library"
        assert not re.search(r"https?://", text), (f.name, "no absolute URLs")
        assert "eval(" not in text and "new Function" not in text


def test_imports_are_versioned_on_export(site):
    d = site / "static" / "js" / "d"
    main = (d / "main.js").read_text(encoding="utf-8")
    for target in ("./loader.js", "./stage.js", "./story.js", "./scenes.js", "./scroll.js", "./join.js"):
        assert re.search(re.escape(target) + r"\?v=[0-9a-f]{10}", main), target
    # the worker's script is versioned too, or a changed worker would sit behind the immutable cache
    stage = (d / "stage.js").read_text(encoding="utf-8")
    assert re.search(r'new URL\("\./film-worker\.js\?v=[0-9a-f]{10}", import\.meta\.url\)', stage)
    assert re.search(r"\./film\.js\?v=[0-9a-f]{10}", stage)
    for f in ("film-worker.js", "film.js"):
        text = (d / f).read_text(encoding="utf-8")
        assert re.search(r"\./(?:film|frames)\.js\?v=[0-9a-f]{10}", text), f


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_every_script_parses():
    files = sorted(JS_D.glob("*.js"))
    assert {f.name for f in files} == {"main.js", "frames.js", "film.js", "film-worker.js", "stage.js", "scroll.js",
                                       "loader.js", "story.js", "scenes.js", "plus.js", "join.js"}
    for f in files:
        # as modules: a plain --check can let a module's own errors through (a name declared twice, say)
        run = subprocess.run(["node", "--input-type=module", "--check"], input=f.read_text(encoding="utf-8"),
                             capture_output=True, text=True, encoding="utf-8")
        assert run.returncode == 0, (f.name, run.stderr[-400:])


def test_fonts_are_self_hosted_and_licensed():
    css = CSS_D.read_text(encoding="utf-8")
    for font, licence in (("inter-latin-wght-normal.woff2", "Inter-OFL.txt"),):
        assert f'url("/static/fonts/{font}")' in css
        assert (WEB / "static" / "fonts" / font).is_file()
        assert "SIL Open Font License" in (WEB / "static" / "fonts" / "licenses" / licence).read_text(encoding="utf-8")
    for banned in ("Archivo", "Syne", "Space Grotesk", "Gloock", "Hanken", "IBM Plex"):
        assert banned not in css, banned


def test_no_yellow_and_one_red():
    css = CSS_D.read_text(encoding="utf-8")
    colours = re.findall(r"#([0-9a-fA-F]{6})\b", css) + [
        "%02x%02x%02x" % tuple(int(x) for x in m) for m in re.findall(r"rgba?\((\d+),\s*(\d+),\s*(\d+)", css)]
    for c in colours:
        r, g, b = (int(c[i:i + 2], 16) / 255 for i in (0, 2, 4))
        h, light, sat = colorsys.rgb_to_hls(r, g, b)
        assert not (40 / 360 <= h <= 70 / 360 and sat > 0.45 and light > 0.3), f"yellow #{c}"
    assert "var(--accent" not in css, "none of the site's yellow tokens"
    assert "--d-red: #e8352c" in css


# ---- the film's inputs and media -------------------------------------------------------------------------------

def test_price_rule_and_schedule_come_from_the_product(html):
    from saas.config import settings
    from saas.jobs import schedule
    from saas.web import redesign

    price = json.loads(re.search(r"data-price='([^']+)'", html).group(1))
    cat = json.loads(SEED.read_text(encoding="utf-8"))
    assert f"{_per_minute()} a minute." in html
    assert price["multiplier"] == settings.finished_minute_multiplier
    assert "max_clips" not in price, "no cap on Shorts per job (owner, 2026-11-30)"
    assert not any("max_clips" in pl["features"] for pl in cat["plans"]), "plans differ by credits and price"
    free = next(pl for pl in cat["plans"] if pl["slug"] == "free")["features"]
    assert (f"Your first {free['free_grant_shorts']} Shorts or {free['free_grant_minutes']} minutes of video are "
            "free.") in html
    # the server's example and scenes.js run the same rule on the same numbers
    from saas.jobs.service import charge_for

    for minutes, credits in ((1, 3), (10, 10), (30, 30), (120, 120)):
        q = redesign.d_quote(minutes, price)
        assert q["credits"] == credits
        assert q["credits"] == charge_for(minutes * 60, q["shorts"] * price["short_seconds"])[0], "billing's own rule"
    js = (JS_D / "scenes.js").read_text(encoding="utf-8")
    assert "Math.max(minutes, n * Math.ceil((shorts * per) / 60))" in js
    assert not re.search(r"\b(29\.98|0\.30|149900|5000)\b", js), "no price typed into the script"
    found = re.search(r"data-schedule='([^']+)'", html)
    if found:
        rules = json.loads(found.group(1))
        assert rules["weekday"] == schedule.RULES["youtube_shorts"]["weekday"]
        assert rules["weekend"] == schedule.RULES["youtube_shorts"]["weekend"]


def test_the_way_in_follows_landing():
    """Waitlist mode: the form. Live with Google-only sign-in: Google's own button. Otherwise: Start free."""
    from saas.templating import templates
    from saas.web import redesign, routes

    env = templates.env
    for mode, google, want in (("waitlist", False, 'id="wl-end"'), ("live", True, 'class="gsi-btn"'),
                               ("live", False, 'href="/signup" data-track="d-join-signup"')):
        ctx = routes.common_context("/preview/d/", "https://z.pages.dev")
        ctx.update(routes.landing_context(pricing=None, static=True))
        ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
        ctx.update(launch_mode=mode, google_only=google, static_export=True, analytics={"ga4": "", "clarity": ""})
        page = env.get_template("redesign/d.html").render(ctx)
        assert want in page, (mode, google)
        if google:
            assert 'href="/auth/google/start?next=/app"' in page and "light-1x.png" in page
            assert "<form" not in page


def test_the_cut_data_matches_the_kept_clips():
    film = json.loads(FILM.read_text(encoding="utf-8"))
    edl = json.loads(EDL.read_text(encoding="utf-8"))["sources"][film["source_id"]]
    assert abs(film["duration"] - edl["expected_duration"]) < 0.05
    bounds = [b[0] for b in film["bounds"]]
    assert bounds == sorted(bounds) and len(bounds) == len(film["sentences"]) - 1
    cuts = [b[0] for b in film["bounds"] if b[1]]
    assert cuts == [c for clip in film["clips"] for c in (clip["start"], clip["end"])]
    assert [c["id"] for c in film["clips"]] == ["clip_01_20_50", "clip_02_64_85"], "the two kept clips only"
    for (s0, e0, _t0), (s1, _e1, _t1), at in zip(film["sentences"], film["sentences"][1:], bounds):
        # every bound sits in the gap between two sentences (Whisper's word times are coarse by a few tenths:
        # "Myth 1." | "All black holes" touch at 21.52 in the transcript, the silence is 21.61-21.89)
        assert e0 - 0.4 <= at <= s1 + 0.4, (at, e0, s1)
    for clip in film["clips"]:
        assert clip["start"] <= clip["face"][0] < clip["face"][1] <= clip["end"]


def _manifest():
    path = MEDIA / "film.json"
    if not path.is_file():
        pytest.skip("the film's media is not committed yet (the preview workflow takes it from a render run)")
    return json.loads(path.read_text(encoding="utf-8"))


def test_shipped_media_matches_its_manifest_and_budget():
    m = _manifest()
    files = [p for p in MEDIA.iterdir() if p.is_file()]
    assert len(files) <= 30, "a few packs and the Shorts, not hundreds of files"
    for name, cam in m["cams"].items():
        assert len(cam["frames"]) == m["frames"]
        for pack in cam["packs"] + [cam["light"]] + cam["stills"]:
            data = (MEDIA / pack["file"]).read_bytes()
            assert hashlib.sha256(data).hexdigest()[:10] == pack["v"], pack["file"]
        critical = cam["packs"][0]["bytes"]
        frames = sum(p["bytes"] for p in cam["packs"])
        assert critical <= 2.5e6, (name, critical)
        assert frames <= 6.0e6, (name, frames)
        assert cam["light"]["bytes"] <= 0.6e6, name
        assert sum(s["bytes"] for s in cam["stills"]) <= 0.6e6, name
        for pack_i, off, length in cam["frames"]:
            assert off + length <= cam["packs"][pack_i]["bytes"]
    shorts_file = MEDIA / "shorts.json"
    if shorts_file.is_file():
        shorts = json.loads(shorts_file.read_text(encoding="utf-8"))
        approved = {s["id"]: s for s in json.loads(SHORTS_CFG.read_text(encoding="utf-8"))["shorts"]}
        for s in shorts["shorts"]:
            for f, v in ((s["file"], s["v"]), (s["poster"], s["poster_v"])):
                assert hashlib.sha256((MEDIA / f).read_bytes()).hexdigest()[:10] == v, f
        # the film's Shorts come from the landing-film config; the Hindi ones (E's hero and proof) were cut locally
        # through the showcase scripts (docs/saas/landing-d-sources.md)
        film_shorts = [s for s in shorts["shorts"] if s["language"] != "hi"]
        for s in film_shorts:
            assert s["title"] == approved[s["id"]]["title"] and s.get("credit") == approved[s["id"]].get("credit")
        hindi = [s for s in shorts["shorts"] if s["language"] == "hi"]
        assert hindi and sum(s["bytes"] for s in hindi) <= 4.5e6
        shorts_bytes = sum(s["bytes"] for s in film_shorts)
        assert shorts_bytes <= 5.2e6
        for name, cam in m["cams"].items():  # what one visitor downloads: one camera's film and the Shorts
            total = sum(p["bytes"] for p in cam["packs"]) + cam["light"]["bytes"] + shorts_bytes
            assert total <= 12e6, (name, total)


def test_stills_in_the_page_resolve_when_media_ships(html):
    _manifest()
    for n in (1, 2, 3):
        assert re.search(rf'/static/media/d/desk-s{n}\.jpg\?v=[0-9a-f]{{10}}', html), n
    assert re.search(r'data-d-film="/static/media/d/film\.json\?v=[0-9a-f]{10}"', html)
