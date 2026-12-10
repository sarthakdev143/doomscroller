"""What search engines and AI assistants read about the marketing site, built by the static export from the pages it
has just rendered (scripts/saas_export_static.py), so nothing here restates a page by hand:

- JSON-LD, one @graph per indexable page: Organization, WebSite, WebPage and BreadcrumbList; SoftwareApplication with
  the Offers that page shows; FAQPage from that page's own questions;
- robots.txt: every crawler, the AI assistants named, may read the marketing pages; the app's paths stay closed;
- sitemap.xml: every indexable page the export wrote, and nothing else;
- llms.txt and llms-full.txt (https://llmstxt.org): the site's summary, prices and questions, then every page as text.

Contracts with the templates (tests/saas/test_web_seo.py):
- a page is indexable unless its head carries <meta name="robots" content="noindex...">;
- questions are the <details> inside an element with data-track-section="faq": the <summary> is the question, the
  rest of the <details> the answer;
- a price becomes an Offer only when the page's own text shows it: D's "<per_minute> a minute" (redesign.d_context),
  the free tier's "<n> Shorts", and /pricing's plans (on sale only) and packs from its catalog; all without tax.
"""
from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

# Crawlers that read pages for AI assistants, by their published user-agent tokens. Each gets its own group in
# robots.txt: a named group replaces "*" for that crawler, so every group repeats the app's Disallow lines.
AI_CRAWLERS = (
    "GPTBot", "OAI-SearchBot", "ChatGPT-User",  # OpenAI: training, ChatGPT search, a user's request
    "ClaudeBot", "Claude-SearchBot", "Claude-User",  # Anthropic
    "PerplexityBot", "Perplexity-User",  # Perplexity
    "Google-Extended",  # Gemini (a robots.txt token; Googlebot itself is "*")
    "Applebot-Extended",  # Apple Intelligence (a token; Applebot is "*")
    "CCBot",  # Common Crawl, which many models train on
    "Amazonbot", "meta-externalagent", "DuckAssistBot", "MistralAI-User",
)
# The app's paths. They live on the app's own origin, and the site redirects them there (functions/_lib/app.js).
APP_PATHS = ("/app", "/api/", "/admin", "/auth/")
# The rupee copy of every page (/inr/...), served to India at the root URL by the edge (functions/_middleware.js),
# never linked and not in the sitemap, and each copy canonicalised to its root page: keeping crawlers out of the copy
# leaves one indexable URL per page (making the rupee copy rank instead needs a full hreflang set, a project of its own).
CURRENCY_COPIES = ("/inr/",)

_SYMBOLS = {"₹": "INR", "$": "USD", "€": "EUR", "£": "GBP"}


# ---- robots.txt and sitemap.xml -----------------------------------------------------------------------------------

def robots_txt(public_url: str) -> str:
    base = public_url.rstrip("/")
    closed = [f"Disallow: {p}" for p in (*APP_PATHS, *CURRENCY_COPIES)]
    lines = ["User-agent: *", *closed, ""]
    # Disallow before Allow: Google reads the longest match, but some parsers take the first rule that matches.
    lines += [f"User-agent: {bot}" for bot in AI_CRAWLERS] + [*closed, "Allow: /", ""]
    lines += [f"Sitemap: {base}/sitemap.xml", ""]
    return "\n".join(lines)


def sitemap_xml(public_url: str, paths: list[str], lastmod: dict[str, str] | None = None) -> str:
    base = public_url.rstrip("/")
    lastmod = lastmod or {}
    urls = "".join(f"<url><loc>{base}{path}</loc>" + (f"<lastmod>{lastmod[path]}</lastmod>" if path in lastmod else "")
                   + "</url>" for path in paths)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'


def lastmod(pages: dict[str, dict], previous: dict, today: str) -> dict[str, list[str]]:
    """Each page's [text hash, date it last changed]: the previous export's date while the page's words are the same,
    else today. pages: path -> read_page(); previous: the last export's result."""
    out = {}
    for path, page in pages.items():
        words = json.dumps([page["title"], page["description"], page["blocks"]], ensure_ascii=False)
        digest = hashlib.sha256(words.encode()).hexdigest()[:16]
        old = previous.get(path)
        out[path] = old if isinstance(old, list) and len(old) == 2 and old[0] == digest else [digest, today]
    return out


