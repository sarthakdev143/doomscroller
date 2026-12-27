"""The legal pages in landing direction D's look (templates/legal/_layout.html, static/css/legal-d.css).

What must hold:
- the frame never touches the words: each page's legal block, rendered on its own with the page's context, is exactly
  the inner HTML of .legal__body in the rendered page;
- the words are the owner's approved short policies (docs/saas/policies-draft.md, 2026-11-30), with every value that
  config owns (brand, contact address, operator, country, free tier, retention, session length) drawn from config, and
  the cookie table naming what the code really sets;
- D's two faces are preloaded and the classic ones are not, and nothing on the page asks for a classic face;
- legal-d.css carries no yellow (the classic accent): its colours are D's stage, ink and one red;
- the header has the brand lockup home and one call to action that follows the launch mode;
- the rail is never a scroll box of its own: no overflow or max-height on it, and it is sticky only where a window is
  tall enough to show all of it;
- the rail lists the four pages, the one you are reading marked aria-current, and the contents twice (the rail, and
  folded under the title on a phone) where a page has them, every entry pointing at an element that exists.
"""
from __future__ import annotations

import hashlib
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "saas" / "web"
LEGAL_TEMPLATES = WEB / "templates" / "legal"
CSS = WEB / "static" / "css" / "legal-d.css"
SLUGS = ("privacy", "terms", "refunds", "cookies")
WITH_CONTENTS = ("privacy", "terms", "refunds")  # the cookie page is one table and two lines: no contents


def _ctx(slug: str) -> dict:
    from saas.web import routes

    ctx = routes.common_context(f"/{slug}", "https://example.test")
    ctx.update(routes.legal_context(slug))
    return ctx


def _render(slug: str) -> str:
    from saas.templating import templates

    return templates.env.get_template(f"legal/{slug}.html").render(_ctx(slug))


def _block_source(slug: str, name: str) -> str:
    source = (LEGAL_TEMPLATES / f"{slug}.html").read_text(encoding="utf-8")
    found = re.findall(r"{%\s*block " + name + r"\s*%}(.*?){%\s*endblock\s*%}", source, re.S)
    assert len(found) == 1, (slug, name)
    return found[0]


def _block_alone(slug: str, name: str) -> str:
    from saas.templating import templates

    return templates.env.from_string(_block_source(slug, name)).render(_ctx(slug))


def _text(html: str) -> str:
    """Visible words, one space between them (tags gone, entities as the browser shows them)."""
    import html as htmllib

    words = " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", html)).split())
    return re.sub(r" ([.,;:?])", r"\1", words)  # a link or a button ends where the sentence goes on


def _inner(html: str, cls: str) -> str:
    """The inner HTML of the first <div> whose class list holds `cls`, balanced on nested divs."""
    m = re.search(r'<div class="(?:[^"]*\s)?' + re.escape(cls) + r'(?:\s[^"]*)?">', html)
    assert m, cls
    depth, start = 1, m.end()
    for tag in re.finditer(r"<div\b|</div>", html[start:]):
        depth += 1 if tag.group(0) == "<div" else -1
        if depth == 0:
            return html[start:start + tag.start()]
    raise AssertionError(f"unbalanced <div> after .{cls}")


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self.preloads: list[str] = []
        self.stylesheets: list[str] = []
        self.ids: list[str] = []
        self.body_class = ""
        self.theme_color = ""
        self._where: list[str] = []
        self._a: dict | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if "id" in a:
            self.ids.append(a["id"])
        if tag == "body":
            self.body_class = a.get("class", "")
        if tag == "meta" and a.get("name") == "theme-color":
            self.theme_color = a.get("content", "")
        if tag == "link" and a.get("rel") == "preload":
            self.preloads.append(a["href"])
        if tag == "link" and a.get("rel") == "stylesheet":
            self.stylesheets.append(a["href"])
        if tag in ("header", "aside", "details", "footer", "nav", "ul") and a.get("class"):
            self._where.append(a["class"])
        elif tag in ("header", "aside", "details", "footer", "nav", "ul"):
            self._where.append("")
        if tag == "a":
            self._a = {**a, "in": " ".join(self._where), "text": ""}
            self.links.append(self._a)

    def handle_endtag(self, tag):
        if tag in ("header", "aside", "details", "footer", "nav", "ul") and self._where:
            self._where.pop()
        if tag == "a":
            self._a = None

    def handle_data(self, data):
        if self._a is not None:
            self._a["text"] += data


