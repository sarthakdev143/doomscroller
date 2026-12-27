"""The signed-in product and sign-in pages (saas.web.app_pages).

Pages are shells that fetch their data from the JSON API, so these tests check what the server owns:
who may see a page, what it renders, the hooks and fields the browser code and other agents rely on,
and that none of it leaks into the static export.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

AUTH_PAGES = ["/login", "/signup", "/verify-email", "/forgot", "/reset/sometoken"]
APP_PAGES = {
    "/app": "dashboard", "/app/new": "new", "/app/jobs/job_abc": "dashboard", "/app/clips": "clips",
    "/app/brand": "brand", "/app/billing": "billing", "/app/settings": "settings", "/app/developers": "developers",
}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.missing_track: list[str] = []
        self.inline_scripts = 0
        self.style_attrs = 0
        self.current_nav: list[str] = []
        self.names: list[str] = []
        self.scripts: list[str] = []
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = True
        if "style" in a:
            self.style_attrs += 1
        if tag in ("a", "button", "summary", "select") and not a.get("data-track"):
            self.missing_track.append(f"<{tag}> {a}")
        if tag in ("section", "article") and not a.get("data-track-section"):
            self.missing_track.append(f"<{tag}> {a}")
        if tag == "script":
            if a.get("src"):
                self.scripts.append(a["src"])
            else:
                self.inline_scripts += 1
        if tag == "a" and a.get("aria-current") == "page":
            self.current_nav.append(a.get("href", ""))
        if tag in ("input", "textarea", "select") and a.get("name"):
            self.names.append(a["name"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def parse(html: str) -> Page:
    p = Page()
    p.feed(html)
    return p


@pytest.fixture()
def signed_in(saas_db):
    """A TestClient whose requests are made as a real user row, through the auth dependency the pages use."""
    from fastapi.testclient import TestClient

    from saas.auth.deps import optional_user, require_user
    from saas.common import utcnow
    from saas.main import create_app
    from saas.models.core import User

    user = User(email="asha@example.com", email_canonical="asha@example.com", name="Asha Rao",
                referral_code="refasha01", email_verified_at=utcnow())
    saas_db.add(user)
    saas_db.commit()
    app = create_app()
    app.dependency_overrides[require_user] = lambda: user
    app.dependency_overrides[optional_user] = lambda: user
    with TestClient(app) as c:
        c.user = user
        yield c


# ---- sign-in pages ----------------------------------------------------------------------------------

@pytest.mark.parametrize("path", AUTH_PAGES)
def test_auth_pages_render_clean(client, path):
    r = client.get(path, headers={"Accept": "text/html"})
    assert r.status_code == 200, r.text[:300]
    page = parse(r.text)
    assert page.title.strip()
    assert not page.missing_track, page.missing_track[:3]
    assert page.inline_scripts == 0 and page.style_attrs == 0
    assert any("/static/js/auth.js" in s for s in page.scripts)
    assert '<meta name="robots" content="noindex">' in r.text
    for leak in ("{{", "{%", "Undefined"):
        assert leak not in r.text


@pytest.mark.parametrize("path,form", [("/login", "login"), ("/signup", "signup"), ("/forgot", "forgot")])
def test_identity_forms_carry_the_risk_fields(client, path, form):
    page = parse(client.get(path).text)
    for name in ("fp", "ts", "website"):
        assert name in page.names, (path, name)


def test_login_handles_mfa_token_next_and_notices(client):
    html = client.get("/login?mfa=tok123&next=/app/billing&verified=1").text
    assert 'data-mfa-token="tok123"' in html and 'data-next="/app/billing"' in html
    assert "Email confirmed" in html
    hostile = client.get("/login?next=//evil.example/steal").text
    assert 'data-next="/app"' in hostile, "an off-site next is replaced by the dashboard"
    assert "data-mfa-form" in html and 'name="code"' in html


def test_unknown_login_error_renders_a_distinct_generic_page(client):
    """#18: an unknown ?error= code must not be mislabelled as a Google failure."""
    r = client.get("/login?error=bogus_code_xyz")
    assert r.status_code == 200
    assert 'data-auth-error="generic_failed"' in r.text
    assert "Something went wrong between us and Google" not in r.text
    assert 'href="/"' in r.text and 'href="mailto:' in r.text
    assert "bogus_code_xyz" not in r.text


def test_known_login_error_still_renders_its_own_page(client):
    r = client.get("/login?error=google_failed")
    assert r.status_code == 200 and 'data-auth-error="google_failed"' in r.text