# ---- reading a rendered page --------------------------------------------------------------------------------------

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# Not text a reader is given: controls, media, the waitlist form, navigation, and anything the page hides or marks
# decorative.
_SKIP = {"script", "style", "noscript", "template", "svg", "canvas", "video", "audio", "picture", "iframe", "button",
         "form", "select", "textarea", "nav", "aside"}
_SKIP_ROLES = {"progressbar", "status", "slider", "alert"}
_BLOCKS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "dt", "dd", "tr", "summary", "figcaption", "caption",
           "blockquote", "label", "output", "div", "section", "article", "header", "footer", "ul", "ol", "dl",
           "table", "thead", "tbody", "details", "figure", "main"}


class _Page(HTMLParser):
    """The page's language; the head's title, description, canonical and robots; the <main>'s text as Markdown
    blocks (a <pre> as a fenced block, its lines kept); its questions."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = self.description = self.canonical = self.robots = self.lang = ""
        self._pre = 0
        self.blocks: list[str] = []
        self.faq: list[tuple[str, str]] = []
        self._stack: list[tuple[str, bool, bool]] = []  # (tag, skipping, in a faq section)
        self._in_title = False
        self._main = 0
        self._buf: list[str] = []
        self._cells: list[str] | None = None
        self._q: list[str] | None = None  # the open <details>' question and answer
        self._a: list[str] | None = None
        self._in_summary = False

    @property
    def _skipping(self) -> bool:
        return bool(self._stack) and self._stack[-1][1]

    @property
    def _faq(self) -> bool:
        return bool(self._stack) and self._stack[-1][2]

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "html":
            self.lang = a.get("lang", "")
        if tag == "title":
            self._in_title = True
        elif tag == "meta" and a.get("name") == "description":
            self.description = a.get("content", "")
        elif tag == "meta" and a.get("name") == "robots":
            self.robots = a.get("content", "")
        elif tag == "link" and a.get("rel") == "canonical":
            self.canonical = a.get("href", "")
        if tag in _VOID:
            if tag == "br":
                self._text(" ")
            return
        skip = self._skipping or tag in _SKIP or a.get("aria-hidden") == "true" or "hidden" in a \
            or a.get("role") in _SKIP_ROLES
        faq = self._faq or a.get("data-track-section") == "faq"
        self._stack.append((tag, skip, faq))
        if tag == "main":
            self._main += 1
        if skip or not self._main:
            return
        if tag in ("td", "th"):
            self._flush_cell()
        elif tag in _BLOCKS or tag == "pre":
            self._flush()
            if tag == "tr":
                self._cells = []
            elif tag == "pre":
                self._pre += 1
        if tag == "details" and faq:
            self._q, self._a = [], []
        elif tag == "summary" and self._q is not None:
            self._in_summary = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in _VOID or not any(t == tag for t, _s, _f in self._stack):
            return
        while self._stack:
            open_tag, skip, _faq = self._stack.pop()
            if not skip and self._main:
                self._close(open_tag)
            if open_tag == "main":
                self._main -= 1
            if open_tag == tag:
                break

    def _close(self, tag: str) -> None:
        if tag in ("td", "th"):
            self._flush_cell()
        elif tag == "tr":
            cells = [c for c in (self._cells or []) if c]
            self._cells = None
            if cells:
                self.blocks.append(" | ".join(cells))
        elif tag == "pre":
            self._flush(tag)
            self._pre -= 1
        elif tag in _BLOCKS:
            self._flush(tag)
        if tag == "summary":
            self._in_summary = False
        elif tag == "details" and self._q is not None:
            q, a = _clean("".join(self._q)), _clean("".join(self._a or []))
            if q and a:
                self.faq.append((q, a))
            self._q = self._a = None

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._main and not self._skipping:
            self._text(data)

    def _text(self, data: str) -> None:
        self._buf.append(data)
        if self._q is not None:
            (self._q if self._in_summary else self._a).append(data)

    def _flush_cell(self) -> None:
        if self._cells is not None:
            self._cells.append(_clean("".join(self._buf)))
            self._buf = []

    def _flush(self, tag: str = "") -> None:
        if tag == "pre":  # code keeps its lines, fenced as Markdown
            code = "".join(self._buf).strip("\n")
            self._buf = []
            if code.strip():
                self.blocks.append(f"```\n{code}\n```")
            return
        text = _clean("".join(self._buf))
        self._buf = []
        if not text:
            return
        if self._cells is not None:
            self._cells.append(text)
            return
        if re.fullmatch(r"h[1-6]", tag):
            text = "#" * (int(tag[1]) + 1) + " " + text  # under the page's own "# title"
        elif tag == "li":
            text = f"- {text}"
        elif tag in ("dt", "summary"):
            text = f"**{text}**"
        self.blocks.append(text)


def _clean(text: str) -> str:
    return " ".join(text.split())


def read_page(html: str) -> dict:
    """What a crawler that runs no script takes from one rendered page."""
    page = _Page()
    page.feed(html)
    page.close()
    return {
        "lang": page.lang or "en",
        "title": _clean(page.title),
        "description": _clean(page.description),
        "canonical": page.canonical,
        "noindex": "noindex" in page.robots.lower(),
        "blocks": page.blocks,
        "faq": page.faq,
        "text": " ".join(b.lstrip("#-* ").strip("*") for b in page.blocks),
    }


# ---- offers -------------------------------------------------------------------------------------------------------

def offers(ctx: dict, text: str) -> list[dict]:
    """The prices this page shows, as offers: the free tier (when its "<n> Shorts" is on the page) and D's price per
    source minute (when that figure is). A price the page does not show is never stated."""
    from .content import site_currency

    if ctx.get("legal_slug"):
        return []  # the legal pages describe the free tier; they are not where it is offered
    d = ctx.get("d") or {}
    free = d.get("free") or {"shorts": ctx.get("free_shorts"), "minutes": ctx.get("free_minutes")}
    found: list[dict] = []
    per_minute = d.get("per_minute") or ""
    currency = _SYMBOLS.get(per_minute[:1]) if per_minute else None
    if free.get("shorts") and re.search(rf"\b{free['shorts']} Shorts\b", text) and "free" in text.lower():
        what = f"Your first {free['shorts']} Shorts or {free['minutes']} minutes of video"
        found.append({"kind": "free", "price": "0", "currency": currency or site_currency(ctx.get("currency")), "name": "Free",
                      "description": f"{what}.", "summary": f"Free: {what[0].lower()}{what[1:]}"})
    # the exact figure anywhere on the page (the home page says "under 1¢" in words and shows it in its bars)
    if per_minute and currency and re.search(re.escape(per_minute) + r"(?![\d.,])", text):
        found.append({"kind": "per_minute", "price": per_minute[1:], "currency": currency,
                      "name": "Per minute of source video", "summary": f"{per_minute} a minute of source video"})
    # The catalog's plans (only those on sale: routes.normalise_catalog) and packs, as /pricing lists them.
    pricing = ctx.get("pricing") or {}
    plans = pricing.get("plans") or []
    sold = [(f"{p['name']} plan, monthly", p["price_label"], "P1M", f"{p['credits']:,} minutes a month") for p in plans]
    sold += [(f"{p['name']} plan, yearly", p["year_label"], "P1Y", f"{p['credits']:,} minutes a month")
             for p in plans if p.get("year_label")]
    sold += [(f"{k['name']} pack", k["price_label"], None, "the minutes never expire" if k.get("never_expires") else "")
             for k in pricing.get("packs") or []]
    for name, label, every, what in sold:
        if label and re.search(re.escape(label) + r"(?![\d.,])", text):
            found.append({"kind": "catalog", "price": re.sub(r"[^\d.]", "", label), "currency": pricing["currency"],
                          "name": name, "every": every, "summary": f"{name}: {label}" + (f", {what}" if what else "")})
    return found


def _offer(o: dict) -> dict:
    node = {"@type": "Offer", "name": o["name"], "price": o["price"], "priceCurrency": o["currency"]}
    if o["kind"] == "free":
        node["description"] = o["description"]
        return node
    # Prices are set without GST (saas/web/policy.py), and every page that shows one says so.
    spec = {"@type": "UnitPriceSpecification", "price": o["price"], "priceCurrency": o["currency"],
            "valueAddedTaxIncluded": False}
    if o["kind"] == "per_minute":
        spec["referenceQuantity"] = {"@type": "QuantitativeValue", "value": 1, "unitCode": "MIN",
                                     "unitText": "minute of source video"}
    elif o.get("every"):
        spec["billingDuration"] = o["every"]
    node["priceSpecification"] = spec
    return node


# ---- JSON-LD ------------------------------------------------------------------------------------------------------

def _crumb_name(title: str, brand: str) -> str:
    return re.sub(rf"\s*\|\s*{re.escape(brand)}$", "", title) or title


def graph(page: dict, site: dict, *, home: bool, page_offers: list[dict]) -> dict:
    """One page's structured data. site: brand, public_url, description (the home page's), email, logo."""
    base = site["public_url"].rstrip("/")
    url = page["canonical"]
    org, website, app = f"{base}/#organization", f"{base}/#website", f"{base}/#software"
    organization = {"@type": "Organization", "@id": org, "name": site["brand"], "url": f"{base}/",
                    "logo": {"@type": "ImageObject", "url": f"{base}{site['logo']}", "width": 512, "height": 512}}
    if site.get("email"):
        organization["email"] = site["email"]
    nodes: list[dict] = [
        organization,
        {"@type": "WebSite", "@id": website, "url": f"{base}/", "name": site["brand"],
         "description": site["description"], "publisher": {"@id": org}, "inLanguage": page.get("lang") or "en"},
    ]
    webpage = {"@type": "WebPage", "@id": f"{url}#webpage", "url": url, "name": page["title"],
               "description": page["description"], "isPartOf": {"@id": website},
               "inLanguage": page.get("lang") or "en"}
    nodes.append(webpage)
    if home or page_offers:
        software = {"@type": "SoftwareApplication", "@id": app, "name": site["brand"], "url": f"{base}/",
                    "description": site["description"], "applicationCategory": "MultimediaApplication",
                    "operatingSystem": "Web", "publisher": {"@id": org}}
        if page_offers:
            software["offers"] = [_offer(o) for o in page_offers]
        nodes.append(software)
        webpage["about"] = {"@id": app}
    if not home:
        webpage["breadcrumb"] = {"@id": f"{url}#breadcrumb"}
        nodes.append({"@type": "BreadcrumbList", "@id": f"{url}#breadcrumb", "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": site["brand"], "item": f"{base}/"},
            {"@type": "ListItem", "position": 2, "name": _crumb_name(page["title"], site["brand"]), "item": url}]})
    if page["faq"]:
        nodes.append({"@type": "FAQPage", "@id": f"{url}#faq", "url": url, "isPartOf": {"@id": website},
                      "mainEntity": [{"@type": "Question", "name": q,
                                      "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in page["faq"]]})
    return {"@context": "https://schema.org", "@graph": nodes}


def script_tag(data: dict) -> str:
    """A JSON-LD data block. Never executed, so the CSP does not govern it; <, > and & are escaped so no value can
    close the element."""
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    body = body.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/ld+json">{body}</script>'


def with_structured_data(html: str, data: dict) -> str:
    if html.count("</head>") != 1:
        raise ValueError("a page must have exactly one </head> for its structured data")
    return html.replace("</head>", f"{script_tag(data)}\n</head>", 1)


# ---- llms.txt and llms-full.txt -----------------------------------------------------------------------------------

def llms_txt(site: dict, pages: list[dict], *, summary: str, home: dict, home_offers: list[dict]) -> str:
    """The llms.txt index: the name, the one-line description, the summary, the prices and questions the home page
    shows, then a link to every page (and to llms-full.txt, every page as text)."""
    base = site["public_url"].rstrip("/")
    out = [f"# {site['brand']}", "", f"> {site['description']}", ""]
    if summary:
        out += [summary, ""]
    if home_offers:
        out += ["Prices (tax excluded):", *(f"- {o['summary']}" for o in home_offers), ""]
    if home["faq"]:
        out += ["Questions:", *(f"- {q} {a}" for q, a in home["faq"]), ""]
    out += ["## Pages", ""]
    out += [f"- [{p['title']}]({p['canonical']}): {p['description']}" for p in pages]
    out += ["", "## Optional", "", f"- [Every page as text]({base}/llms-full.txt): the full text of each page above", ""]
    return "\n".join(out)


def llms_full_txt(site: dict, pages: list[dict]) -> str:
    out = [f"# {site['brand']}", "", f"> {site['description']}", ""]
    for p in pages:
        out += ["---", "", f"# {p['title']}", "", f"URL: {p['canonical']}", "", f"> {p['description']}", ""]
        for block in p["blocks"]:
            out += [block, ""]
    return "\n".join(out)


def summary_text(html: str) -> str:
    """The summary partial's paragraph, as plain text (its heading left out)."""
    m = re.search(r"<p\b[^>]*>(.*?)</p>", html, flags=re.S)
    if not m:
        return ""
    from html import unescape

    return _clean(unescape(re.sub(r"<[^>]+>", " ", m.group(1))))


def site_info(*, brand: str, public_url: str, description: str, email: str = "") -> dict[str, Any]:
    return {"brand": brand, "public_url": public_url.rstrip("/"), "description": description, "email": email,
            "logo": "/static/icons/icon-512.png"}