def _parse(html: str) -> _Page:
    page = _Page()
    page.feed(html)
    return page


def _rules(css: str) -> list[tuple[str, str]]:
    """(selector, declarations) for every innermost rule, inside @media blocks too."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return [(sel.strip(), body) for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)]


def _rule_map(css: str) -> dict[str, str]:
    """selector -> every declaration written for it (a selector repeated in a media query adds to it)."""
    merged: dict[str, str] = {}
    for sel, body in _rules(css):
        merged[sel] = merged.get(sel, "") + body
    return merged


# ---- the words -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", SLUGS)
def test_the_frame_never_touches_the_policy_text(slug):
    """Whatever the layout does around .legal__body, its inside is exactly the page's legal block rendered on its own
    with the same context."""
    page = _render(slug)
    body = _inner(page, "legal__body").strip()
    alone = _block_alone(slug, "legal").strip()
    assert body == alone, f"{slug}: the layout altered the policy text"
    assert len(body) > 800
    assert page.count('class="legal__body"') == 1
    # the digest the owner's review can compare against (printed with -s; never pinned, the wording is theirs)
    print(slug, hashlib.sha256(body.encode("utf-8")).hexdigest())


# The approved draft, sentence by sentence where a value comes from config: rendered with a made-up brand, address,
# operator and country, so a literal left in a template (the draft's own name, address or brand) cannot pass.
APPROVED = {
    "refunds": [  # the owner, 2026-12-01: no money refunds, ever
        "Purchases are final and never refunded. That holds for every reason: unused credits, a failed job, an "
        "account you delete, one we ban or close, or if we shut Zebracut down. Credits you buy stay until you use "
        "them: packs never expire, and on a monthly plan unused credits roll over up to your plan’s limit.",
        "A failed or cancelled job uses no credits. A job sets its credits aside when it starts and takes them only if it makes "
        "Shorts. If it fails, or you cancel it before it finishes, they all go back to your balance by themselves.",
        "A clip came out wrong? If a finished clip isn’t usable (say the captions drift from the voice), email us "
        "the job ID and we’ll take a look. When it’s on our side, we put the credits back.",
        "Billing mistakes are corrected. Charged twice, or the wrong amount? Email us and we’ll put it right.",
        "Monthly plans can be cancelled any time. You keep the month you paid for, and you won’t be charged "
        "again.",
        "If a payment is reversed through your bank, the credits it bought come off your balance.",
        "How to reach us: email help@zebracut.test from your account’s address, with the payment reference from "
        "your billing page.",
        "This doesn’t affect any rights the law gives you where you live.",
    ],
    "terms": [
        "These terms are between you and Asha Rao, who runs Zebracut from Freedonia. Using Zebracut means you agree "
        "to them, along with the privacy and refund policies.",
        "Your account. One account per person.",
        "Your videos. Only send videos you own or have the rights to edit and publish.",
        "Fair use. Don’t use Zebracut for illegal content,",
        "Payments go through Buy Me a Coffee in India and Dodo Payments everywhere else.",  # 2026-12-04
        "A failed or cancelled job uses no credits. Purchases are final and never refunded. See the refund policy.",
        "Prices don’t include GST or other taxes, which are added where they apply.",
        "Free tier. Your first {free_shorts} Shorts or {free_minutes} minutes of video are free, whichever comes "
        "first, once per person.",
        "Copyright. If you think something made with Zebracut uses your work, email help@zebracut.test with what you "
        "own and where you saw it.",
        "The fine print. Zebracut is software and can make mistakes. Your consumer rights where you live always "
        "apply.",
    ],
    "privacy": [
        "Zebracut is run by Asha Rao in Freedonia. Questions about your data: help@zebracut.test.",
        "Your card details stay with Buy Me a Coffee in India and Dodo Payments everywhere else.",
        "We don’t sell your data or use it for ads.",
        "Who helps us run Zebracut",
        "Some of them are outside Freedonia, mostly in the US, so your data may be processed there.",
        "Clips and uploads: {retention_days} days after they’re made.",
        "You can change your analytics choice any time with Cookie settings. Zebracut isn’t for children.",
        "If this policy changes in a way that matters, we’ll update the date at the top and email account holders "
        "first.",
    ],
    "cookies": [
        "We use a few small stores in your browser. Analytics cookies are only set after you press Accept.",
        "sid Zebracut Keeps you signed in {session_days} days",
        "csrf Zebracut Protects your forms 1 year",
        "No advertising cookies. Change your choice any time with Cookie settings, or clear cookies in your browser.",
    ],
}


@pytest.mark.parametrize("slug", SLUGS)
def test_the_approved_wording_with_values_from_config(slug, monkeypatch):
    from saas.config import settings
    from saas.templating import templates
    from saas.web import routes

    monkeypatch.setitem(templates.env.globals, "brand_name", "Zebracut")
    monkeypatch.setitem(templates.env.globals, "support_email", "help@zebracut.test")
    monkeypatch.setattr(settings, "operator_name", "Asha Rao")
    monkeypatch.setattr(settings, "operator_country", "Freedonia")
    words = _text(_inner(_render(slug), "legal__body"))
    values = {"free_shorts": routes.FREE_SHORTS, "free_minutes": routes.FREE_MINUTES,
              "retention_days": settings.clip_retention_days, "session_days": settings.session_days}
    for sentence in APPROVED[slug]:
        assert sentence.format(**values) in words, (slug, sentence)
    source = re.sub(r"{#.*?#}", "", (LEGAL_TEMPLATES / f"{slug}.html").read_text(encoding="utf-8"), flags=re.S)
    for literal in ("proton.me", "Parulekar", "India", " 30 days", "10 Shorts", "10 minutes of"):
        assert literal not in source, f"{slug}: {literal!r} belongs to config, not the template"


def test_what_the_platforms_require_of_the_policies():
    """YouTube's developer policies III.A (the Terms link and agreement; the privacy policy says we use YouTube API
    Services, links Google's privacy policy and security settings), Google's User Data Policy (Limited Use) and Meta's
    Platform Terms (how to ask for deletion): docs/saas/platform-approvals.md lists each."""
    privacy, terms = _render("privacy"), _render("terms")
    words = _text(_inner(privacy, "legal__body"))
    assert "uses YouTube API Services" in words and "Limited Use requirements" in words
    for url in ("http://www.google.com/policies/privacy", "https://security.google.com/settings/security/permissions",
                "https://developers.google.com/terms/api-services-user-data-policy", "https://www.youtube.com/t/terms"):
        assert f'href="{url}"' in privacy, url
    assert 'id="connected"' in privacy and 'id="delete-connected"' in privacy and "press Disconnect" in words
    assert "you agree to be bound by the YouTube Terms of Service" in _text(_inner(terms, "legal__body"))
    assert 'href="https://www.youtube.com/t/terms"' in terms


def test_the_cookie_table_names_what_the_code_sets():
    """The draft's table, held to the code: every cookie the app sets in the owner's set-up and every key the site's
    scripts keep in the browser is listed, with the lifetime the code gives it."""
    from saas.auth import google, sessions
    from saas.config import settings
    from saas.security import middleware

    rows = {}
    for row in re.findall(r"<tr>(.*?)</tr>", _block_alone("cookies", "legal"), re.S):
        cells = re.findall(r"<td>(.*?)</td>", row, re.S)
        if cells:
            for name in re.findall(r"<code>([^<]+)</code>", cells[0]):
                rows[name] = _text(cells[-1])
    scripts = [f.read_text(encoding="utf-8") for f in (WEB / "static" / "js").rglob("*.js")]
    consts = {}  # a key's name is exported from one module and used from another
    for code in scripts:
        consts.update(re.findall(r'const (\w+_KEY|KEY) = "([^"]+)"', code))
    stored = set()
    for code in scripts:
        for arg in re.findall(r"(?:localStorage|sessionStorage)\.setItem\(([^,]+),", code):
            arg = arg.strip()
            if arg in consts:
                stored.add(consts[arg])
            elif arg[0] in "\"'":
                stored.add(arg.strip("\"'"))
            elif arg.startswith("`"):
                stored.add(arg.strip("`").split("${")[0] + "*")
    assert {"ds_consent", "ds_ref", "ds_landing", "ds:frame:*"} <= stored, stored
    for name in stored | {sessions.COOKIE, middleware.CSRF_COOKIE, google.STATE_COOKIE}:
        assert name in rows, f"{name} is set by the code but missing from the cookie table"
    assert rows[sessions.COOKIE] == f"{settings.session_days} days"
    assert "Max-Age=31536000" in (ROOT / "saas" / "security" / "middleware.py").read_text(encoding="utf-8")
    assert rows[middleware.CSRF_COOKIE] == "1 year"
    assert "max_age=600" in (ROOT / "saas" / "auth" / "routes.py").read_text(encoding="utf-8")
    assert rows[google.STATE_COOKIE] == "10 minutes"
    from saas.publish import service as publish

    assert rows[publish.STATE_COOKIE] == f"{int(publish.STATE_TTL.total_seconds()) // 60} minutes"


def test_links_into_the_pages_land_on_something():
    """The consent banner's Privacy link (base.html) and the Cookie settings fallback (site.js) name anchors."""
    base = (WEB / "templates" / "base.html").read_text(encoding="utf-8")
    site_js = (WEB / "static" / "js" / "site.js").read_text(encoding="utf-8")
    targets = re.findall(r'href="/(privacy|terms|refunds|cookies)#([\w-]+)"', base)
    targets += re.findall(r'"/(privacy|terms|refunds|cookies)#([\w-]+)"', site_js)
    assert ("privacy", "analytics") in targets and ("cookies", "choices") in targets
    for slug, anchor in targets:
        assert f'id="{anchor}"' in _block_alone(slug, "legal"), f"/{slug}#{anchor}"


