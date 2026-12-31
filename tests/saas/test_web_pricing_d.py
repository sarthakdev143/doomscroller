"""/pricing in landing direction D, one rounding rule for every price per minute, and the home page's first screen
painted before its film (2026-11-30).

What must hold:
- a price per minute is written one way everywhere (saas/billing/money.py: the minor unit, half up, two decimals):
  /pricing, the home page's "₹0.30 a minute", and the app's billing page, which prints the string the catalog sends
  rather than formatting a number itself; no page shows three decimals;
- /pricing is D's: its own sheet and D's two faces, no classic sheet, square calls to action, no yellow;
- every number on it comes from billing: each catalog price and price per minute, the charge rule, the free tier,
  the upload caps from upload_limits, each plan's limits from its features; the pack descriptions the page already
  says are left out, and nothing is badged;
- the estimator's tables are billing's own rule: for every video length and number of Shorts it offers, the larger
  term is what charge_for charges, the most Shorts is clip_ceiling's, and each amount is what the home page's scene 6
  writes for the same minutes; the page as served starts at the tables' own starting row;
- without a catalog the page shows minutes and no invented price;
- the home page (d_plus) paints its first screen itself: the still is fetched first and eagerly, the line and the way
  in sit exactly where the film's layout puts them (the same size, left and bottom), and while the film loads the
  loader counts over that screen instead of covering it; the approved page (d_plus=False) is untouched
  (test_web_redesign_d_plus.py renders it byte for byte);
- the footer's summary is two sentences, one paragraph, the single source llms.txt reads.
"""
from __future__ import annotations

import json
import re
from html import unescape
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "saas" / "web"
CSS = WEB / "static" / "css" / "pricing-d.css"
CSS_D = WEB / "static" / "css" / "redesign-d.css"
CSS_LEGAL = WEB / "static" / "css" / "legal-d.css"
JS = WEB / "static" / "js" / "pricing-d.js"
SEED = ROOT / "saas" / "billing" / "seed_catalog.json"
RUPEE = "₹"


def _seed() -> dict:
    return json.loads(SEED.read_text(encoding="utf-8"))


def _inr(monkeypatch):
    from saas.config import settings

    monkeypatch.setattr(settings, "default_currency", "INR")


def _text(html: str) -> str:
    body = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", body)).split())


def _render_pricing(monkeypatch, pricing="seed", **extra) -> str:
    from saas.templating import templates
    from saas.web import routes

    _inr(monkeypatch)
    if pricing == "seed":
        pricing = routes.normalise_catalog(_seed())
    ctx = routes.common_context("/pricing/", "https://z.pages.dev")
    ctx.update(routes.pricing_context(pricing))
    ctx.update(static_export=True, analytics={"ga4": "", "clarity": ""}, google_only=False)
    ctx.update(extra)
    return templates.env.get_template("pricing.html").render(ctx)


# ---- one rule for a price per minute --------------------------------------------------------------------------

@pytest.mark.parametrize(("minor", "credits", "currency", "shown"), [
    (9900, 250, "INR", f"{RUPEE}0.40"),      # 39.6 paise: the page used to show 0.396
    (34900, 1000, "INR", f"{RUPEE}0.35"),    # 34.9
    (149900, 5000, "INR", f"{RUPEE}0.30"),   # 29.98
    (249900, 10000, "INR", f"{RUPEE}0.25"),  # 24.99
    # under a dollar, a dollar minute is written to a hundredth of a cent: the global packs cost under a cent
    (179, 250, "USD", "$0.0072"),            # 0.716 cents, the 250-minute pack
    (2999, 5000, "USD", "$0.0060"),          # 0.5998 cents
    (125, 1000, "USD", "$0.0013"),           # 0.125 cents: half up
    (1250, 1000, "USD", "$0.0125"),          # 1.25 cents
    (150, 100, "USD", "$0.0150"),            # exactly 1.5 cents
    (9900, 1500, "USD", "$0.0660"),
    (12000, 100, "USD", "$1.20"),
    (100000, 1, "USD", "$1,000.00"),
    (500, 1, "JPY", "JPY 500"),               # a zero-decimal currency keeps whole units
])
def test_one_rounding_rule(minor, credits, currency, shown):
    from saas.billing.money import format_per_minute

    assert format_per_minute(minor, credits, currency) == shown


