"""Render the marketing site to static files for Cloudflare Pages (edge/public/).

    .venv-saas/Scripts/python.exe scripts/saas_export_static.py [--out edge/public] [--allow-placeholder] [--landing d]

Python never runs on Pages: these files are the whole site.

Environment. An unset analytics ID means that snippet is not in the pages at all.
  SAAS_SUPPORT_EMAIL       REQUIRED: the contact address on every page. Unset or @example.com fails the export,
                           unless --allow-placeholder is passed (a preview build, never a launch)
  SAAS_BRAND_NAME          default "doomscroller" (shown exactly as written)
  SAAS_PUBLIC_URL          default: PUBLIC_URL in edge/wrangler.toml, the site's own origin (canonical URLs, share
                           image, sitemap, structured data, llms.txt)
  SAAS_API_BASE_URL        the app's API base for the code examples; unset shows https://<app-host>/api/v1
  SAAS_OPERATOR_NAME       who runs the service, on the legal pages (default "the operator of <brand name>")
  SAAS_OPERATOR_COUNTRY    default "India"
  SAAS_OPERATOR_URL        where the operator's name links (footers, legal pages); empty = the name is plain text
  SAAS_LEGAL_EFFECTIVE_DATE  e.g. "27 November 2026"; unset uses the export date
  GA4_MEASUREMENT_ID       G-XXXXXXXXXX; Google Analytics 4, loaded only after the visitor accepts
  CLARITY_PROJECT_ID       Microsoft Clarity project id, loaded only after the visitor accepts
  SAAS_GOOGLE_SITE_VERIFICATION  Search Console's HTML-tag tokens (the content="..." values), comma-separated; empty = no tag
  SAAS_APP_URL             the app's own origin, which links into the app (sign in, start, Google) name; default
                           https://<pages_project>.pages.dev from edge-app/app-origin.json
  SAAS_MAX_UPLOAD_GB       the deployed app's upload cap (default 5; files go up in parts, so Cloudflare's 100 MB
                           request limit is not one); D's questions name each plan's real cap under it
  SAAS_LANDING             the home page: "classic" (default, landing.html), "d" (direction D, with its film and
                           Shorts published under /static/media/d/) or "e" (direction E: D's Shorts and stills without
                           the film, and its app screenshots under /static/media/e/); --landing overrides it. Anything
                           else fails.

Direction D's footage is data. Everything on the page that belongs to the footage comes from its media manifests in
saas/web/static/media/d/, so swapping the footage is a data change:
  film.json    "credit" (the film's credit line), "alts" ({"1","2","3"}: the three stills' descriptions), "source"
               (what the Shorts were cut from, e.g. "a NASA video", read out in the Short's label)
  shorts.json  per Short: "credit", "title", and its publish package: "description", "hashtags" (["#tag", ...]) and
               "idx" (its index in its own job, which offsets its suggested times)
The NASA film and Shorts that shipped before the manifests carried these words fall back to NASA_FILM / NASA_SHORTS
below, bound to those exact files by content hash. With D as the home page, missing words fail the export; a preview
leaves them out and warns.
The owner's .env and .env.saas are not read: the build depends on these variables only.

Prices: every page is written once per currency in saas.web.content.SITE_CURRENCIES, from the same catalog: US dollars
at its own path, rupees under /inr/ (the edge serves India that copy at the same URL: edge/functions/_middleware.js).

Search and AI answers (saas/web/seo.py): every indexable page gets its JSON-LD, and robots.txt, sitemap.xml, llms.txt
and llms-full.txt are built from the pages just rendered, so a page added to PAGES is listed everywhere with no edit.
Each page's sitemap <lastmod> is the day its words last changed (LASTMOD, kept in the output folder between exports),
and every indexable English page below the home page gets its own share card, /og/<path>.png, drawn with its title.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

from markupsafe import Markup

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = ROOT / "edge" / "public"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from saas.web import content as site_content  # noqa: E402  (data only: no settings or database at import)


def _site_origin() -> str:
    """The site's production origin as its Pages project declares it (edge/wrangler.toml [vars] PUBLIC_URL), so a
    default export never names another origin in its canonical URLs."""
    import tomllib

    config = tomllib.loads((ROOT / "edge" / "wrangler.toml").read_text(encoding="utf-8"))
    return config["vars"]["PUBLIC_URL"].rstrip("/")


DEFAULT_PUBLIC_URL = _site_origin()
MANIFEST = ".static-export.json"  # what the last export wrote, so a re-export never deletes anyone else's files

# (template, file, URL path). Directories with index.html give /pricing/ and friends on Pages without rewrites.
PAGES = [
    ("landing.html", "index.html", "/"),
    ("pricing.html", "pricing/index.html", "/pricing/"),
    ("legal/privacy.html", "privacy/index.html", "/privacy/"),
    ("legal/terms.html", "terms/index.html", "/terms/"),
    ("legal/refunds.html", "refunds/index.html", "/refunds/"),
    ("legal/cookies.html", "cookies/index.html", "/cookies/"),
    # The content pages: comparisons, guides, use cases, the Hindi page, the developer docs (saas/web/content.py).
    *((template, f"{path.strip('/')}/index.html", path) for path, (template, _group, _label) in site_content.PAGES.items()),
    ("errors/404.html", "404.html", "/404"),  # Pages serves it for every unknown path
]
# The sitemap lists every page above whose head does not say noindex, read back from the export (search_layer).
# Landing directions for the owner to choose between (saas/web/redesign.py). Only with --previews, never into the
# default output folder, never in the sitemap; each page carries noindex. /preview/d/ is the approved D, its two extra
# screens included (d.html's d_plus, on by default since the owner kept them).
PREVIEWS = [
    ("redesign/a.html", "preview/a/index.html", "/preview/a/"),
    ("redesign/b.html", "preview/b/index.html", "/preview/b/"),
    ("redesign/c.html", "preview/c/index.html", "/preview/c/"),
    ("redesign/d.html", "preview/d/index.html", "/preview/d/"),
    ("redesign/e.html", "preview/e/index.html", "/preview/e/"),
]
# The home page: the go-live switch (SAAS_LANDING / --landing). Off ("classic") until the owner says go.
LANDINGS = {"classic": "landing.html", "d": "redesign/d.html", "e": "redesign/e.html"}
SEED_CATALOG = ROOT / "saas" / "billing" / "seed_catalog.json"
MEDIA_D = ROOT / "saas" / "web" / "static" / "media" / "d"


def _size(mb: int) -> str:
    """500 -> '500 MB', 2048 -> '2 GB' (as routes.landing_context writes the upload cap)."""
    return f"{mb / 1024:g} GB" if mb >= 1024 else f"{mb} MB"


def d_uploads(max_upload_mb: int, catalog: Path = SEED_CATALOG) -> dict:
    """The upload cap a visitor really gets, free and on the paid plans: saas/jobs/uploads.plan_cap_mb takes the
    smaller of the plan's max_upload_mb and SAAS_MAX_UPLOAD_GB (the app uploads in parts, so Cloudflare's 100 MB
    request-body limit no longer caps a file), so the export must run with the deployed app's SAAS_MAX_UPLOAD_GB.
    Paid is the smallest public paid plan's cap, so "up to" holds on every paid plan."""
    plans = json.loads(Path(catalog).read_text(encoding="utf-8"))["plans"]
    free = next(p for p in plans if p["slug"] == "free")["features"]["max_upload_mb"]
    paid = min(p["features"]["max_upload_mb"] for p in plans
               if p.get("public") and p.get("published") and p["slug"] != "free")
    return {"free": _size(min(int(free), max_upload_mb)), "paid": _size(min(int(paid), max_upload_mb))}