def test_the_layout_keeps_its_review_notes_and_dates_line():
    layout = (LEGAL_TEMPLATES / "_layout.html").read_text(encoding="utf-8")
    assert layout.count("{# LAWYER REVIEW:") == 2
    assert "Last updated: {{ legal_date }} &middot; Effective: {{ legal_date }}" in layout
    assert 'data-track-section="legal-{{ legal_slug }}"' in layout and 'aria-labelledby="legal-title"' in layout
    assert re.search(r'<div class="legal__body">\s*{% block legal %}{% endblock %}\s*</div>', layout), \
        "the legal block is the only thing inside .legal__body"


# ---- D's look -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("slug", SLUGS)
def test_d_faces_are_preloaded_and_the_classic_ones_are_not(slug):
    page = _parse(_render(slug))
    # theme-marketing: the merged look preloads the foundation's display face beside Inter (tokens.css Archivo)
    assert page.preloads == ["/static/fonts/inter-latin-wght-normal.woff2",
                             "/static/fonts/archivo-latin-wdth-normal.woff2"]
    sheets = [s.split("?")[0] for s in page.stylesheets]
    assert "/static/css/legal-d.css" in sheets
    assert "/static/css/pages.css" not in sheets and "/static/css/redesign-d.css" not in sheets
    assert page.body_class.split() == ["page-d", "page-legal"]
    assert page.theme_color == "#0a0a0b"
    assert len(page.ids) == len(set(page.ids)), "the contents are drawn twice, so neither copy may carry an id"