def test_google_button_only_when_configured(client, monkeypatch):
    assert "/auth/google/start" not in client.get("/login").text
    from saas.auth import google

    monkeypatch.setattr(google, "enabled", lambda: True)
    assert "/auth/google/start" in client.get("/login").text


def test_signup_has_no_invite_field(client):
    html = client.get("/signup?invite=ABC123").text
    assert 'name="invite"' not in html and "invite-only" not in html.lower()


def test_signup_never_claims_a_session(client):
    html = client.get("/signup").text
    assert "Check your inbox" in html  # the post-submit state; the API never signs a new account in


def test_new_page_caption_copy_matches_the_language_registry(signed_in):
    """#268: /app/new names the registry's word-timed languages (English and Hindi) and the real rest count."""
    from app.clipper import languages

    word = [lang.name for lang in languages.LANGUAGES if lang.captions == "word"]
    others = len(languages.LANGUAGES) - len(word)
    page = signed_in.get("/app/new").text
    assert word == ["English", "Hindi"] and others == 42
    assert f"Word by word in {' and '.join(word)}; hook and summary lines in {others} more" in page
    assert "hook and summary lines in 43 more" not in page


def test_verify_email_invalid_status(client):
    assert "didn’t work" in client.get("/verify-email?status=invalid").text


# ---- the app ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", list(APP_PAGES))
def test_app_pages_need_a_session(client, path):
    r = client.get(path, follow_redirects=False, headers={"Accept": "text/html"})
    assert r.status_code == 303
    assert r.headers["location"].startswith("/login?next=")


@pytest.mark.parametrize("path,nav", list(APP_PAGES.items()))
def test_app_pages_render_for_a_signed_in_user(signed_in, path, nav):
    r = signed_in.get(path)
    assert r.status_code == 200, r.text[:300]
    page = parse(r.text)
    assert page.title.strip()
    assert not page.missing_track, page.missing_track[:3]
    assert page.inline_scripts == 0 and page.style_attrs == 0
    assert "asha@example.com" in r.text
    expected = {"dashboard": "/app", "new": "/app/new"}.get(nav, f"/app/{nav}")
    assert expected in page.current_nav, (path, page.current_nav)
    assert '<meta name="robots" content="noindex, nofollow">' in r.text
    assert len(page.scripts) and all("/ts/fp.js" in s or "/static/js/" in s for s in page.scripts)
    assert 'data-free-minutes="10"' in r.text and 'data-free-shorts="10"' in r.text


def test_signed_in_visitors_skip_login_and_signup(signed_in):
    assert signed_in.get("/login?next=/app/clips", follow_redirects=False).headers["location"] == "/app/clips"
    assert signed_in.get("/signup", follow_redirects=False).headers["location"] == "/app"


def test_unverified_users_see_the_confirm_banner(signed_in, saas_db):
    signed_in.user.email_verified_at = None
    saas_db.commit()
    assert "data-verify-banner" in signed_in.get("/app").text
    signed_in.user.email_verified_at = __import__("saas.common", fromlist=["utcnow"]).utcnow()
    saas_db.commit()
    assert "data-verify-banner" not in signed_in.get("/app").text


def test_job_page_escapes_the_id(signed_in):
    html = signed_in.get('/app/jobs/"><script>alert(1)</script>').text
    assert "<script>alert(1)</script>" not in html


def test_billing_status_notices(signed_in):
    assert "Payment received" in signed_in.get("/app/billing?status=paid").text
    assert "didn’t go through" in signed_in.get("/app/billing?status=failed").text
    assert "Payment received" not in signed_in.get("/app/billing?status=bogus").text
    # #127: an unmatched payment id gets its own notice pointing at support, never a forever "pending"
    unmatched = signed_in.get("/app/billing?status=unmatched").text
    assert "match that payment" in unmatched and "with your payment id" in unmatched
    assert 'data-track="billing-unmatched-support"' in unmatched and 'href="mailto:' in unmatched
    assert "match that payment" not in signed_in.get("/app/billing?status=bogus").text


def test_billing_page_offers_past_due_support(signed_in):
    """#123: the plan line can ask for help, and the page carries the support mailto it reveals."""
    html = signed_in.get("/app/billing").text
    assert "data-bill-help hidden" in html
    assert 'data-track="billing-pay-support"' in html and 'href="mailto:' in html


def test_developers_page_points_at_this_deployment(signed_in):
    from saas.config import settings

    html = signed_in.get("/app/developers").text
    assert f"{settings.public_url.rstrip('/')}/mcp" in html
    assert "dsk_live_YOUR_KEY" in html and "claude mcp add --transport http" in html


