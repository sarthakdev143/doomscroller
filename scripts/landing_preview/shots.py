"""Screenshots of a list of the static site's pages, for review (landing-preview.yml, job "shots").

Drives Google Chrome against an exported site served by scripts/landing_preview/serve.py (the production CSP), at
1440x900 and 390x844 (2x, touch). Each page is saved at the fold (PNG), as a full page (JPEG, so a long page stays a
few MB), and as up to --slices screens down the page (PNG), so a review can read the words; on each viewport one
question is also opened, to show the answer state. report.json lists, per page and viewport, console errors, failed
requests, the number of <h1>, sideways overflow (the page wider than the window, or a box that scrolls sideways
that is not a shelf marked data-hscroll) and the page's height, so a broken page shows up even when its picture
looks fine.

    python scripts/landing_preview/shots.py --base http://127.0.0.1:8080 --out shots --pages /alternatives/opus-clip/,/hi/
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

VIEWPORTS = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1},
    "phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
              "has_touch": True},
}

OVERFLOW = """() => {
  const W = document.documentElement.clientWidth;
  const name = (n) => n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
    [...n.classList].slice(0, 3).map((c) => '.' + c).join('');
  const scrollers = [];
  const wide = [];
  for (const n of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(n);
    if (cs.display === 'none' || cs.visibility === 'hidden') continue;
    if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && n.scrollWidth > n.clientWidth + 1) {
      scrollers.push({ box: name(n), by: n.scrollWidth - n.clientWidth, shelf: n.closest('[data-hscroll]') !== null });
    }
    const r = n.getBoundingClientRect();
    if (r.width > 0 && r.right > W + 1) {
      let clipped = false;
      for (let p = n.parentElement; p && p !== document.body; p = p.parentElement) {
        if (getComputedStyle(p).overflowX !== 'visible') { clipped = true; break; }
      }
      if (!clipped) wide.push({ box: name(n), right: Math.round(r.right), width: W });
    }
  }
  return { page: document.documentElement.scrollWidth - W, scrollers, wide: wide.slice(0, 12) };
}"""


def slug(path: str) -> str:
    return path.strip("/").replace("/", "-") or "home"


def shoot(base: str, pages: list[str], out: Path, slices: int) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"pages": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        for kind, opts in VIEWPORTS.items():
            context = browser.new_context(**opts, reduced_motion="no-preference")
            for path in pages:
                page = context.new_page()
                errors: list[str] = []
                failed: list[str] = []
                page.on("console", lambda m, e=errors: e.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda exc, e=errors: e.append(str(exc)))
                page.on("requestfailed", lambda r, f=failed: f.append(f"{r.url} {r.failure}"))
                entry: dict = {"path": path, "kind": kind}
                try:
                    res = page.goto(base.rstrip("/") + path, wait_until="networkidle", timeout=45_000)
                    entry["status"] = res.status if res else None
                    page.evaluate("() => document.fonts.ready")
                    page.wait_for_timeout(300)
                    name = f"{slug(path)}-{kind}"
                    page.screenshot(path=str(out / f"{name}-fold.png"))
                    height = page.evaluate("() => document.documentElement.scrollHeight")
                    film = page.locator("footer.d-foot").count() > 0  # direction D: its film is the recording's job
                    if film:
                        # only its footer here (the content pages' index lives there): the page itself is recorded
                        loader = page.locator("[data-d-loader]")
                        if loader.count():  # the film's loader covers the page until its frames are in
                            loader.wait_for(state="hidden", timeout=90_000)
                        foot = page.locator("footer.d-foot")
                        foot.scroll_into_view_if_needed()
                        page.wait_for_timeout(400)
                        foot.screenshot(path=str(out / f"{name}-footer.png"))
                    else:
                        page.screenshot(path=str(out / f"{name}-full.jpg"), full_page=True, type="jpeg", quality=80)
                        step = opts["viewport"]["height"]
                        for i in range(min(slices, max(1, -(-height // step)))):
                            page.evaluate(f"() => window.scrollTo(0, {i * step})")
                            page.wait_for_timeout(120)
                            page.screenshot(path=str(out / f"{name}-s{i + 1:02d}.png"))
                    # the first question opened (set in the DOM: a click can land on the sticky header)
                    opened = page.evaluate("""() => {
                      const d = document.querySelector('[data-track-section="faq"] details');
                      if (!d) return false;
                      d.open = true;
                      d.scrollIntoView({ block: 'center' });
                      return true;
                    }""")
                    if opened:
                        page.wait_for_timeout(250)
                        page.screenshot(path=str(out / f"{name}-faq.png"))
                    entry.update(height=height, h1=page.locator("h1").count(), overflow=page.evaluate(OVERFLOW),
                                 lang=page.evaluate("() => document.documentElement.lang"))
                except PlaywrightError as exc:
                    entry["error"] = str(exc)[:2000]
                entry.update(console=errors, failed=failed)
                bad = (entry.get("error") or errors or failed or entry.get("h1") != 1
                       or (entry.get("overflow") or {}).get("page", 0) > 0
                       or (entry.get("overflow") or {}).get("wide")
                       or [s for s in (entry.get("overflow") or {}).get("scrollers", [])
                           if not s["shelf"] and "ct-table-wrap" not in s["box"] and "ct-code" not in s["box"]
                           and s["box"] != "pre"])
                entry["ok"] = not bad
                report["pages"].append(entry)
                print(("ok  " if entry["ok"] else "BAD ") + f"{kind:8} {path}", flush=True)
                page.close()
            context.close()
        browser.close()
    report["ok"] = all(p["ok"] for p in report["pages"])
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pages", required=True, help="comma-separated paths, e.g. /hi/,/docs/api/")
    ap.add_argument("--slices", type=int, default=8, help="screens down each page, at most")
    args = ap.parse_args()
    pages = [("/" + p.strip().strip("/") + "/") if p.strip().strip("/") else "/" for p in args.pages.split(",")
             if p.strip()]
    report = shoot(args.base, list(dict.fromkeys(pages)), Path(args.out), args.slices)
    print("shots:", "all clean" if report["ok"] else "SOME PAGES NEED A LOOK (report.json)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