def landing_choice(value: str | None) -> str:
    """SAAS_LANDING / --landing: unset is the classic page; an unknown value is an error, never a silent default."""
    choice = (value or "").strip().lower() or "classic"
    if choice not in LANDINGS:
        raise ValueError(f"SAAS_LANDING must be one of {', '.join(LANDINGS)}, got {value!r}")
    return choice


# The NASA film and Shorts that shipped before the media manifests carried their own words (see the module docstring).
# Each is bound to its files by content hash: film.json's first pack per camera, each Short's web-encode hash ("v").
# Other footage never falls back to these.
NASA_FILM = {
    "packs": {"desk": "40b957ef13", "phone": "c7994935ba"},
    "credit": Markup(
        "Footage: &ldquo;Shedding Light on Black Holes&rdquo;, NASA ScienceCasts (2019). Imagery in it:\n"
        "    Event Horizon Telescope Collaboration (CC BY 4.0); NASA/NRAO/AUI/NSF (CC BY 4.0); ESO/WFI (Optical),\n"
        "    MPIfR/ESO/APEX/A. Weiss et al. (Submillimetre), NASA/CXC/CfA/R. Kraft et al. (X-ray) (CC BY 4.0); NASA, ESA,\n"
        "    D. Coe, J. Anderson, R. van der Marel (STScI); NASA/JPL-Caltech; NASA/GSFC; NASA/Swift/Aurore Simonnet, "
        "Sonoma State Univ."),
    "source": "a NASA video",
    "alts": {
        "1": "A long strip of glass tiles floating in the dark, each lit by a few seconds of a NASA video about black "
             "holes.",
        "2": "Thin lines of light between the tiles where each sentence ends; two stretches of the strip glow warmer "
             "than the rest.",
        "3": "The two stretches, cut free at sentence boundaries, stand upright as vertical clips while the rest lies "
             "dark on the floor.",
    },
}
# Each Short's publish package as the pipeline wrote it (its <clip>_manifest.json in the showcase run, the copy under
# content/site-previews/d-footage/), bound to the approved source by sha256 (scripts/landing_film/shorts.json) and to
# the shipped web encode by "v". idx is the clip's index in its own job (clip_NN -> NN - 1).
NASA_SHORTS = {
    "clip_01_20_50": {
        "v": "51d2011e61", "sha256": "8cf00a994357a25a12c9e9f5c5e6510c7b413e6de4840b6dca165e5d8b46e25a",
        "manifest": "run1/clips/clip_01_20_50_manifest.json", "idx": 0,
        "description": "We debunk the myth that black holes are totally dark and show how the Event Horizon Telescope "
                       "captured light from around a black hole.",
        "hashtags": ["#blackholes", "#myths", "#eventhorizontelescope", "#astronomy", "#shorts"]},
    "clip_02_64_85": {
        "v": "a6582d522b", "sha256": "56650e17c917d7cb3b445f8e02fcfa2c23078ec7c1186ecc828a168fae3034ec",
        "manifest": "run1/clips/clip_02_64_85_manifest.json", "idx": 1,
        "description": "We explore the myth that a black hole will instantly pull you in and reveal that you can safely "
                       "approach within just tens of miles.",
        "hashtags": ["#blackholes", "#myths", "#gravity", "#spacefacts", "#shorts"]},
    "neptune_clip_01_0_29": {
        "v": "9a4b58c648", "sha256": "4d8a81172012e08676a4ee9b35576e309ebe3f93ca275e8b829689eef21e57a5",
        "manifest": "run3-neptune/clips/clip_01_0_29_manifest.json", "idx": 0,
        "description": "The video opens with a vivid description of Neptune's massive storms and then reveals a dark "
                       "vortex that mirrors Jupiter's famous Great Red Spot.",
        "hashtags": ["#neptune", "#storm", "#vortex", "#space", "#shorts"]},
}