def test_developers_page_offers_key_expiry_and_names_secrets(signed_in):
    """#124 and #131: pick an expiry on create, show an Expires column, and name the secret being shown."""
    html = signed_in.get("/app/developers").text
    select = html[html.index('name="expires_in_days"'):]
    select = select[:select.index("</select>")]
    assert 'data-track="dev-key-expiry"' in select
    for value, label in (("", "Never"), ("30", "In 30 days"), ("90", "In 90 days"), ("365", "In 1 year")):
        assert f'<option value="{value}">{label}</option>' in select
    assert '<th scope="col">Expires</th>' in html and 'colspan="6"' in html
    assert "data-key-new-title" in html and "data-hook-new-title" in html


def test_developers_script_covers_expiry_expired_keys_and_rotation():
    root = Path(__file__).resolve().parents[2]
    js = (root / "saas" / "web" / "static" / "js" / "app-developers.js").read_text(encoding="utf-8")
    # create sends the chosen expiry, and omits it for "Never"
    assert "if (days) body.expires_in_days = Number(days);" in js
    # expired keys are shown expired (not as live) and get no rotate button; the server's flag wins when present
    assert "Date.parse(k.expires_at) <= Date.now()" in js
    assert "typeof k.expired" in js
    assert "`Expired ${dateTime(k.expires_at)}`" in js
    assert "if (!expired) {" in js
    # rotate confirms first, posts to the rotate endpoint and labels the one-time secret with the key name
    assert "Rotate the key" in js and "/api/keys/${encodeURIComponent(k.id)}/rotate" in js
    assert 'showKeySecret(res.key, res.name || k.name, "rotated")' in js
    assert 'action === "rotated"' in js and "rotated. The old key stops working now" in js
    # webhook signing secrets name the endpoint and whether they were created or rotated
    assert 'showSecret(res.secret, h.url, "rotated")' in js
    assert 'showSecret(res.secret, res.endpoint?.url || url, "created")' in js
    assert "Signing secret for ${url} rotated." in js and "Signing secret for ${url} created." in js


def test_settings_delete_copy_matches_privacy_retention(signed_in):
    """#132: the delete copy says what the privacy policy says is kept after deletion."""
    root = Path(__file__).resolve().parents[2]
    privacy = (root / "saas" / "web" / "templates" / "legal" / "privacy.html").read_text(encoding="utf-8")
    settings = signed_in.get("/app/settings").text
    for text, where in ((privacy, "privacy"), (settings, "settings")):
        flat = " ".join(text.split())
        assert "payment records as tax law requires" in flat, where
        assert "one-way hash of your email" in flat, where
    assert "Deleting can’t be undone." in settings


def test_settings_delete_confirms_in_page_before_redirecting(signed_in):
    """#192: deletion shows a branded confirmation with the #132 retention copy, then leaves for / (no dead ?deleted=1)."""
    root = Path(__file__).resolve().parents[2]
    js = (root / "saas" / "web" / "static" / "js" / "app-settings.js").read_text(encoding="utf-8")
    html = signed_in.get("/app/settings").text
    assert "data-deleted-notice hidden" in html
    flat = " ".join(html.split())
    assert "Account deleted." in flat
    assert "payment records as tax law requires" in flat and "one-way hash of your email" in flat
    assert 'data-track="settings-deleted-home"' in html
    assert 'href="/signup"' in html and 'data-track="settings-deleted-signup"' in html
    assert "?deleted=1" not in js and "location.assign" not in js
    assert "data-deleted-notice" in js and "$(\"[data-track-section='app-settings']\").hidden = true" in js
    assert 'notice.hidden = false' in js


def test_billing_page_has_the_bmc_portal_slot(signed_in):
    """#191: the BMC cancel message and portal link have a hidden slot the billing script reveals."""
    html = signed_in.get("/app/billing").text
    assert "data-bill-portal hidden" in html
    assert "data-bill-portal-message" in html and "data-bill-portal-link" in html
    assert 'data-track="billing-cancel-portal"' in html
    assert 'target="_blank"' in html and 'rel="noopener"' in html


def test_new_job_page_offers_every_contract_option(signed_in):
    names = set(parse(signed_in.get("/app/new").text).names)
    for option in ("clips", "max_clip_seconds", "language", "layout", "captions", "broll", "memes", "sfx", "music",
                   "logo", "custom_memes"):
        assert option in names, option


