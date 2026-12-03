"""Landing direction D, the live page's execution pass (owner review, 2026-11-30: "lags", "the animations don't go with
the scroll ... too fast ... not sticking", "lines over the doomscroller logo", "no CTA in the hero", "₹35 still showed
20 Shorts", "the waitlist's UX").

What must hold:
- the price estimator is billing's own charge, minute by minute: every number the page can show is a row the server
  rendered from saas.web.redesign.d_quote, which agrees with saas.jobs.service.charge_for at every minute; the count is
  the most Shorts the minutes pay for (finished minutes rounded up as billing rounds them), with no cap per job (owner,
  2026-11-30), and the line under the price says more cost the multiplier's credits per extra minute; the script has
  no price arithmetic for the live page (its quote() fallback, kept for the frozen approved page, agrees with the
  server at every minute);
- one clock: every scene is a function of the scroll position the frame is given; no frame reads layout; nothing
  scrolls the page by itself (the old half-second "glide" is gone); the way in from the first screen is a cut, not a
  fly-through the whole film;
- each line of the opening stays fully readable for a screen of scroll or more, and the opening's CSS heights are the
  map's;
- the film draws off the main thread (an OffscreenCanvas in a worker, the same renderer on the main thread where there
  is none), and holds no cache of decoded frames: each is uploaded once and closed;
- a header of the stage's own black carries the name and the way in; the stage and every pinned screen start below
  it; the first screen has a primary call to action with the same target as scene 7;
- the way in stays on the page: joining turns the form into its confirmation in place, on D only.
"""
from __future__ import annotations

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
WAITLIST_JS = WEB / "static" / "js" / "waitlist.js"
RUPEE = "₹"


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _ctx(**extra):
    from saas.web import redesign, routes

    ctx = routes.common_context("/preview/d/", "https://z.pages.dev")
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(static_export=True, analytics={"ga4": "", "clarity": ""})
    ctx.update(_exporter().d_extras())
    ctx.update(extra)
    return ctx


def _render(**extra) -> str:
    from saas.templating import templates

    return templates.env.get_template("redesign/d.html").render(_ctx(**extra))


@pytest.fixture(autouse=True)
def _rupees(monkeypatch):
    """India's copy (/inr/): the rupee figures these checks were worked out in; the dollar copy runs the same rule."""
    from saas.config import settings

    monkeypatch.setattr(settings, "default_currency", "INR")


def _d():
    from saas.web import redesign

    return redesign.d_context(WEB / "static", lambda u: u)


def _js(name: str) -> str:
    return (JS_D / name).read_text(encoding="utf-8")


def _node(script: str) -> object:
    run = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True,
                         encoding="utf-8", cwd=str(ROOT))
    assert run.returncode == 0, run.stderr[-800:]
    return json.loads(run.stdout)


# ---- the price -----------------------------------------------------------------------------------------------------

def test_every_minute_of_the_estimator_is_billings_own_charge():
    from saas.jobs.service import charge_for

    d = _d()
    price, rows = d["price"], d["quotes"]["rows"]
    n, per = price["multiplier"], price["short_seconds"]
    assert "max_clips" not in price and "cap" not in d["quotes"], "no cap on Shorts per job (owner, 2026-11-30)"
    assert [r[0] for r in rows] == list(range(1, price["max_minutes"] + 1)), "every minute the slider can reach"
    prev = 0
    for row in rows:
        assert len(row) == 4, row
        m, shorts, credits, amount = row
        assert credits == charge_for(m * 60, shorts * per)[0], m
        assert shorts * per <= max(m * 60, per), (m, "Shorts never overlap: never more of them than the video holds")
        if m >= n:
            assert credits == m, (m, "a normal job pays its source minutes, never a credit more")
            assert charge_for(m * 60, (shorts + 1) * per)[0] > m, (m, "the most Shorts the minutes pay for")
        assert amount == f"{RUPEE}{credits * price['per_credit_minor'] / 100:,.2f}", m
        assert shorts >= prev, (m, "the count never falls as the video gets longer")
        prev = shorts
    # the case the owner saw: the old rule (floor(minutes x 60 / 90)) said 13 Shorts and 21 credits for 20 minutes
    assert rows[19][:4] == [20, 12, 20, f"{RUPEE}6.00"]
    # no cap: the count keeps rising with the video (it stopped at 20 from 30 minutes before)
    assert rows[-1] == [120, 80, 120, f"{RUPEE}{120 * price['per_credit_minor'] / 100:,.2f}"]
    assert rows[59][1] > rows[29][1], "past 30 minutes the count still rises"