def d_media(media: Path = MEDIA_D, *, strict: bool = False) -> tuple[dict, list[str]]:
    """The words that belong to D's footage, from its manifests (or the NASA fallback for the NASA files), and what is
    missing. strict (D as the home page) raises on anything missing; otherwise the gaps are returned to warn about,
    and the page leaves those words out rather than borrowing another film's."""
    media = Path(media)
    out: dict = {"credit": None, "alts": {}, "source": None, "packages": {}}
    gaps: list[str] = []
    film_file = media / "film.json"
    if film_file.is_file():
        film = json.loads(film_file.read_text(encoding="utf-8"))
        nasa = {name: cam["packs"][0]["v"] for name, cam in film.get("cams", {}).items()} == NASA_FILM["packs"]
        out["credit"] = film.get("credit") or (NASA_FILM["credit"] if nasa else None)
        out["alts"] = dict(film.get("alts") or (NASA_FILM["alts"] if nasa else {}))
        out["source"] = film.get("source") or (NASA_FILM["source"] if nasa else None)
        # A credit line is optional (owner, 2026-11-29: a "used with permission" line on the page invites doubt).
        if sorted(out["alts"]) != ["1", "2", "3"] or not all(str(a).strip() for a in out["alts"].values()):
            gaps.append('film.json needs "alts" for its three stills ("1", "2", "3")')
        if not out["source"]:
            gaps.append("film.json has no \"source\"")
    else:
        gaps.append("there is no film.json")
    shorts_file = media / "shorts.json"
    if shorts_file.is_file():
        for short in json.loads(shorts_file.read_text(encoding="utf-8"))["shorts"]:
            sid = short.get("id", "?")
            fallback = NASA_SHORTS.get(sid)
            if short.get("description") and short.get("hashtags"):
                out["packages"][sid] = {"description": short["description"], "hashtags": list(short["hashtags"]),
                                        "idx": int(short.get("idx", 0))}
            elif fallback and fallback["v"] == short.get("v"):
                out["packages"][sid] = {k: fallback[k] for k in ("description", "hashtags", "idx")}
            else:
                gaps.append(f"shorts.json: {sid} has no \"description\" and \"hashtags\" (its publish package)")
    else:
        gaps.append("there is no shorts.json")
    if gaps and strict:
        raise ValueError("direction D's footage is missing its words (saas/web/static/media/d/): " + "; ".join(gaps))
    return out, gaps