def test_every_app_script_and_stylesheet_exists(signed_in, client):
    seen = set()
    for path in list(APP_PAGES) + AUTH_PAGES:
        html = (signed_in if path.startswith("/app") else client).get(path).text
        seen.update(re.findall(r'(?:src|href)="(/static/[^"?]+)', html))
    for url in sorted(seen):
        assert signed_in.get(url).status_code == 200, url


# ---- the D theme (app.css) ------------------------------------------------------------------------------

def _hex_tokens(css: str) -> dict:
    root = css[css.index(":root {"):]
    root = root[:root.index("\n}")]
    return dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})\b", root))


def _contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        rgb = [int(h.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        rgb = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]

    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_app_theme_meets_wcag_aa():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    tok = _hex_tokens(css)
    for fg in ("ink", "ink-2", "ink-3", "error", "cap"):
        for bg in ("bg", "bg-1", "bg-2", "bg-3"):
            assert _contrast(tok[fg], tok[bg]) >= 4.5, (fg, bg, round(_contrast(tok[fg], tok[bg]), 2))
    assert _contrast(tok["bg"], tok["ink"]) >= 4.5  # light ink chips with stage-coloured text
    assert _contrast(tok["accent-ink"], tok["accent"]) >= 4.5  # primary orange pill: dark warm ink on orange
    assert _contrast("#111111", tok["cap"]) >= 4.5  # the tick on a download's caption-yellow sweep
    # Non-text: field borders, the live red, the accent and the focus ring need 3:1 against the stage.
    assert _contrast(tok["field"], tok["bg"]) >= 3.0
    assert _contrast(tok["red"], tok["bg"]) >= 3.0
    assert _contrast(tok["accent"], tok["bg"]) >= 3.0
    assert _contrast(tok["focus"], tok["bg"]) >= 3.0


def test_site_sheets_quiet_ink_meets_wcag_aa():
    """Every marketing sheet draws its quietest small text (prices' fine print, the footer's copyright) in the quiet
    ink over the stage; at 0.42 or 0.5 it fell under 4.5:1 (mobile pass, 2026-12-03). theme-marketing: the D/E
    sheets now read --ink-3 from tokens.css instead of their own warm rgba, so both are checked: the classic sheets'
    raw alpha and the shared token pair the rethemed sheets use."""
    from pathlib import Path

    css_dir = Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "css"
    seen = 0
    for sheet in sorted(css_dir.glob("*.css")):
        for alpha in re.findall(r"ink-3:\s*rgba\(237, 230, 217, ([0-9.]+)\)", sheet.read_text(encoding="utf-8")):
            a = float(alpha)
            mixed = "#" + "".join(f"{round(c * a + s * (1 - a)):02x}" for c, s in zip((237, 230, 217), (7, 7, 10)))
            assert _contrast(mixed, "#07070a") >= 4.5, (sheet.name, alpha, round(_contrast(mixed, "#07070a"), 2))
            seen += 1
    assert seen >= 1  # classic redesign-d.css keeps D's warm alpha
    tokens = _hex_tokens((css_dir / "tokens.css").read_text(encoding="utf-8"))
    assert _contrast(tokens["ink-3"], tokens["bg"]) >= 4.5, "the shared quiet ink on the stage"
    rethemed = [n for n in ("redesign-e.css", "pricing-d.css", "content-d.css", "legal-d.css")
                if "var(--ink-3)" in (css_dir / n).read_text(encoding="utf-8")]
    assert len(rethemed) == 4, rethemed


def test_phone_layout_guards():
    """The mobile pass (2026-12-03, 360-768 px): the clip glow dimmed the job page's header below 800 px, the stepper's
    box drew round every character count, and compact controls were under a finger's 44px."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    below_800 = css[css.index("@media (max-width: 799px) {\n  .cut {"):]
    media = _rule(below_800[:below_800.index("\n}")], ".cut__media")
    assert "position: relative" in media and "top: auto" in media  # the sticky offset would push it down
    assert not re.search(r"\n\.count(:focus-within)? \{", css[css.index("/* a count: the number"):]), "stepper only"
    assert "width: max(100%, 44px)" in css and "height: max(100%, 44px)" in css
    assert "min-height: 44px" in _rule(css, "  .seg label,\n  .check")


def test_app_and_sign_in_pages_load_only_the_app_sheet(signed_in, client):
    for path in ["/app", "/app/new", "/app/billing"]:
        html = signed_in.get(path).text
        assert "/static/css/app.css" in html and "/static/css/tokens.css" not in html, path
        assert "/static/css/components.css" not in html and 'content="#07070a"' in html, path
    html = client.get("/login").text
    assert "/static/css/app.css" in html and "/static/css/tokens.css" not in html
    # Owner, 2026-11-29: no footage credit or "used with permission" line anywhere.
    assert "Footage:" not in html and "used with permission" not in html


def test_sign_in_is_the_home_pages_plain_look(client):
    """The owner, 2026-12-01: the sign-in pages match the home page (direction E): the stage, one line and Google's
    button, with none of D's film behind them."""
    from pathlib import Path

    html = client.get("/login").text
    assert "<video" not in html and "<img src=\"/static/media/" not in html and "data-film" not in html
    assert "NASA" not in html and "Footage:" not in html and "used with permission" not in html
    static = Path(__file__).resolve().parents[2] / "saas" / "web" / "static"
    assert not (static / "media" / "app").exists() and not (static / "js" / "app-film.js").exists()
    css = (static / "css" / "app.css").read_text(encoding="utf-8")
    assert "auth__film" not in css and "text-shadow" not in css[css.index(".auth__main h1"):][:300]


def _rule(css: str, selector: str) -> str:
    """The body of the first rule whose selector list ends with `selector` (exactly)."""
    m = re.search(r"(?:^|\n)\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, selector
    return m.group(1)


def test_new_job_layout_guards(signed_in):
    """The owner, 2026-12-02 (/app/new at ~1068 px, Studio plan): three columns squeezed the form, format tiles and
    words spilled, the language select cut "Auto-detect", the slider was a stub, the stepper looked live under
    "As many as possible", the cost range wrapped, the bar cut the email, the preview's fan poked out of its box."""
    from pathlib import Path

    html = signed_in.get("/app/new").text
    side = html[html.index('class="nj__side"'):]
    assert side.index("data-preview ") < side.index("data-summary"), "preview and cost share one side column"
    assert "class=\"look\"" not in html
    js = (Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "js" / "app-new.js").read_text(encoding="utf-8")
    assert 'querySelector("div[data-preview]")' in js  # the language <option>s carry data-preview too, earlier
    css = (Path(__file__).resolve().parents[2] / "saas" / "web" / "static" / "css" / "app.css").read_text(encoding="utf-8")
    assert "minmax(0, 1fr) minmax(16rem, 20rem)" in _rule(css, ".nj")
    assert "minmax(min(100%, 18rem), 1fr)" in _rule(css, ".options")  # two columns only when each fits its control
    assert "max-width: 26rem" in _rule(css, ".options .select")
    assert "repeat(4, minmax(0, 1fr))" in _rule(css, ".formats") and "overflow-wrap: anywhere" in _rule(css, ".format")
    assert "width: min(100%, calc(34px * var(--ar)))" in _rule(css, ".format__frame")
    assert "minmax(8rem, 1fr) auto" in _rule(css, ".range-row")
    assert "display: none" in _rule(css, '.count[data-off="true"]')
    assert "10cqi" in _rule(css, ".summary__cost") and "container-type: inline-size" in _rule(css, ".summary")
    assert "margin: calc(var(--fan) * 6) calc(var(--fan) * 6) 0 0" in _rule(css, ".look__preview .preview")
    assert "var(--fan)" in _rule(css, ".preview__stack i.is-on")
    assert re.search(r"@media \(min-width: 1000px\) and \(max-width: 1439px\) \{\s*\.bar__email \{\s*display: none", css)
    assert "overflow-wrap: anywhere" in _rule(css, ".notice")  # .hint, .error-text, .notice: a pasted link wraps
    assert "outline: 2px solid var(--focus)" in _rule(css, ":focus-visible")  # the marketing site's orange ring
    # one toggle style: the option rows, the caption-language chips and the job page's format/language switch
    assert "border-radius: var(--radius-2)" in _rule(css, ".seg label,\n.langs__opt,\n.formats-switch__opt")
    assert not re.search(r"\}\s*\n\.(langs__opt|formats-switch__opt) \{", css), "no second chip style"


def test_dashboard_first_run_field_posts_to_the_new_job_page(signed_in):
    html = signed_in.get("/app").text
    assert 'action="/app/new" method="get"' in html and 'name="url"' in html


def test_new_job_page_takes_several_links(signed_in):
    html = signed_in.get("/app/new").text
    assert 'name="urls"' in html and "data-batch-check" in html and 'id="tab-batch"' in html
    assert "data-upload-digits" in html and 'data-side="t"' in html