def test_the_line_under_the_price_says_more_shorts_are_one_rule_away():
    from saas.web import redesign

    d = _d()
    price = d["price"]
    extra = price["multiplier"] * price["per_credit_minor"] / 100
    assert d["more"] == f"Or as many as the video holds: each extra minute of Shorts adds {RUPEE}{extra:,.2f}."
    assert d["more"].endswith(f"{RUPEE}0.90."), "3 x the cheapest pack's price per minute"
    assert redesign.d_more({**price, "multiplier": 0}) == "Or as many as the video holds, at the same price."
    page = _render(launch_mode="waitlist", google_only=False)
    assert f'<p class="d-price__more">{d["more"]}</p>' in page
    assert "the most from one video" not in page and "data-d-cap" not in page


def test_the_live_page_reads_the_servers_table_and_starts_where_both_numbers_move():
    page = _render(launch_mode="waitlist", google_only=False)
    d = _d()
    box = re.search(r"<div class=\"d-price\"[^>]*data-quotes='([^']+)'", page)
    assert box, "the live page carries the table"
    assert json.loads(box.group(1)) == json.loads(json.dumps(d["quotes"]))
    start = d["start"]
    row = d["quotes"]["rows"][start["minutes"] - 1]
    assert f'value="{start["minutes"]}"' in page and f"<span data-d-shorts>{row[1]}</span>" in page
    js = _js("scenes.js")
    price_fn = js[js.index("  price() {"):js.index("  times() {")]
    assert "this.quotes.rows.find" in price_fn and "capped" not in price_fn
    assert "aria-valuetext" in price_fn, "a screen reader hears the price and the count, not just the minutes"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_approved_pages_fallback_agrees_with_the_server_at_every_minute():
    d = _d()
    url = (JS_D / "scenes.js").as_uri()
    got = _node(f"""const {{ quote }} = await import({json.dumps(url)});
        const p = {json.dumps(d["price"])}; const out = [];
        for (let m = 1; m <= p.max_minutes; m++) {{ const q = quote(m, p); out.push([m, q.shorts, q.credits]); }}
        console.log(JSON.stringify(out));""")
    assert got == [r[:3] for r in d["quotes"]["rows"]]


# ---- one clock ------------------------------------------------------------------------------------------------------

def _body(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start) + len(start))]


def test_no_frame_reads_layout():
    """Every per-frame function only reads the scroll position it is given; layout is measured on layout changes."""
    reads = re.compile(r"getBoundingClientRect|offset(?:Top|Left|Width|Height)|client(?:Width|Height)|scrollHeight|"
                       r"getComputedStyle|window\.scrollY")
    frames = [
        (_js("scenes.js"), "  update(y, now, dt) {", "  /** Reduced motion"),
        (_js("story.js"), "  update(y, now, dt) {", "  /** Write a property only"),
        (_js("plus.js"), "  tickPack(now, y, dt) {", "  // ---- six questions"),
        (_js("plus.js"), "  tickFaq(now, y, dt) {", "  // ---- shared with scenes.js"),
        (_js("plus.js"), "  tick(now, y, dt) {", "  /** Reduced motion"),
        (_js("main.js"), "  const frame = (now) => {", "  // the cut:"),
    ]
    for text, start, end in frames:
        body = _body(text, start, end)
        found = reads.search(body)
        assert not found, (start, found and found.group(0))


