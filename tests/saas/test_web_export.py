"""The static export (scripts/saas_export_static.py): the marketing site as plain files for Cloudflare Pages.

What it must guarantee: no request-time dependencies (tracker, fingerprint, CSRF, database prices), analytics
only when configured and only behind consent, assets that resolve, and re-exports that never delete files
someone else put in the folder.
"""
from __future__ import annotations

import importlib.util
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _exporter():
    spec = importlib.util.spec_from_file_location("saas_export_static", ROOT / "scripts" / "saas_export_static.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Hooks(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.missing: list[str] = []
        self.urls: list[str] = []
        self.text: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("section", "article") and not a.get("data-track-section"):
            self.missing.append(f"<{tag}> {a}")
        if tag in ("a", "button", "summary", "select") and not a.get("data-track"):
            self.missing.append(f"<{tag}> {a}")
        for key in ("src", "href"):
            if a.get(key, "").startswith("/static/"):
                self.urls.append(a[key])
        if tag in ("script", "style"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.text.append(data)


@pytest.fixture()
def site(tmp_path):
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://zebracut.pages.dev/", support_email="hi@zebracut.test")
    return exporter, out


def test_every_page_and_extra_is_written(site):
    exporter, out = site
    for _template, file, _path in exporter.PAGES:
        assert (out / file).is_file(), file
    for extra in ("favicon.ico", "og.png", "site.webmanifest", "robots.txt", "sitemap.xml", "_headers"):
        assert (out / extra).is_file(), extra
    assert json.loads((out / "site.webmanifest").read_text(encoding="utf-8"))["name"] == "Zebracut"
    assert "https://zebracut.pages.dev/pricing/" in (out / "sitemap.xml").read_text(encoding="utf-8")
    assert not list(out.rglob("*.md")), "notes for developers are not published"
    assert not (out / "styleguide").exists() and not (out / "app").exists()


ICONS = ("icon.svg", "favicon-16.png", "favicon-32.png", "apple-touch-icon.png", "icon-192.png", "icon-512.png",
         "icon-maskable-512.png")


def test_the_logo_icons_ship_and_every_page_links_them(site):
    """The live site carries the whole icon set (logo "Fall", saas/web/icons.py), and every page's head points at it."""
    exporter, out = site
    for name in ICONS:
        assert (out / "static" / "icons" / name).is_file(), name
    assert (out / "favicon.ico").read_bytes() == (out / "static" / "icons" / "favicon.ico").read_bytes()
    for icon in json.loads((out / "site.webmanifest").read_text(encoding="utf-8"))["icons"]:
        assert (out / icon["src"].lstrip("/")).is_file(), icon["src"]
    for _template, file, _path in exporter.PAGES:
        head = (out / file).read_text(encoding="utf-8").split("</head>")[0]
        for needle in ('href="/favicon.ico"', 'href="/static/icons/icon.svg?v=', 'href="/static/icons/favicon-32.png?v=',
                       'href="/static/icons/favicon-16.png?v=', 'rel="apple-touch-icon" href="/static/icons/apple-touch-icon.png?v=',
                       'href="/site.webmanifest"'):
            assert needle in head, (file, needle)


def test_the_icons_are_what_the_generator_draws():
    """The committed favicon SVG and the inline header mark are the generator's geometry, so they cannot drift."""
    from saas.web import icons

    static = ROOT / "saas" / "web" / "static" / "icons"
    svg = (static / "icon.svg").read_text(encoding="utf-8")
    assert svg == icons.favicon_svg()
    assert "@media (prefers-color-scheme:dark)" in svg, "the SVG favicon follows the browser theme"
    marks = (ROOT / "saas" / "web" / "templates" / "partials" / "marks.html").read_text(encoding="utf-8")
    assert icons.mark_svg_paths(icons.HEADER) in marks
    from PIL import Image

    for name, size in (("favicon-16.png", 16), ("favicon-32.png", 32), ("apple-touch-icon.png", 180),
                       ("icon-192.png", 192), ("icon-512.png", 512), ("icon-maskable-512.png", 512)):
        assert Image.open(static / name).size == (size, size), name
    with Image.open(static / "favicon.ico") as ico:
        assert ico.info["sizes"] == {(16, 16), (32, 32), (48, 48)}


def test_neither_app_pages_nor_app_assets_ship(site):
    """The app has its own origin and serves its own CSS and JS there, so the site publishes neither its pages nor
    the assets only they load."""
    exporter, out = site
    for page in ("login", "signup", "forgot", "verify-email", "reset", "app"):
        assert not (out / page).exists(), page
    shipped = {p.relative_to(out / "static").as_posix() for p in (out / "static").rglob("*") if p.is_file()}
    source = ROOT / "saas" / "web" / "static"
    app_assets = {p.relative_to(source).as_posix() for p in source.rglob("*")
                  if p.is_file() and exporter.app_only(p.relative_to(source).as_posix())}
    assert {"css/editor.css", "js/api.js", "js/auth.js", "js/app-shell.js", "js/app-job.js",
            "js/editor/main.js"} <= app_assets
    assert not app_assets & shipped, sorted(app_assets & shipped)
    assert "js/site.js" in shipped and "css/components.css" in shipped
    assert "css/app.css" in shipped  # the site's own 404 page is drawn with it (errors/404.html)
    assert "vendor/google-signin/light-1x.png" in shipped  # a live landing page shows Google's button
    for html in out.rglob("*.html"):
        text = html.read_text(encoding="utf-8")
        assert 'href="/login"' not in text and "/static/js/auth.js" not in text, html.name


def test_every_relative_import_is_versioned(site):
    """/static/* is cached as immutable, so an unversioned import would pin a module's old bytes for a year.
    Covers `from "./x.js"` and `import("./x.js")`; the bare `import "./x.js"` form, which only app modules use (and
    the site no longer ships), is covered by test_parent_path_imports_are_versioned."""
    import hashlib

    _exporter_module, out = site
    spec = re.compile(r"""\b(?:from|import)\s*\(?\s*["']((?:\.\.?/)+[\w./-]+\.js)(\?v=([0-9a-f]+))?["']""")
    for js in (out / "static" / "js").rglob("*.js"):  # subfolders too (c/, d/)
        text = "\n".join(line for line in js.read_text(encoding="utf-8").splitlines()
                         if not line.lstrip().startswith(("//", "*", "/*")))  # code only
        for target, version, digest in spec.findall(text):
            assert version, f"{js.relative_to(out)} imports {target} without ?v="
            published = (js.parent / target).resolve().read_bytes()
            assert hashlib.sha256(published).hexdigest()[:10] == digest, (js.name, target)


def test_parent_path_imports_are_versioned(tmp_path, monkeypatch):
    """A module in a subfolder importing "../x.js" gets the same ?v= the page uses for x.js."""
    import hashlib
    import shutil

    exporter = _exporter()
    static = tmp_path / "static"
    (static / "js" / "sub").mkdir(parents=True)
    (static / "js" / "base.js").write_text("export const a = 1;\n", encoding="utf-8")
    (static / "js" / "sub" / "deep.js").write_text('import { a } from "../base.js";\nimport "../base.js";\n',
                                                     encoding="utf-8")
    out = tmp_path / "out"
    exporter._copy_static(static, out / "static")
    deep = (out / "static" / "js" / "sub" / "deep.js").read_text(encoding="utf-8")
    digest = hashlib.sha256((out / "static" / "js" / "base.js").read_bytes()).hexdigest()[:10]
    assert deep.count(f'"../base.js?v={digest}"') == 2, deep
    shutil.rmtree(out)


def test_pages_have_no_request_time_dependencies(site):
    exporter, out = site
    # The content pages compare prices: theirs from the competitive analysis and ours from the seed catalog, each
    # figure checked against its source in tests/saas/test_web_content.py; /pricing lists the catalog. Every other
    # page shows none here. Each is written in dollars at its path and in rupees under /inr/.
    priced = [path.strip("/") for path in exporter.site_content.PAGES] + ["pricing"]
    content = {out / prefix / f"{path}/index.html" for path in priced for prefix in ("", "inr")}
    assert (out / "inr" / "pricing" / "index.html").is_file() and (out / "inr" / "index.html").is_file()
    for page in out.rglob("*.html"):
        html = page.read_text(encoding="utf-8")
        assert "/ts/t.js" not in html, page
        assert 'name="fp"' not in html, page
        assert "{{" not in html and "{%" not in html, page
        # App-origin hosts in rewritten links are configuration, not hardcoded brand copy.
        assert "doomscroller" not in html.lower().replace("doomscroller-app.pages.dev", "").replace("doomscroller-studio.pages.dev", ""), f"hardcoded brand in {page}"
        text = " ".join(" ".join(_parse(html).text).split())
        if page not in content:
            assert not re.search(r"[$€£₹]\s?\d", text), f"a price on {page}"
    landing = (out / "index.html").read_text(encoding="utf-8")
    assert "Prices are announced at launch." in landing
    assert '<link rel="canonical" href="https://zebracut.pages.dev/">' in landing
    assert '<link rel="canonical" href="https://zebracut.pages.dev/pricing/">' in \
        (out / "pricing" / "index.html").read_text(encoding="utf-8")
    not_found = (out / "404.html").read_text(encoding="utf-8")
    assert '<link rel="canonical" href="https://zebracut.pages.dev/">' in not_found
    assert '<meta property="og:url" content="https://zebracut.pages.dev/">' in not_found
    assert "zebracut.pages.dev/404" not in not_found
    assert "hi@zebracut.test" in landing


def _parse(html: str) -> Hooks:
    hooks = Hooks()
    hooks.feed(html)
    return hooks


def test_tracking_hooks_and_assets_resolve(site):
    _exporter_module, out = site
    for page in out.rglob("*.html"):
        hooks = _parse(page.read_text(encoding="utf-8"))
        assert not hooks.missing, (page, hooks.missing[:3])
        for url in hooks.urls:
            assert (out / url.split("?")[0].lstrip("/")).is_file(), (page, url)


def test_js_modules_import_the_same_hashed_url_the_page_loads(site):
    _exporter_module, out = site
    page_url = re.search(r'src="(/static/js/site\.js\?v=[0-9a-f]+)"', (out / "index.html").read_text(encoding="utf-8"))
    assert page_url
    version = page_url.group(1).split("?")[1]
    for name in ("landing.js",):
        js = (out / "static" / "js" / name).read_text(encoding="utf-8")
        assert f'from "./site.js?{version}"' in js, name
    # Every ?v= is the hash of the published bytes, so a rewritten import line busts the immutable cache.
    import hashlib

    for url in re.findall(r'"(/static/[^"?]+)\?v=([0-9a-f]+)"', (out / "index.html").read_text(encoding="utf-8")):
        path, digest = url
        assert hashlib.sha256((out / path.lstrip("/")).read_bytes()).hexdigest()[:10] == digest, path


def test_no_analytics_or_turnstile_unless_configured(site):
    _exporter_module, out = site
    landing = (out / "index.html").read_text(encoding="utf-8")
    for absent in ("ds:ga4", "ds:clarity", "consent.js", "data-consent ", "cf-turnstile", "googletagmanager"):
        assert absent not in landing, absent



def test_headers_leave_csp_to_the_middleware_and_routes_skip_functions_for_files(site):
    _exporter_module, out = site
    headers = (out / "_headers").read_text(encoding="utf-8")
    # functions/_middleware.js sends the CSP with a nonce; a second policy here would be enforced too.
    assert "Content-Security-Policy" not in headers
    assert "X-Content-Type-Options: nosniff" in headers and "immutable" in headers
    routes = json.loads((out / "_routes.json").read_text(encoding="utf-8"))
    assert routes["version"] == 1 and routes["include"] == ["/*"]
    assert "/static/*" in routes["exclude"]
    root_files = {f"/{f.name}" for f in out.iterdir() if f.is_file()} - {"/_headers", "/_routes.json"}
    non_html = {name for name in root_files if not name.endswith(".html")}
    # S2: the export's bookkeeping manifests still reach the middleware, which answers them with 404.
    manifests = {"/.static-export.json", "/.sitemap-lastmod.json"}
    assert (non_html - manifests) <= set(routes["exclude"]), (non_html - manifests) - set(routes["exclude"])
    assert not (manifests & set(routes["exclude"])), "manifests must run the Function that hides them"
    assert not any(rule.endswith(".html") or rule in ("/", "/*") for rule in routes["exclude"]), \
        "pages must reach the middleware"
    assert len(routes["exclude"]) <= 100 and all(len(rule) <= 100 for rule in routes["exclude"])


def test_headers_match_the_app_posture_without_cors(site):
    _exporter, out = site
    headers = (out / "_headers").read_text(encoding="utf-8")
    from saas.security.middleware import PERMISSIONS_POLICY

    rules: dict[str, dict[str, str]] = {}
    current = None
    for line in headers.splitlines():
        if not line.strip():
            continue
        if not line.startswith(" "):
            current = line.strip()
            rules[current] = {}
        else:
            name, _, value = line.strip().partition(":")
            rules[current][name] = value.strip()
    base = rules["/*"]
    assert not any(k.lower().startswith("access-control-") for k in base)
    assert base["Permissions-Policy"] == PERMISSIONS_POLICY
    assert base["Cross-Origin-Opener-Policy"] == "same-origin-allow-popups"
    assert base["Cross-Origin-Resource-Policy"] == "same-site"
    assert base["X-Permitted-Cross-Domain-Policies"] == "none"
    for copy in (ROOT / "edge" / "public" / "_headers", ROOT / "edge" / "test" / "fixtures" / "public" / "_headers"):
        assert copy.read_text(encoding="utf-8").replace("\r\n", "\n") == headers, copy
    js = (ROOT / "edge" / "functions" / "_middleware.js").read_text(encoding="utf-8")
    block = js[js.index('"Permissions-Policy":'):js.index('"Cross-Origin-Opener-Policy":')]
    js_pp = "".join(re.findall(r'"([^"]*)"', block.split(":", 1)[1]))
    assert js_pp == PERMISSIONS_POLICY
    assert '"Cross-Origin-Resource-Policy": "same-site"' in js


def test_analytics_load_behind_the_consent_banner(tmp_path):
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://zebracut.pages.dev", ga4="G-ABC123XYZ",
                    clarity="k1x2y3z4w5")
    landing = (out / "index.html").read_text(encoding="utf-8")
    assert '<meta name="ds:ga4" content="G-ABC123XYZ">' in landing
    assert '<meta name="ds:clarity" content="k1x2y3z4w5">' in landing
    assert re.search(r'<script type="module" src="/static/js/consent\.js\?v=[0-9a-f]+"></script>', landing)
    assert 'data-consent-choice="denied"' in landing and 'data-consent-choice="granted"' in landing
    assert "googletagmanager.com/gtag" not in landing, "the tag itself is only injected after Accept"
    # No form on the landing page any more, so no Turnstile widget there.
    assert "cf-turnstile" not in landing and "challenges.cloudflare.com" not in landing
    consent = (out / "static" / "js" / "consent.js").read_text(encoding="utf-8")
    assert 'analytics_storage: "denied"' in consent and 'window.gtag("consent", "default"' in consent


@pytest.mark.parametrize("field,value", [("ga4", "UA-12345-1"), ("clarity", "x")])
def test_bad_ids_are_refused(tmp_path, field, value):
    exporter = _exporter()
    with pytest.raises(ValueError):
        exporter.export(tmp_path / "out", brand="Zebracut", public_url="https://z.pages.dev", **{field: value})


def test_reexport_removes_only_its_own_files_and_restores_globals(tmp_path):
    exporter = _exporter()
    from saas.templating import templates

    before = dict(templates.env.globals)
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    (out / "_redirects").write_text("/old /new 301\n", encoding="utf-8")  # someone else's file
    stale = out / "old-page" / "index.html"
    stale.parent.mkdir()
    stale.write_text("old", encoding="utf-8")
    manifest = out / exporter.MANIFEST
    manifest.write_text(json.dumps(json.loads(manifest.read_text(encoding="utf-8")) + ["old-page/index.html"]),
                        encoding="utf-8")
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    assert (out / "_redirects").is_file()
    assert not stale.exists() and not stale.parent.exists()
    for key in ("brand_name", "public_url", "turnstile_site_key", "support_email"):
        assert templates.env.globals.get(key) == before.get(key), key


@pytest.mark.parametrize("corrupt", ['["index.html",', "{}", '{"keep.txt": 1}', '"keep.txt"', "123"])
def test_clear_previous_survives_a_corrupt_manifest(tmp_path, corrupt):
    """#342: a torn/wrong-shape .static-export.json must not block every later export (mirrors the LASTMOD guard)."""
    exporter = _exporter()
    out = tmp_path / "public"
    out.mkdir()
    keep = out / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    (out / exporter.MANIFEST).write_text(corrupt, encoding="utf-8")
    exporter._clear_previous(out)
    assert keep.is_file(), "a corrupt manifest clears nothing extra"
    assert not (out / exporter.MANIFEST).exists(), "the trap is unlinked so the next export can heal it"


def test_clear_previous_skips_non_string_manifest_entries(tmp_path):
    """#342: a list mixing valid rel-paths with non-strings keeps the valid deletions and skips the rest."""
    exporter = _exporter()
    out = tmp_path / "public"
    out.mkdir()
    stale = out / "stale.txt"
    stale.write_text("stale", encoding="utf-8")
    keep = out / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    (out / exporter.MANIFEST).write_text(
        json.dumps(["stale.txt", 123, None, {"x": 1}, ["keep.txt"]]), encoding="utf-8")
    exporter._clear_previous(out)
    assert not stale.exists()
    assert keep.is_file()
    assert not (out / exporter.MANIFEST).exists()


def test_reexport_heals_a_torn_manifest(tmp_path):
    """#342: kill/disk-full mid-write at the manifest write must self-heal on the next export."""
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    (out / "_redirects").write_text("/old /new 301\n", encoding="utf-8")  # someone else's file
    (out / exporter.MANIFEST).write_text('["index.html",', encoding="utf-8")  # torn write
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    assert (out / "_redirects").is_file()
    assert (out / "index.html").is_file()
    healed = json.loads((out / exporter.MANIFEST).read_text(encoding="utf-8"))
    assert isinstance(healed, list) and "index.html" in healed


def test_reexport_removes_the_legacy_waitlist_thanks_page(tmp_path):
    """#130: /waitlist/thanks was dropped, but an old export could leave waitlist/thanks/index.html behind."""
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    legacy = out / "waitlist" / "thanks" / "index.html"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("<html>old thanks page</html>", encoding="utf-8")
    redirects = out / "_redirects"
    redirects.write_text("/old /new 301\n", encoding="utf-8")  # someone else's file
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    assert not legacy.exists()
    assert not legacy.parent.exists(), "the empty legacy folder is pruned"
    assert (out / "_redirects").read_text(encoding="utf-8") == "/old /new 301\n"


def test_legacy_cleanup_keeps_foreign_files_in_the_same_folder(tmp_path):
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    folder = out / "waitlist" / "thanks"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text("old thanks page", encoding="utf-8")
    keep = folder / "mine.html"
    keep.write_text("someone else's page", encoding="utf-8")
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    assert not (folder / "index.html").exists()
    assert keep.is_file() and keep.read_text(encoding="utf-8") == "someone else's page"


def test_legacy_cleanup_unlinks_a_symlink_without_deleting_its_target(tmp_path):
    exporter = _exporter()
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    redirects = out / "_redirects"
    redirects.write_text("/old /new 301\n", encoding="utf-8")
    legacy = out / "waitlist" / "thanks" / "index.html"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    try:
        legacy.symlink_to(redirects)
    except OSError:
        pytest.skip("symlinks need a privilege this account does not have")
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev")
    assert not legacy.is_symlink() and not legacy.exists()
    assert redirects.read_text(encoding="utf-8") == "/old /new 301\n", "never the link's target"


def test_cli_reads_the_environment(tmp_path, monkeypatch, capsys):
    exporter = _exporter()
    monkeypatch.setenv("SAAS_SUPPORT_EMAIL", "help@zebracut.test")
    monkeypatch.setenv("SAAS_BRAND_NAME", "doomscroller")
    monkeypatch.delenv("SAAS_PUBLIC_URL", raising=False)
    monkeypatch.setenv("GA4_MEASUREMENT_ID", "G-ENV1234")
    monkeypatch.delenv("CLARITY_PROJECT_ID", raising=False)
    assert exporter.main(["--out", str(tmp_path / "site")]) == 0
    landing = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    # unset SAAS_PUBLIC_URL is the site's own origin (edge/wrangler.toml), test_web_seo.py
    assert f'<link rel="canonical" href="{exporter.DEFAULT_PUBLIC_URL}/">' in landing
    assert 'content="G-ENV1234"' in landing
    assert "ds:clarity" not in landing
    monkeypatch.setenv("GA4_MEASUREMENT_ID", "nonsense")
    assert exporter.main(["--out", str(tmp_path / "site")]) == 2


@pytest.mark.parametrize("address", ["", "support@example.com", "a@EXAMPLE.org", "x@foo.example"])
def test_cli_refuses_a_placeholder_support_address(tmp_path, monkeypatch, capsys, address):
    exporter = _exporter()
    monkeypatch.setenv("SAAS_SUPPORT_EMAIL", address)
    for name in ("GA4_MEASUREMENT_ID", "CLARITY_PROJECT_ID", "SAAS_TURNSTILE_SITE_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert exporter.main(["--out", str(tmp_path / "site")]) == 2
    assert "SAAS_SUPPORT_EMAIL" in capsys.readouterr().err
    assert not (tmp_path / "site").exists(), "nothing is written when the build is refused"
    assert exporter.main(["--out", str(tmp_path / "site"), "--allow-placeholder"]) == 0
    assert "do not ship this build" in capsys.readouterr().err


def test_public_pages_carry_no_draft_markers(site):
    _exporter_module, out = site
    for html in out.rglob("*.html"):
        text = html.read_text(encoding="utf-8")
        for marker in ("LAWYER", "DRAFT", "[confirm", "[number", "[owner", 'class="todo"', "review-note", "{#", "#}"):
            assert marker not in text, (html.relative_to(out).as_posix(), marker)
    source = (ROOT / "saas" / "web" / "templates" / "legal" / "privacy.html").read_text(encoding="utf-8")
    assert "{# LAWYER REVIEW:" in source, "the review notes stay in the source as comments"
    todo = (ROOT / "docs" / "saas" / "LEGAL_TODO.md").read_text(encoding="utf-8")
    assert "Privacy, 1. Who we are" in todo and "Terms, 12. Law and disputes" in todo


def test_legal_pages_name_the_operator_and_date(tmp_path, monkeypatch):
    from saas.config import settings

    exporter = _exporter()
    monkeypatch.setattr(settings, "operator_name", "Asha Rao")
    monkeypatch.setattr(settings, "operator_country", "India")
    monkeypatch.setattr(settings, "legal_effective_date", "1 December 2026")
    out = tmp_path / "public"
    exporter.export(out, brand="Zebracut", public_url="https://z.pages.dev", support_email="hi@zebracut.test")
    privacy = (out / "privacy" / "index.html").read_text(encoding="utf-8")
    terms = (out / "terms" / "index.html").read_text(encoding="utf-8")
    assert "Zebracut is run by Asha Rao in India." in " ".join(privacy.split())
    assert "These terms are between you and Asha Rao, who runs Zebracut from India." in " ".join(terms.split())
    for page in ("privacy", "terms", "refunds", "cookies"):
        assert "Last updated: 1 December 2026" in (out / page / "index.html").read_text(encoding="utf-8"), page


def test_legal_date_defaults_to_the_export_day(monkeypatch):
    import datetime

    from saas.config import settings
    from saas.web import routes

    monkeypatch.setattr(settings, "legal_effective_date", "")
    assert routes.legal_date(datetime.date(2026, 11, 7)) == "7 November 2026"


def test_api_examples_never_point_at_the_static_host(site, monkeypatch, tmp_path):
    exporter, out = site
    landing = (out / "index.html").read_text(encoding="utf-8")
    assert "https://zebracut.pages.dev/api" not in landing and "https://zebracut.pages.dev/mcp" not in landing
    assert "curl https://&lt;app-host&gt;/api/v1/jobs" in landing and "https://&lt;app-host&gt;/mcp" in landing
    assert "at an address we publish then" in landing
    from saas.config import settings

    monkeypatch.setattr(settings, "api_base_url", "https://app.zebracut.test/api/v1/")
    exporter.export(tmp_path / "named", brand="Zebracut", public_url="https://z.pages.dev")
    named = (tmp_path / "named" / "index.html").read_text(encoding="utf-8")
    assert "curl https://app.zebracut.test/api/v1/jobs" in named and '"https://app.zebracut.test/mcp"' in named
    assert "&lt;app-host&gt;" not in named


def test_editing_and_broll_copy_stays_honest(site):
    _exporter_module, out = site
    landing = (out / "index.html").read_text(encoding="utf-8")
    pricing = (out / "pricing" / "index.html").read_text(encoding="utf-8")
    assert "there is no timeline editor" in landing and "no timeline to trim or re-cut" in landing
    assert "You edit in the browser" not in landing and "Adjust each clip" not in landing
    assert "Editing in the browser" not in pricing
    assert "Often a clip has none" in landing and "often none" in pricing