def d_extras(media: Path = MEDIA_D, *, strict: bool = False, home: bool = False) -> dict:
    """Everything d.html needs beyond redesign.context, for every render of it: the upload caps, the footage's words
    and whether this is the home page (indexable) or a preview (noindex)."""
    from saas.config import settings

    words, gaps = d_media(media, strict=strict)
    for gap in gaps:
        print(f"warning: D preview: {gap}; that text is left out", file=sys.stderr)
    return {"d_uploads": d_uploads(int(settings.max_file_mb)), "d_media": words, "d_home": home}

GA4_ID = re.compile(r"^G-[A-Z0-9]{4,20}$")
CLARITY_ID = re.compile(r"^[a-z0-9]{6,20}$", re.IGNORECASE)
GOOGLE_VERIFICATION = re.compile(r"^[0-9A-Za-z_-]{20,100}$")  # Search Console's HTML-tag token (its content="...")
# A relative module specifier in any import form: `from "./x.js"`, a bare `import "./x.js"` statement and
# `import("./x.js")`. The bare form must start its line: site.js mentions `import "./site.js"` in a comment, and
# rewriting that would make the module's hash depend on itself, so the rewrite never settles.
# Parent paths count too: static/js/editor/*.js import "../api.js", which must carry the same ?v= as the page's
# own api.js or the browser loads a second, unversioned copy that the immutable cache then pins.
# A worker's script counts as an import: `new URL("./film-worker.js", import.meta.url)` (static/js/d/stage.js) is
# versioned like a module, or a changed worker would sit behind the immutable cache.
JS_IMPORT = re.compile(
    r"""((?:\bfrom\s*|^[ \t]*import\s*|\bimport\s*\(\s*|\bnew\s+URL\(\s*)["'])((?:\.\.?/)+(?:[\w.-]+/)*[\w.-]+\.js)(\?v=[0-9a-f]+)?(["'])""",
    re.MULTILINE)
# Assets only the signed-in app, its editor and the sign-in pages load (paths relative to saas/web/static). The app
# serves them itself on its own origin (edge-app/pages/), so they are NOT published with the site, and no app or
# sign-in PAGE is ever exported either. css/app.css is not app-only: the exported 404.html (errors/404.html) is styled
# with it.
APP_ONLY = re.compile(r"^(css/editor\.css|js/(?:api|auth)\.js|js/app-[\w-]+\.js|js/editor/.+)$")
# Media only the landing directions use (static/media/d: D's film and the Shorts, ~13 MB for both cameras, a visitor
# loading one camera's film and the Shorts; static/media/e: E's screenshots of the app). Exported with --previews, or
# for the home page that uses it: D takes media/d/, E media/e/ and D's Shorts and stills without the film (its frame
# packs and film.json). The classic site never carries any of it.
PREVIEW_ONLY = re.compile(r"^media/[de]/")
HOME_MEDIA = {"d": re.compile(r"^media/d/"), "e": re.compile(r"^media/(?:e/|d/(?!film\.json$)[^/]+(?<!\.bin)$)")}


def app_only(rel: str) -> bool:
    return bool(APP_ONLY.match(rel))


# The app is not on this site: it has its own origin (edge-app/pages/), set in one place, edge-app/app-origin.json.
APP_ORIGIN_FILE = ROOT / "edge-app" / "app-origin.json"
# A link into the app in a rendered page: href="/login", "/signup?...", "/app...", "/auth/...". Not "/apple-...".
APP_LINK = re.compile(r'(\bhref=")(/(?:login|signup|app|auth)(?:[/?#][^"]*)?)(")')


def default_app_url() -> str:
    project = json.loads(APP_ORIGIN_FILE.read_text(encoding="utf-8"))["pages_project"]
    return f"https://{project}.pages.dev"


def app_links(html: str, app_url: str) -> str:
    """Point the page's links into the app (sign in, start free, the Google button) at the app's origin."""
    return APP_LINK.sub(lambda m: f"{m.group(1)}{app_url}{m.group(2)}{m.group(3)}", html)


def is_placeholder_email(address: str) -> bool:
    """Unset, or a reserved example domain (RFC 2606), which nobody can write to."""
    domain = address.strip().lower().rpartition("@")[2]
    return not domain or domain in ("example.com", "example.org", "example.net") or domain.endswith(".example")