def test_every_page_and_the_app_write_it_the_same_way(monkeypatch, client):
    from saas.billing.money import format_per_minute
    from saas.web import redesign, routes

    _inr(monkeypatch)
    seed = _seed()
    pricing = routes.normalise_catalog(seed)
    credits = {(i["slug"]): i.get("credits") or i.get("monthly_credits") for i in seed["plans"] + seed["packs"]}
    for entry in pricing["plans"] + pricing["packs"]:
        assert re.fullmatch(rf"{RUPEE}\d+\.\d\d", entry["per_minute"]), entry
        assert entry["per_minute"] == format_per_minute(entry["amount_minor"], credits[entry["slug"]], "INR")
    # the home page's "₹0.30 a minute": the cheapest published pack, by the same rule
    cheapest = min(pricing["packs"], key=lambda p: p["per_minute_value"])
    assert redesign.d_context(routes.STATIC_DIR, lambda u: u)["per_minute"] == cheapest["per_minute"]
    # the app's billing page: the catalog sends the string, written by the same function
    catalog = client.get("/api/billing/catalog").json()
    assert catalog["packs"]
    for pack in catalog["packs"]:
        assert pack["per_minute"] == format_per_minute(pack["price"]["amount_minor"], pack["credits"],
                                                       pack["price"]["currency"])
    js = (WEB / "static" / "js" / "app-billing.js").read_text(encoding="utf-8")
    fn = js[js.index("function perMinute("):]
    fn = fn[:fn.index("\n}\n")]
    assert "pack.per_minute" in fn and "Intl.NumberFormat" not in fn and "toFixed" not in fn, \
        "the app prints the catalog's string, never rounds it its own way"


def test_no_page_shows_a_price_per_minute_to_three_decimals(monkeypatch, client):
    _inr(monkeypatch)
    for html in (_render_pricing(monkeypatch), client.get("/pricing").text, client.get("/").text):
        assert not re.search(r"[$€£₹]\s?\d+\.\d{3}", _text(html))


# ---- /pricing is D's ------------------------------------------------------------------------------------------

def test_the_page_wears_d(monkeypatch):
    html = _render_pricing(monkeypatch)
    sheets = [s.split("?")[0] for s in re.findall(r'<link rel="stylesheet" href="([^"]+)"', html)]
    assert "/static/css/pricing-d.css" in sheets
    assert "/static/css/pages.css" not in sheets and "/static/css/redesign-d.css" not in sheets
    preloads = re.findall(r'<link rel="preload" href="([^"]+)" as="font"', html)
    # theme-marketing: the merged look preloads the foundation's display face beside Inter (tokens.css Archivo)
    assert preloads == ["/static/fonts/inter-latin-wght-normal.woff2", "/static/fonts/archivo-latin-wdth-normal.woff2"]
    assert re.search(r'<body class="page-d page-pricing">', html)
    assert '<meta name="theme-color" content="#0a0a0b">' in html
    assert re.findall(r"<h1\b", html) == ["<h1"]
    css = CSS.read_text(encoding="utf-8")
    # theme-marketing: the sheet reads its colours/type through the foundation tokens (tokens.css) instead of D's
    # hard-coded hexes, so the classic-look bans only guard against stray raw old values and other faces.
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for classic in ("Plex", "Syne", "Space Grotesk", "#ffe500", "yellow", "--d-bg: #", "--d-red: #"):
        assert classic not in stripped, classic
    assert "--d-display: var(--font-sans)" in css and "--d-red: var(--accent)" in css
    hexes = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{3,8}\b", stripped)}
    assert hexes <= {"#000"}, hexes