def test_nothing_scrolls_the_page_by_itself():
    for name in ("scenes.js", "plus.js", "story.js", "stage.js", "film.js", "join.js"):
        text = _js(name)
        assert "scrollTo" not in text and "scrollBy" not in text and "scrollIntoView" not in text, name
        assert "settle(" not in text and "glide" not in text.replace("glides", ""), name
    main = _js("main.js")
    assert main.count("scrollTo(") == 1 and "window.scrollTo(0, 0);" in main, "only the reset at load"
    scroll = _js("scroll.js")
    # the smooth scroll moves the page only toward a target a wheel or a key set, and follows anything else
    assert scroll.count("window.scrollTo(") == 2  # tick (toward the hand's target) and jump (the way in's cut)
    assert "if (!this.moving) {" in scroll and "this.moving = false;" in scroll


def test_the_way_in_is_a_cut_not_a_fly_through():
    main = _js("main.js")
    ctas = _body(main, "function bindCtas(", "async function boot()")
    assert 'a.getAttribute("href") !== "#join"' in ctas, "live links go where they say"
    assert "scroller.jump(scenes.joinTop)" in ctas and "join.focus()" in ctas
    assert "smooth" not in ctas


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_each_line_of_the_opening_holds_a_screen_or_more():
    film = json.loads((WEB / "static" / "media" / "d" / "film.json").read_text(encoding="utf-8"))
    url = (JS_D / "story.js").as_uri()
    got = _node(f"""const s = await import({json.dumps(url)});
        console.log(JSON.stringify({{ map: s.storyMap({json.dumps(film["beats"])}), lines: s.LINE_WINDOWS }}));""")
    m = got["map"]
    units = m[-1][0]
    assert [u for u, _f in m] == sorted(u for u, _f in m) and [f for _u, f in m] == sorted(f for _u, f in m)
    for n, (_i0, i1, o0, _o1) in got["lines"].items():
        held = (units if o0 is None else o0) - (0 if i1 is None else i1)
        assert held >= 1.0, (n, held, "a line is fully readable for a screen of scroll or more")
    # each rest of the film gets a screen or more
    rests = {(film["beats"][k][0], film["beats"][k][1]) for k in ("s1", "s2", "s3")}
    for (u0, f0), (u1, f1) in zip(m, m[1:]):
        if (f0, f1) in rests:
            assert u1 - u0 >= 1.0, (f0, f1)
    css = CSS_D.read_text(encoding="utf-8")
    heights = [int(re.search(rf'html\[data-d="film"\] \.d-scene--{k} \{{ height: (\d+)vh; \}}', css).group(1))
               for k in (1, 2, 3)]
    assert sum(heights) == round((units + 1) * 100), "the opening's height is its map plus the screen it ends on"


# ---- the film, off the main thread ----------------------------------------------------------------------------------

def test_the_film_draws_in_a_worker_and_holds_no_decoded_frames():
    stage = _js("stage.js")
    assert "transferControlToOffscreen()" in stage and 'new Worker(WORKER_URL, { type: "module" })' in stage
    assert "this.startLocal()" in stage, "the same renderer on the main thread where there is no OffscreenCanvas"
    worker = _js("film-worker.js")
    assert 'import { FilmEngine } from "./film.js";' in worker
    film = _js("film.js")
    assert "this.upload(f, bmp);\n        bmp.close?.();" in film, "a decoded frame is uploaded once, then closed"
    assert re.search(r"this\.capacity = 1[0-6];", film), "a small ring of GPU textures"
    assert "this.decoding.size >= 2" in film, "two decodes at a time"
    # nothing per frame posts more than a handful of numbers
    assert "if (key === this.sentKey) return false;" in stage