def _saas():
    """Import the shared templates without touching a database or the owner's env files."""
    os.environ.setdefault("SAAS_ENV_FILE", "")
    os.environ.setdefault("SAAS_DATABASE_URL", "sqlite://")
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from saas.templating import templates
    from saas.web import routes

    return templates, routes


def headers_file() -> str:
    # No Content-Security-Policy here: functions/_middleware.js sets it per response with a nonce, and a second
    # policy from this file would be enforced as well, blocking Turnstile, GA and Clarity.
    return "\n".join([
        "/*",
        "  X-Content-Type-Options: nosniff",
        "  X-Frame-Options: DENY",
        "  Referrer-Policy: strict-origin-when-cross-origin",
        "  Permissions-Policy: accelerometer=(), camera=(), display-capture=(), geolocation=(), gyroscope=(), "
        "magnetometer=(), microphone=(), midi=(), payment=(), usb=(), serial=(), hid=(), bluetooth=(), "
        "xr-spatial-tracking=(), browsing-topics=(), fullscreen=(self), autoplay=(self), picture-in-picture=(self)",
        "  Cross-Origin-Opener-Policy: same-origin-allow-popups",
        "  Cross-Origin-Resource-Policy: same-site",
        "  X-Permitted-Cross-Domain-Policies: none",
        "  Strict-Transport-Security: max-age=31536000",
        "",
        "/static/*",
        # Pages link CSS/JS as ?v=<content hash>; fonts and icons are versioned by file name.
        "  Cache-Control: public, max-age=31536000, immutable",
        "",
    ])


def routes_file(out: Path) -> str:
    """_routes.json: every published non-HTML file is served without invoking a Function, so it costs nothing against
    the free plan's 100k Function requests a day. HTML pages and the export's own bookkeeping manifests still go
    through functions/_middleware.js (CSP nonce; the middleware answers the manifests with 404, S2)."""
    root_files = {f.name for f in out.iterdir() if f.is_file()}
    exclude = ["/static/*", "/og/*"] + sorted(f"/{name}" for name in root_files
                                     if not name.endswith(".html")
                                     and name not in ("_headers", "_routes.json", MANIFEST, LASTMOD))
    return json.dumps({"version": 1, "include": ["/*"], "exclude": exclude}, indent=2) + "\n"