def test_every_price_is_the_catalogs_and_nothing_is_badged(monkeypatch):
    from saas.web import routes

    _inr(monkeypatch)
    pricing = routes.normalise_catalog(_seed())
    text = _text(_render_pricing(monkeypatch))
    for p in pricing["packs"]:
        assert f"{p['name']} {p['price_label']} {p['per_minute']} a minute" in text, p["name"]
        assert p["description"] not in text, "the pack's description repeats the row; the page leaves it out"
    for p in pricing["plans"]:
        assert p["price_label"] in text and p["per_minute"] in text
        assert f"or {p['year_label']} a year" in text
    assert "They never expire." in text, "every published pack says so in the catalog"
    for badge in ("Most popular", "Best value", "Recommended", "Popular"):
        assert badge not in text


def test_the_rules_are_billings(monkeypatch):
    from saas.config import settings

    text = _text(_render_pricing(monkeypatch))
    assert settings.finished_minute_multiplier == 3
    assert "A job costs your video’s length, or three times the Shorts you take from it, whichever is more." in text
    assert "As many Shorts as you want, up to what the video holds." in text
    from saas.web import policy

    assert f"{policy.FAILED_JOB} Minutes are set aside while a job runs and taken only if it makes Shorts. " \
           f"{policy.NO_REFUNDS}" in text
    assert policy.GST in text
    assert "Your first 10 Shorts or 10 minutes of video are free." in text
    assert "once per person" in text
    assert f"Kept {settings.clip_retention_days} days" in text
    assert "18:05 counts as 19" in text and "An interview 18:05 19" in text
    assert "Episode 41, above" not in text, "the classic landing's demo is not on this page"


def test_the_plan_table_is_the_catalogs_features(monkeypatch):
    from saas.config import settings
    from saas.web import routes

    _inr(monkeypatch)
    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    pricing = routes.normalise_catalog(_seed())
    upload = routes.upload_limits(None)
    table = routes.plan_table(pricing, upload)
    rows = dict(table["rows"])
    slugs = ("free", "creator", "pro", "autopilot", "studio")
    assert [c["name"] for c in table["cols"]] == ["Free", "Creator", "Pro", "Autopilot", "Studio"]
    feats = {p["slug"]: p["features"] for p in _seed()["plans"]}
    assert rows["Longest video"] == ["10 min", "2 hours", "3 hours", "3 hours", "4 hours"]
    assert [feats[s]["max_source_minutes"] for s in slugs] == [10, 120, 180, 180, 240]
    assert rows["Jobs at once"] == [str(feats[s]["concurrency"]) for s in slugs]
    assert rows["Uploads up to"] == [upload["free"]] + [upload["paid"]] * 4
    assert rows["API and MCP"] == [False, "Yes", "Yes", "Yes", "Yes"]
    assert rows["Priority queue"] == [False, False, False, False, "Yes"], "the highest priority, Studio's"
    assert rows["Watermark"] == ["On", False, False, False, False]
    assert rows["Autopilot"] == [False, False, False, "1 channel, 3 Shorts a day", "3 channels, 3 Shorts a day each"]
    assert rows["Per minute"] == [False] + [p["per_minute"] for p in pricing["plans"]]
    text = _text(_render_pricing(monkeypatch))
    assert "Uploads up to 500 MB 2 GB 2 GB 2 GB 2 GB" in text


def test_the_autopilot_plan_is_listed_only_while_on_sale(monkeypatch):
    """SAAS_AUTOPILOT_ON_SALE (default off, saas/billing/catalog.on_sale): until the owner maps its payment link, /pricing
    lists every plan but Autopilot; Studio still says it includes Autopilot."""
    from saas.config import settings
    from saas.web import routes

    _inr(monkeypatch)
    assert settings.autopilot_on_sale is False, "off by default"
    pricing = routes.normalise_catalog(_seed())
    assert [p["slug"] for p in pricing["plans"]] == ["creator", "pro", "studio"]
    table = routes.plan_table(pricing, routes.upload_limits(None))
    assert dict(table["rows"])["Autopilot"] == [False, False, False, "3 channels, 3 Shorts a day each"]
    assert "₹999" not in _text(_render_pricing(monkeypatch)), "the Autopilot plan's price"
    monkeypatch.setattr(settings, "autopilot_on_sale", True)
    assert [p["slug"] for p in routes.normalise_catalog(_seed())["plans"]] == ["creator", "pro", "autopilot", "studio"]
    assert "₹999" in _text(_render_pricing(monkeypatch))