def test_nothing_on_the_page_asks_for_a_classic_face():
    css = CSS.read_text(encoding="utf-8")
    for face in ("inter-latin-wght-normal.woff2",):
        assert f'url("/static/fonts/{face}")' in css
    # theme-marketing: display and mono now come from the foundation's --font-sans (Archivo) and --font-mono
    # (IBM Plex Mono) via the scoped --d-* vars, so only the sheet's own raw face names are banned here.
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    for classic in ("Plex", "Syne", "Space Grotesk", "var(--font-deva)", "Archivo"):
        assert classic not in stripped, classic
    assert "--d-display: var(--font-sans)" in css and "--d-mono: var(--font-mono)" in css
    rules = _rule_map(css)
    assert "font-family: var(--d-text)" in rules["body.page-legal"]
    assert "font-family: var(--d-mono)" in rules[".page-legal code"], "code would fall back to IBM Plex Mono"
    for slug in SLUGS:
        assert 'class="legal__dates mono"' not in _render(slug) and 'class="mono' not in _render(slug)


def test_no_yellow_one_red():
    css = CSS.read_text(encoding="utf-8")
    lowered = css.lower()
    # theme-marketing: no yellow, and the one orange accent arrives only through tokens.css (--accent/--selection/
    # --focus); the sheet itself hard-codes no old recording red.
    for token in ("#ffe500", "#fff6b0", "yellow", "#e8352c", "#ede6d9", "#07070a"):
        assert token not in lowered, token
    assert "--d-red: var(--accent)" in css and "--d-bg: var(--bg)" in css
    hexes = {h.lower() for h in re.findall(r"#[0-9a-fA-F]{3,8}\b", re.sub(r"/\*.*?\*/", "", css, flags=re.S))}
    assert hexes <= {"#000"}, hexes
    rgbas = {m.replace(" ", "") for m in re.findall(r"rgba\(([^)]*)\)", css)}
    assert not rgbas, rgbas
    rules = _rule_map(css)
    assert "background: var(--selection)" in rules[".page-legal ::selection"], "base.css's yellow selection is replaced"
    assert "outline: 2px solid var(--focus)" in rules[".page-legal :focus-visible"]