def _clear_previous(out: Path) -> None:
    manifest = out / MANIFEST
    if not manifest.is_file():
        return
    try:
        previous = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # torn write (#342): treat as no previous manifest, still unlink below
        previous = []
    if not isinstance(previous, list):
        previous = []
    for rel in previous:
        if not isinstance(rel, str):
            continue
        path = (out / rel).resolve()
        if out.resolve() in path.parents and path.is_file():
            path.unlink()
    for folder in sorted((p for p in out.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        if not any(folder.iterdir()):
            folder.rmdir()
    manifest.unlink()


# Pages an older export wrote before the manifest existed (or before they were dropped), never in anyone's list.
# Only these files are removed, never anything else in the folder or _redirects; empty parent folders go too.
LEGACY_STALE = ("waitlist/thanks/index.html",)


def _clear_legacy(out: Path) -> None:
    out_dir = out.resolve()
    for rel in LEGACY_STALE:
        path = out / rel  # never resolved: unlink a symlink itself, not what it points at
        if path.is_symlink() or path.is_file():
            path.unlink()
            folder = path.parent
            while folder.resolve() != out_dir and out_dir in folder.resolve().parents and not any(folder.iterdir()):
                folder.rmdir()
                folder = folder.parent


def exported_asset(out: Path):
    """asset() for the export: '/static/x.css' -> '/static/x.css?v=<hash of the exported bytes>'.

    Hashing what is published, not the source, matters for JS: an exported module's import lines change
    when the module it imports changes, and /static/* is cached as immutable."""
    def asset(url: str) -> str:
        f = out / url.lstrip("/")
        if url.startswith("/static/") and f.is_file():
            return f"{url}?v={hashlib.sha256(f.read_bytes()).hexdigest()[:10]}"
        return url

    return asset


def _copy_static(src: Path, dst: Path, previews: bool = False, landing: str = "classic") -> list[Path]:
    """saas/web/static -> <out>/static. A module's imports carry the same ?v= the pages use for that module,
    so the page's <script> and another module's import are one URL, evaluated once."""
    written = []
    home = HOME_MEDIA.get(landing)
    for f in sorted(src.rglob("*")):
        if not f.is_file() or f.suffix == ".md" or "__pycache__" in f.parts:
            continue
        rel = f.relative_to(src).as_posix()
        if PREVIEW_ONLY.match(rel) and not previews and not (home and home.match(rel)):
            continue
        if app_only(rel):
            continue
        target = dst / f.relative_to(src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f, target)
        written.append(target)
    asset = exported_asset(dst.parent)
    modules = [t for t in written if t.suffix == ".js"]
    for _ in range(len(modules) + 1):  # rewrite until stable: a dependency's hash settles before its importers'
        changed = False
        for js in modules:
            text = js.read_text(encoding="utf-8")

            def versioned(m: re.Match, here: Path = js) -> str:
                url = "/" + (here.parent / m.group(2)).resolve().relative_to(dst.parent.resolve()).as_posix()
                return m.group(1) + m.group(2) + asset(url)[len(url):] + m.group(4)

            new = JS_IMPORT.sub(versioned, text)
            if new != text:
                js.write_text(new, encoding="utf-8", newline="\n")
                changed = True
        if not changed:
            break
    return written


def search_layer(rendered: list[tuple[str, Path, dict, str]], env, *, brand: str, public_url: str,
                 email: str = "", copies: list[tuple[str, Path, dict, str]] = ()) -> tuple[list[str], dict[str, str],
                                                                                        dict[str, dict]]:
    """What search engines and AI assistants read, from the pages as rendered (saas/web/seo.py): each indexable page
    gets its JSON-LD (its file is rewritten), and back come the sitemap's paths, llms.txt / llms-full.txt and every
    indexable page as read_page() reads it. `copies` (India's rupee copies, served at the same URLs) get their own
    JSON-LD, with their own prices, and nothing else: the sitemap and llms files are the root copy's."""
    from saas.web import seo

    pages = [(path, target, ctx, html, seo.read_page(html)) for path, target, ctx, html in rendered]
    pages = [p for p in pages if not p[4]["noindex"]]
    home = next(p for p in pages if p[0] == "/")
    site = seo.site_info(brand=brand, public_url=public_url, description=home[4]["description"], email=email)
    home_offers: list[dict] = []
    catalog_offers: list[dict] = []
    for path, target, ctx, html, page in pages:
        if not page["canonical"]:
            raise ValueError(f"{path} has no canonical URL")
        found = seo.offers(ctx, page["text"])
        if path == "/":
            home_offers = found
        catalog_offers += [o for o in found if o["kind"] == "catalog" and o not in catalog_offers]
        data = seo.graph(page, site, home=path == "/", page_offers=found)
        target.write_text(seo.with_structured_data(html, data), encoding="utf-8", newline="\n")
    for path, target, ctx, html in copies:
        page = seo.read_page(html)
        if not page["noindex"]:
            data = seo.graph(page, site, home=path == "/", page_offers=seo.offers(ctx, page["text"]))
            target.write_text(seo.with_structured_data(html, data), encoding="utf-8", newline="\n")
    summary = seo.summary_text(env.get_template("partials/seo/summary.html").render(home[2]))
    read = [p[4] for p in pages]
    llms = {"llms.txt": seo.llms_txt(site, read, summary=summary, home=home[4],
                                     home_offers=home_offers + catalog_offers),
            "llms-full.txt": seo.llms_full_txt(site, read)}
    return [p[0] for p in pages], llms, {p[0]: p[4] for p in pages}


LASTMOD = ".sitemap-lastmod.json"  # each page's text hash and the day it last changed, kept between exports


def og_card_path(path: str, ctx: dict) -> str | None:
    """Where a page's own share card goes, or None for the site's card (/og.png): the home page, pages that are not
    indexed, and the Hindi page (the card's faces have no Devanagari)."""
    if path in ("/", "/404") or ctx.get("page_lang", "en") != "en":
        return None
    return f"/og/{path.strip('/').replace('/', '-')}.png"


def export(out: Path, *, brand: str, public_url: str, support_email: str = "", ga4: str = "", clarity: str = "",
           previews: bool = False, app_url: str | None = None,
           landing: str = "classic", google_verification: str = "") -> list[Path]:
    """Write the site to `out` and return every file written. previews=True adds the landing directions;
    landing="d" or "e" makes that direction the home page (and publishes the media it uses)."""
    landing = landing_choice(landing)
    if previews and Path(out).resolve() == DEFAULT_OUT.resolve():
        raise ValueError(f"previews are never written to {DEFAULT_OUT}; pass --out with a scratch folder")
    brand, public_url = brand.strip(), public_url.strip().rstrip("/")
    ga4, clarity = ga4.strip(), clarity.strip()
    # One token per Search Console property owner, comma-separated; each gets its own tag.
    google_tokens = google_verification.replace(",", " ").split()
    if not brand:
        raise ValueError("SAAS_BRAND_NAME is empty")
    if not re.match(r"^https?://[^\s/]+", public_url):
        raise ValueError(f"SAAS_PUBLIC_URL must be an absolute URL, got {public_url!r}")
    app_url = (app_url or default_app_url()).strip().rstrip("/")
    if not re.match(r"^https?://[^\s/\"]+$", app_url):
        raise ValueError(f"SAAS_APP_URL must be an origin like https://doomscroller-app.pages.dev, got {app_url!r}")
    for value, pattern, name in ((ga4, GA4_ID, "GA4_MEASUREMENT_ID"), (clarity, CLARITY_ID, "CLARITY_PROJECT_ID"),
                                 *((t, GOOGLE_VERIFICATION, "SAAS_GOOGLE_SITE_VERIFICATION") for t in google_tokens)):
        if value and not pattern.match(value):
            raise ValueError(f"{name} does not look right: {value!r}")

    templates, routes = _saas()
    env = templates.env
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        previous_lastmod = json.loads((out / LASTMOD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous_lastmod = {}
    if not isinstance(previous_lastmod, dict):
        previous_lastmod = {}
    _clear_previous(out)
    _clear_legacy(out)

    if landing == "d":
        d_media(strict=True)  # before anything is written: the home page never ships footage without its words
    written = _copy_static(routes.STATIC_DIR, out / "static", previews=previews, landing=landing)
    from saas.config import settings

    overrides = {"brand_name": brand, "public_url": public_url, "turnstile_site_key": "",
                 "support_email": support_email or env.globals.get("support_email", ""),
                 "asset": exported_asset(out), "google_site_verification": google_tokens}
    cards: dict[str, Path] = {}  # a page's share card -> the page it is drawn from
    saved = {key: env.globals.get(key) for key in overrides}
    env.globals.update(overrides)
    try:
        from saas.web import policy, redesign

        pages = [(LANDINGS[landing] if path == "/" else template, file, path) for template, file, path in PAGES]
        rendered: list[tuple[str, Path, dict, str]] = []  # the site's own pages (never the previews), as written
        copies: list[tuple[str, Path, dict, str]] = []  # the same pages in the other currencies
        # Every page once per currency: dollars at the root (every country, and an unknown one), rupees under /inr/,
        # which the edge serves India in place of the root page (edge/functions/_middleware.js). Search engines read
        # the root copy: the sitemap, share cards and structured data are built from it alone.
        for currency in site_content.SITE_CURRENCIES:
            prefix = "" if currency == site_content.SITE_CURRENCIES[0] else f"{currency.lower()}/"
            for template, file, path in pages + (PREVIEWS if previews and not prefix else []):
                ctx = routes.common_context(path, public_url)
                ctx.update(currency=currency, policy=policy.for_currency(currency))
                if template.startswith("redesign/"):
                    ctx.update(routes.landing_context(pricing=None, static=True))
                    ctx.update(redesign.context(routes.STATIC_DIR, exported_asset(out), currency))
                    if template == "redesign/d.html":
                        ctx.update(d_extras(strict=path == "/", home=path == "/"))
                    elif template == "redesign/e.html":
                        ctx.update(redesign.e_context(brand, currency), e_home=path == "/")
                ctx.update(static_export=True, analytics={"ga4": ga4, "clarity": clarity})
                if template == "landing.html":
                    ctx.update(routes.landing_context(pricing=None, static=True))  # no prices before launch
                elif template == "pricing.html":
                    # The published catalog in this copy's currency. The home page quotes the same catalog, so the
                    # two pages can never disagree on price.
                    ctx.update(routes.pricing_context(pricing=routes.normalise_catalog(
                        json.loads(routes.SEED_CATALOG.read_text(encoding="utf-8")), currency)))
                elif template.startswith("legal/"):
                    ctx.update(routes.legal_context(template[len("legal/"):-len(".html")]))
                elif template.startswith("pages/"):
                    # D's Shorts and stills only where this export publishes static/media/d/
                    ctx.update(site_content.page_context(path, brand=brand, public_url=public_url, static=True,
                                                         with_media=previews or landing != "classic",
                                                         static_dir=routes.STATIC_DIR, asset=exported_asset(out),
                                                         currency=currency))
                if path in site_content.HREFLANG_PAGES:  # the Hindi page and its English counterpart, the home page
                    ctx["hreflang"] = site_content.hreflang(public_url)
                target = out / prefix / file
                card = og_card_path(path, ctx) if (template, file, path) in pages else None
                if card:
                    ctx["og_image"] = f"{public_url}{card}"
                    if not prefix:
                        cards[card] = target
                target.parent.mkdir(parents=True, exist_ok=True)
                html = app_links(env.get_template(template).render(ctx), app_url)
                target.write_text(html, encoding="utf-8", newline="\n")
                written.append(target)
                if (template, file, path) in pages:
                    (copies if prefix else rendered).append((path, target, ctx, html))
        email = overrides["support_email"]
        indexable, llms, read = search_layer(rendered, env, brand=brand, public_url=public_url,
                                             email="" if is_placeholder_email(email) else email, copies=copies)
    finally:
        env.globals.update(saved)

    from saas.web import seo

    dates = seo.lastmod(read, previous_lastmod, datetime.now(timezone.utc).date().isoformat())
    titles = {target: seo.read_page(target.read_text(encoding="utf-8"))["title"] for target in cards.values()}
    extras = {
        "favicon.ico": (routes.STATIC_DIR / "icons" / "favicon.ico").read_bytes(),
        "og.png": routes.og_png(brand),
        **{card.lstrip("/"): routes.og_png(brand, re.sub(rf"\s*\|\s*{re.escape(brand)}$", "", titles[target]))
           for card, target in cards.items()},
        "site.webmanifest": json.dumps(routes.manifest_body(brand), indent=2).encode(),
        "robots.txt": routes.robots_txt(public_url).encode(),
        "sitemap.xml": routes.sitemap_xml(public_url, indexable, {p: d for p, (_h, d) in dates.items()}).encode(),
        LASTMOD: json.dumps(dates, indent=0, sort_keys=True).encode(),
        **{name: text.encode() for name, text in llms.items()},
        "_headers": headers_file().encode(),
    }
    for name, data in extras.items():
        (out / name).parent.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(data)
        written.append(out / name)
    (out / "_routes.json").write_text(routes_file(out), encoding="utf-8")
    written.append(out / "_routes.json")
    (out / MANIFEST).write_text(json.dumps(sorted(p.relative_to(out).as_posix() for p in written), indent=0),
                                encoding="utf-8")
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"output folder (default {DEFAULT_OUT})")
    parser.add_argument("--allow-placeholder", action="store_true",
                        help="build even though SAAS_SUPPORT_EMAIL is unset or an example address (preview only)")
    parser.add_argument("--previews", action="store_true",
                        help="also write the landing directions to preview/{a,b,c,d,e}/ (scratch --out only)")
    parser.add_argument("--landing", default=None,
                        help="the home page: classic (default), d or e; overrides SAAS_LANDING")
    args = parser.parse_args(argv)
    support = os.environ.get("SAAS_SUPPORT_EMAIL", "").strip()
    if is_placeholder_email(support) and not args.allow_placeholder:
        print("error: SAAS_SUPPORT_EMAIL is unset or an example address, so every page would show a contact address "
              "nobody reads. Set it, or pass --allow-placeholder for a preview build.", file=sys.stderr)
        return 2
    try:
        files = export(
            args.out,
            brand=os.environ.get("SAAS_BRAND_NAME", "doomscroller"),
            public_url=os.environ.get("SAAS_PUBLIC_URL", DEFAULT_PUBLIC_URL),
            support_email=support,
            ga4=os.environ.get("GA4_MEASUREMENT_ID", ""),
            clarity=os.environ.get("CLARITY_PROJECT_ID", ""),
            app_url=os.environ.get("SAAS_APP_URL", "").strip() or None,
            google_verification=os.environ.get("SAAS_GOOGLE_SITE_VERIFICATION", ""),
            previews=args.previews,
            landing=args.landing if args.landing is not None else os.environ.get("SAAS_LANDING", ""),
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    pages = [f for f in files if f.suffix == ".html"]
    print(f"wrote {len(files)} files ({len(pages)} pages) to {args.out}")
    home = landing_choice(args.landing if args.landing is not None else os.environ.get("SAAS_LANDING", ""))
    print(f"home page: {'the classic landing page' if home == 'classic' else 'direction ' + home.upper()} "
          f"(SAAS_LANDING={home})")
    if is_placeholder_email(support):
        print("warning: --allow-placeholder: pages show a placeholder contact address; do not ship this build",
              file=sys.stderr)
    if not os.environ.get("SAAS_LEGAL_EFFECTIVE_DATE", "").strip():
        print("note: SAAS_LEGAL_EFFECTIVE_DATE not set; the legal pages are dated today", file=sys.stderr)
    for name in ("GA4_MEASUREMENT_ID", "CLARITY_PROJECT_ID"):
        if not os.environ.get(name, "").strip():
            print(f"note: {name} not set; that snippet is left out", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