def test_the_estimator_is_billings_rule(monkeypatch):
    from saas.jobs.service import charge_for, clip_ceiling
    from saas.web import redesign, routes

    _inr(monkeypatch)
    pricing = routes.normalise_catalog(_seed())
    est = routes.estimate(pricing)
    cheapest = min(pricing["packs"], key=lambda p: p["per_minute_value"])
    price = {"per_credit_minor": round(cheapest["amount_minor"] / cheapest["credits"], 4), "symbol": RUPEE}
    assert est["rate"] == {"per_minute": cheapest["per_minute"], "pack": cheapest["name"],
                           "price": cheapest["price_label"]}
    for m in range(1, est["max_minutes"] + 1):
        assert est["caps"][m - 1] == clip_ceiling(m * 60)
        for k in range(1, est["caps"][m - 1] + 1):
            charged, _basis = charge_for(m * 60, k * est["short_seconds"])
            assert max(m, est["shorts"][k - 1]) == charged, (m, k)
            assert est["amounts"][charged - 1] == redesign.d_amount(charged, price), (m, k)
    # the same minutes cost the same on the home page's scene 6
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u)
    for m, _shorts, credits, amount in d["quotes"]["rows"]:
        assert est["amounts"][credits - 1] == amount, m


def test_the_page_starts_at_the_tables_starting_row(monkeypatch):
    from saas.web import routes

    _inr(monkeypatch)
    html = _render_pricing(monkeypatch)
    est = routes.estimate(routes.normalise_catalog(_seed()))
    s = est["start"]
    data = json.loads(unescape(re.search(r"data-estimate='([^']+)'", html).group(1)))
    assert data == {"caps": est["caps"], "shorts": est["shorts"], "amounts": est["amounts"]}
    assert f'id="p-minutes" type="range" min="1" max="{est["max_minutes"]}" step="1" value="{s["minutes"]}"' in html
    assert f'id="p-shorts" type="range" min="1" max="{s["cap"]}" step="1" value="{s["shorts"]}"' in html
    assert f'data-win="{s["win"]}"' in html
    assert f'<span class="pd-est__amount" data-p-amount>{s["amount"]}</span>' in html
    # the line names what the amount is a share of, so multiplying gives the number shown (a rounded rate would not)
    rate = est["rate"]
    said = re.escape(f"for {s['charged']} minutes") + r" ?" + re.escape(f", from {rate['pack']} at {rate['price']}")
    assert re.search(said, _text(html))
    assert f"{rate['per_minute']} a minute buying" not in _text(html)
    assert s["charged"] == max(s["minutes"], est["shorts"][s["shorts"] - 1])
    js = JS.read_text(encoding="utf-8")
    assert "* table" not in js and "per_credit" not in js, "the script looks rows up; it never prices"
    assert "Math.max(m, fin)" in js, "the larger term, as charge_for"


def test_without_a_catalog_it_shows_minutes_and_no_price(monkeypatch):
    html = _render_pricing(monkeypatch, pricing=None)
    text = _text(html)
    assert not re.search(r"[$€£₹]\s?\d", text), "no invented prices"
    assert "20 minutes" in text and "Prices are announced at launch." in text
    assert "data-p-amount" not in html


def test_the_live_catalog_page_renders(client, monkeypatch):
    """/pricing on the app, from the live catalog (the seeded database), in the visitor's currency."""
    from saas.config import settings

    html = client.get("/pricing").text
    assert "pd-est" in html and "pd-table" in html and "$5.99" in html and "Prices exclude tax." in html
    monkeypatch.setattr(settings, "trust_proxy", "cloudflare")
    html = client.get("/pricing", headers={"CF-IPCountry": "IN"}).text
    assert f"{RUPEE}299" in html and "Prices exclude GST." in html


def test_no_turnstile_without_a_form(monkeypatch):
    html = _render_pricing(monkeypatch, turnstile_site_key="0x4AAAA-test")
    assert "challenges.cloudflare.com/turnstile" not in html
    assert "cf-turnstile" not in html