# ---- the header and the way in ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode,google,href", [("waitlist", False, "#join"), ("live", True, "/auth/google/start?next=/app"),
                                              ("live", False, "/signup")])
def test_a_header_and_a_call_to_action_in_the_first_screen(mode, google, href):
    page = _render(launch_mode=mode, google_only=google)
    head = re.search(r'<header class="d-head" data-d-header>(.*?)</header>', page, re.S)
    assert head, "the header"
    assert '<p class="d-corner d-corner--tl d-brand">' in head.group(1)
    label = "Join the waitlist" if mode == "waitlist" else "Start free"
    assert f'<a class="d-cta d-cta--head" href="{href}" data-d-cta data-track="d-head-cta">{label}</a>' in head.group(1)
    main = page[page.index("<main"):page.index("</main>")]
    scene1 = re.search(r'<section class="d-scene d-scene--1"[^>]*>(.*?)</section>', main, re.S).group(1)
    assert (f'<a class="d-cta d-cta--hero" href="{href}" data-d-cta data-track="d-hero-cta"><span>{label}</span>'
            in scene1), "the first screen's primary call to action"
    assert scene1.index("</h1>") < scene1.index("d-cta--hero"), "under its line"
    join = main[main.index('id="join"'):]
    if href == "#join":
        assert 'id="wl-end"' in join
    else:
        assert f'href="{href}' in join.replace("&amp;", "&"), "the same target as scene 7"


def test_the_stage_and_the_pins_start_below_the_header():
    css = CSS_D.read_text(encoding="utf-8")
    # set by a sibling selector (the header comes right before <main>), so browsers without :has() get it too
    assert re.search(r"\.d-head ~ main \{\s*--d-head: 60px;", css) and ":has(.d-head)" not in css
    assert re.search(r"\.d-head \{[^}]*height: 60px;", css), "the bar's own height, not the variable"
    assert re.search(r'html\[data-d="film"\] \.d-stage \{\s*top: var\(--d-head\);', css)
    assert re.search(r'html\[data-d="film"\] \.d-pinned \.d-pin \{\s*top: var\(--d-head\);', css)
    # a slim translucent bar (owner, 2026-12-01), not the old 84px band of solid black
    assert re.search(r"\.d-head \{[^}]*background: rgba\(7, 7, 10, 0\.72\);[^}]*backdrop-filter: blur", css)
    assert re.search(r"\.d-head \{[^}]*z-index: 62;", css), "above the loader (60) and every scene"


# ---- the way in, in place -------------------------------------------------------------------------------------------

def test_joining_shows_its_result_in_place_on_d_only():
    page = _render(launch_mode="waitlist", google_only=False, turnstile_site_key="1x00000000000000000000AA")
    join = page[page.index('id="join"'):page.index("</main>")]
    assert re.search(r'<form class="waitlist" id="wl-end"[^>]* data-waitlist-inline ', join)
    assert 'data-theme="dark"' in join, "Turnstile drawn for the dark stage"
    assert 'enterkeyhint="go"' in join and 'autocapitalize="off"' in join
    assert re.search(r'<div class="d-joined" data-d-joined hidden>', join)
    assert "Every person who joins with your link moves you up." in join, "the thanks page's own words"
    js = WAITLIST_JS.read_text(encoding="utf-8")
    inline = js[js.index('if (form.hasAttribute("data-waitlist-inline"))'):]
    assert inline.index('emit(form, "waitlist:joined"') < inline.index("return;") < inline.index("location.assign")
    # every other page keeps its form and its thanks page byte for byte
    from saas.templating import templates

    other = templates.env.from_string(
        '{% from "partials/waitlist_form.html" import waitlist_form with context %}{{ waitlist_form("end") }}'
    ).render(_ctx(turnstile_site_key="1x00000000000000000000AA"))
    assert "data-waitlist-inline" not in other and 'data-theme="light"' in other and "enterkeyhint" not in other