# ---- header and footer ----------------------------------------------------------------------------------------

def test_the_header_cta_is_start_free(client):
    for slug in SLUGS:
        html = client.get(f"/{slug}").text
        links = _parse(html).links
        cta = [a for a in links if a.get("data-track") == "legal-cta"]
        assert len(cta) == 1 and cta[0]["href"] == "/signup" and cta[0]["text"].strip() == "Start free", (slug, cta)
        home = [a for a in links if a.get("data-track") == "legal-home"]
        assert len(home) == 1 and home[0]["href"] == "/" and "ld-brand" in home[0]["class"]
        assert "data-site-header" not in html, "the classic header (and its yellow button) is gone"
        assert re.search(r'<a class="ld-brand"[^>]*><svg [^>]*aria-hidden="true"', html), "the mark, as D draws it"


def test_the_static_export_header_points_at_signup(tmp_path):
    import importlib.util

    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)
    exporter.export(tmp_path, brand="Zebracut", public_url="https://zebracut.pages.dev/", support_email="hi@zebracut.test")
    for slug in SLUGS:
        html = (tmp_path / slug / "index.html").read_text(encoding="utf-8")
        # The export rewrites /signup onto the app origin; either spelling is the open way in.
        assert ('<a class="ld-cta" href="/signup" data-track="legal-cta">Start free</a>' in html
                or '>Start free</a>' in html and 'data-track="legal-cta"' in html
                and html.split('data-track="legal-cta"')[0].rsplit('href="', 1)[-1].startswith(("https://doomscroller-app.pages.dev/signup", "/signup")))
        assert "<span>Zebracut</span>" in html
    assert (tmp_path / "static" / "css" / "legal-d.css").is_file()


def test_the_footer_is_the_sites(client):
    html = client.get("/terms").text
    foot = html[html.index('<footer class="sf">'):]
    tracks = re.findall(r'data-track="(footer-(?:pricing|privacy|terms|refunds|cookies|cookie-settings))"', foot)
    # the company's pages sit under the logo, before the link columns (owner, 2026-12-02)
    assert tracks == ["footer-privacy", "footer-terms", "footer-refunds", "footer-cookies", "footer-cookie-settings",
                      "footer-pricing"]
    assert re.search(r'<p class="sf__copy">&copy; \d{4} [^<]+</p>', foot)


def test_the_operators_name_links_where_the_pages_name_them(monkeypatch):
    """One setting (SAAS_OPERATOR_URL) links the name on the terms, the privacy policy's operator line and its
    Grievance Officer line, tracked each; without it the name is plain text."""
    from saas.config import settings

    monkeypatch.setattr(settings, "operator_name", "Asha Rao")
    monkeypatch.setattr(settings, "operator_url", "https://www.linkedin.com/in/asha-rao")
    link = '<a href="https://www.linkedin.com/in/asha-rao" rel="noopener" target="_blank" data-track="{}">Asha Rao</a>'
    for slug, tracks in (("terms", ["terms-operator"]), ("privacy", ["privacy-operator", "privacy-grievance-operator"])):
        body = _inner(_render(slug), "legal__body")
        for track in tracks:
            assert link.format(track) in body, (slug, track)
    monkeypatch.setattr(settings, "operator_url", "")
    assert "Asha Rao</a>" not in _render("privacy") and "is run by Asha Rao in" in _render("privacy")