def test_csp_clean_and_tracked(monkeypatch):
    html = _render_pricing(monkeypatch)
    body = html[html.index("<body"):]
    assert 'style="' not in body and not re.search(r"\son[a-z]+=", body)
    controls = re.findall(r"<(?:a|button|summary|select)\b[^>]*>", body)
    ranges = re.findall(r'<input\b[^>]*type="range"[^>]*>', body)
    assert len(ranges) == 2
    for tag in controls + ranges:
        assert "data-track=" in tag, tag
    assert re.search(r'<script type="module" src="/static/js/pricing-d\.js[^"]*"></script>', html)


# ---- one softly rounded call to action on every D page (owner, 2026-12-01) ---------------------------------------

def test_d_calls_to_action_share_one_shape():
    def rule(css: str, selector: str) -> str:
        m = re.search(rf"(?m)^{re.escape(selector)} \{{(.*?)\n\}}", css, flags=re.S)
        assert m, selector
        return m.group(1)

    d, legal, pricing = (p.read_text(encoding="utf-8") for p in (CSS_D, CSS_LEGAL, CSS))
    assert "--d-radius: 8px;" in d
    # theme-marketing: the merged look makes every marketing CTA a pill (--radius-pill); classic D keeps 8px
    for css in (legal, pricing):
        assert "--d-radius: var(--radius-pill);" in css
    assert "border-radius: var(--d-radius)" in rule(d, ".d-cta")
    assert "border-radius: var(--d-radius)" in rule(d, ".page-d .consent .btn")
    assert "border-radius: var(--d-radius)" in rule(legal, ".page-legal .ld-cta")
    assert "border-radius: var(--d-radius)" in rule(legal, ".page-legal .consent .btn")
    assert "border-radius: var(--d-radius)" in rule(pricing, ".page-pricing .pd-cta")
    # the header's way in reads the same on the home page and the legal pages
    assert "font: 600 13px / 1 var(--d-text)" in rule(d, ".d-cta--head")
    assert "font: 600 13px / 1 var(--d-text)" in rule(legal, ".page-legal .ld-cta")
    assert "text-transform" not in rule(legal, ".page-legal .ld-cta")


def test_estimator_output_keeps_bottom_padding_on_narrow_screens():
    # #296: at <=899.98px the output block's bottom padding was 0, flush on the card border; it matches its top (28px).
    css = CSS.read_text(encoding="utf-8")
    assert "padding: 28px clamp(20px, 3vw, 48px) 28px;" in css
    assert "padding: 28px clamp(20px, 3vw, 48px) 0;" not in css


# ---- the home page's first screen, painted first ------------------------------------------------------------------

def _home(**extra) -> str:
    import importlib.util

    from saas.templating import templates
    from saas.web import redesign, routes

    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    ctx = routes.common_context("/", "https://z.pages.dev")
    ctx.update(routes.landing_context(pricing=None, static=True))
    ctx.update(redesign.context(routes.STATIC_DIR, lambda u: u))
    ctx.update(static_export=True, analytics={"ga4": "", "clarity": ""}, google_only=False)
    ctx.update(exporter.d_extras())
    ctx.update(extra)
    return templates.env.get_template("redesign/d.html").render(ctx)


def test_the_first_screen_is_the_servers():
    html = _home()
    assert re.search(r'<body class="page-d d-first">', html)
    stills = re.findall(r'<img src="/static/media/d/desk-s(\d)\.jpg[^"]*"[^>]*>', html)
    assert stills == ["1", "2", "3"]
    imgs = re.findall(r'<img src="/static/media/d/desk-s\d\.jpg[^"]*"[^>]*>', html)
    assert 'fetchpriority="high"' in imgs[0] and 'loading="lazy"' not in imgs[0], "the first screen's still, first"
    assert all('loading="lazy"' in i and "fetchpriority" not in i for i in imgs[1:])
    # the line is the page's <h1>, in the HTML, with the way in after it
    h1 = html.index('<h1 class="d-line" id="d-line-1"')
    assert html.index('class="d-cta d-cta--hero"') > h1
    assert ".d-first .d-still img{opacity:1}" in html, "no script: the lights are up"
    approved = _home(d_plus=False)
    assert "d-first" not in approved and 'fetchpriority' not in approved


def _block(css: str, start: str) -> str:
    i = css.index(start)
    return css[i:css.index("\n}\n", i)]


def test_the_first_screen_sits_where_the_film_puts_it():
    css = CSS_D.read_text(encoding="utf-8")
    first = css[css.index("/* ---- the first screen, painted first"):css.index("/* ---- the optional screens (d_plus)")]
    assert "transition" not in first, "the fade is main.js's, on the page's clock"

    def size(block: str) -> str:
        return re.search(r"font-size: (clamp\([^)]*\))", block).group(1)

    # desktop: the film's line 1 and its way in, and the first screen's
    assert size(_block(css, 'html[data-d="film"] .d-scene--1 .d-line {')) == size(
        _block(first, "body.d-first .d-scene--1 .d-line {")) == "clamp(58px, 9vw, 164px)"
    assert "bottom: calc(10.5vh + 82px);" in _block(css, 'html[data-d="film"] .d-head ~ main .d-scene--1 .d-line {')
    assert "bottom: 10.5vh;" in _block(css, 'html[data-d="film"] .d-cta--hero {')
    assert "left: 6.4vw;" in _block(css, 'html[data-d="film"] .d-cta--hero {')
    calm = _block(first, 'html:not([data-d="film"]) body.d-first .d-scene--1 {')
    assert "padding-bottom: 10.5vh;" in calm and "padding-left: 6.4vw;" in calm
    hero = _block(css, ".d-cta--hero {")
    pad = [int(x) for x in re.search(r"padding: (\d+)px \d+px (\d+)px", hero).groups()]
    line = int(re.search(r"font: \d+ (\d+)px / 1 ", hero).group(1))
    assert "margin-top: 32px;" in _block(first, 'html:not([data-d="film"]) body.d-first .d-scene--1 .d-cta--hero {')
    assert 82 - (pad[0] + pad[1] + line) == 32, "the button is 50 px tall"
    # phones
    phone = first[first.index("@media (max-width: 700px), (orientation: portrait) and (max-width: 900px)"):]
    assert "margin-top: 26px;" in phone and "padding-bottom: 12svh;" in phone and "padding-left: 7vw;" in phone
    assert "clamp(46px, 15vw, 84px)" in phone
    assert "bottom: calc(12svh + 76px);" in css and "bottom: 12svh;" in css
    # the loader counts over the screen and never takes a click from it
    loader = _block(first, "body.d-first .d-loader {")
    assert "background: transparent;" in loader and "pointer-events: none;" in loader


def test_the_film_fades_in_behind_it():
    js_main = (WEB / "static" / "js" / "d" / "main.js").read_text(encoding="utf-8")
    story = (WEB / "static" / "js" / "d" / "story.js").read_text(encoding="utf-8")
    assert 'document.body.classList.contains("d-first")' in js_main
    assert "head: first ? manifest.beats.s1[0] : 1" in js_main, "behind the still, the frame the scroll gives at the top"
    assert "reveal(now);" in js_main and 'root.dataset.dLit = ""' in js_main
    assert "inn = this.first ? 1 : 0" in story, "line 1 is already up: no rise"


# ---- the footer's summary --------------------------------------------------------------------------------------

def test_the_summary_is_two_sentences(monkeypatch):
    from saas.templating import templates
    from saas.web import redesign, routes, seo

    tpl = templates.env.get_template("partials/seo/summary.html")
    d = redesign.d_context(routes.STATIC_DIR, lambda u: u)
    for ctx in ({"brand_name": "Zebracut"}, {"brand_name": "Zebracut", "d": d}):
        html = tpl.render(**ctx)
        assert html.count("<p") == 1, "one paragraph: llms.txt reads the first"
        text = seo.summary_text(html)
        sentences = [s for s in re.split(r"(?<=\.)\s+", text) if s]
        assert len(sentences) == 2, sentences
        for fact in ("YouTube Shorts", "Instagram Reels", "TikToks", "podcast", "stream", "link or a file",
                     "on the sentence", "speaker in frame", "every word in English", "title", "description",
                     "hashtags", "thumbnail", "suggested times to post", "Hindi"):
            assert fact in text, fact