def test_who_helps_us_names_no_vendor():
    """The owner, 2026-12-01: the processors as categories, no brand names in that table; the banner and the cookie
    page still name the analytics that run, since consent needs it."""
    html = _block_alone("privacy", "legal")
    table = re.search(r'<h2 id="processors">.*?</table>', html, re.S).group(0)
    rows = [_text(r) for r in re.findall(r"<tr><td>(.*?)</td>", table, re.S)]
    assert rows == ["Hosting and security", "Sign-in", "Payments", "Speech-to-text and AI services",
                    "Stock footage and media libraries", "Email delivery", "Analytics, only with your consent",
                    "Code hosting and rendering", "The platforms you connect, only if you post from here"]
    for vendor in ("Cloudflare", "Google", "Microsoft", "Clarity", "Buy Me a Coffee", "Deepgram", "Sarvam", "Groq",
                   "Gemini", "GitHub", "Pexels", "Pixabay", "Giphy", "Proton", "Brevo"):
        assert vendor not in _text(table), vendor
    cookies = _block_alone("cookies", "legal")
    assert "Google Analytics" in cookies or "_ga" in cookies
    base = (WEB / "templates" / "base.html").read_text(encoding="utf-8")
    assert "Google Analytics" in base and "Microsoft Clarity" in base


# ---- the rail -------------------------------------------------------------------------------------------------

def test_the_rail_is_not_a_scroll_box_of_its_own():
    """The old rail had max-height + overflow-y: auto, so on a laptop it grew its own scrollbar and cut the contents
    off. Now nothing on it scrolls or clips; it is sticky only inside a min-height query, so a window too short to
    show all of it gets a rail that scrolls with the page instead of one with an unreachable end."""
    css = CSS.read_text(encoding="utf-8")
    assert "overflow-y" not in css
    rail = [(sel, body) for sel, body in _rules(css) if "legal__rail" in sel]
    assert rail
    for sel, body in rail:
        assert "overflow" not in body and "max-height" not in body, sel
    sticky = re.search(r"@media \(min-width: 900px\) and \(min-height: (\d+)px\) \{\s*\.page-legal \.legal__rail "
                       r"\{\s*position: sticky;", css)
    assert sticky and int(sticky.group(1)) <= 720, "sticky at 1280x720"
    assert sum("position: sticky" in body for sel, body in rail) == 1


def test_the_current_page_is_marked_without_moving_its_text():
    rules = _rule_map(CSS.read_text(encoding="utf-8"))
    current = rules['.page-legal .legal__pages a[aria-current="page"]::before']
    assert "position: absolute" in current and "var(--d-red)" in current
    for sel, body in rules.items():
        if "aria-current" in sel and "::before" not in sel:
            assert "padding" not in body and "margin" not in body and "box-shadow" not in body, sel


@pytest.mark.parametrize("slug", SLUGS)
def test_the_four_pages_and_the_contents(slug):
    from saas.web import routes

    html = _render(slug)
    links = _parse(html).links
    nav = [a for a in links if "legal__pages" in a["in"]]
    assert [(a["href"], a["data-track"], a["text"]) for a in nav] == [
        (f"/{s}", f"legal-nav-{s}", title) for s, (title, _d) in routes.LEGAL.items()]
    assert [a["href"] for a in nav if a.get("aria-current") == "page"] == [f"/{slug}"]
    assert ("legal__pages--end" in html) == (slug in ("refunds", "cookies")), "the phone row opens on your page"

    in_rail = [(a["href"], a["data-track"], a["text"]) for a in links if "legal__rail" in a["in"]
               and a["href"].startswith("#")]
    folded = [(a["href"], a["data-track"], a["text"]) for a in links if "legal__fold" in a["in"]]
    if slug not in WITH_CONTENTS:
        assert not in_rail and not folded and "legal__fold" not in html and "legal__toc" not in html
        return
    toc = [(a["href"], a["data-track"], a["text"]) for a in _parse(_block_alone(slug, "toc")).links]
    assert in_rail == folded == toc and toc
    body = _inner(html, "legal__body")
    for href, track, _words in toc:
        assert f'id="{href[1:]}"' in body, f"{slug}: {href} points at nothing"
        assert track == f"toc-{href[1:]}"
    assert re.search(r'<summary data-track="legal-toc-fold">On this page</summary>', html)
