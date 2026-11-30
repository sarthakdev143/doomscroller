"""Screenshot every signed-in, sign-in and admin screen of the SaaS app for review (app-ui-preview.yml).

Drives Google Chrome (channel "chrome": the clips are H.264) against a server started on a scratch database by
scripts/app_preview/seed.py, at 1440x900 and 390x844 (and the sign-in pages at 1366x768). Each screen is saved at the fold and as a full page, and
report.json lists console errors, failed requests and how long each screen took to settle, so a broken script
shows up even when the picture looks fine. Each screen is also checked for sideways overflow (`overflow` in the
report): the page wider than the window, or a box that scrolls sideways. With --record, the screens that move (the
sign-in film, the dashboards' Shorts, a job walking its stages) are recorded for a few seconds each as .webm.

    python scripts/app_preview/capture.py --base http://127.0.0.1:8765 --seed out/seed.json --out shots [--record]
"""
from __future__ import annotations

import argparse
import json
import shutil
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

VIEWPORTS = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1},
    "phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
              "has_touch": True},
    # a short laptop window, only for the screens marked "laptop": the sign-in words must clear the film there too
    "laptop": {"viewport": {"width": 1366, "height": 768}, "device_scale_factor": 1},
}

# Settled = nothing busy, no skeleton left, fonts in. Pages fetch their data after load.
SETTLED = """() => {
  if (document.querySelector('[aria-busy="true"]')) return false;
  const sk = [...document.querySelectorAll('.skeleton')].filter((n) => n.offsetParent !== null);
  if (sk.length) return false;
  return document.fonts ? document.fonts.status === 'loaded' : true;
}"""


# Sideways overflow: the page itself wider than the window (the bug the owner caught), any box sticking out past
# the window's right edge, and every box that scrolls sideways (fine for a shelf of Shorts someone drags, marked
# data-hscroll; never for a table or a form).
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


def screens(seed: dict) -> list[dict]:
    j, clips = seed["jobs"], seed["clips"]
    s = [
        # signed out: Google-only sign-in, the code step, an ending of the Google round trip, the invite states
        {"name": "auth-login", "path": "/login", "as": None, "laptop": True},
        {"name": "auth-2fa", "path": "/login?mfa=preview-mfa-token&next=/app", "as": None},
        {"name": "auth-error", "path": "/login?error=google_failed", "as": None},
        {"name": "auth-error-invite", "path": "/login?error=invite_required", "as": None, "laptop": True},
        {"name": "auth-signup-waitlist", "path": "/signup", "as": None},
        {"name": "auth-signup-invalid", "path": "/signup?invite=NOPE-NOPE", "as": None, "laptop": True},
        # the app, as an account with history
        {"name": "app-dashboard", "path": "/app", "as": "main"},
        {"name": "app-new", "path": "/app/new", "as": "main"},
        # the file tab mid-upload (state set by hand: the preview has no file to send) and the several-links tab
        {"name": "app-new-upload", "path": "/app/new", "as": "main", "click": "#tab-upload", "eval": """() => {
            const d = document.querySelector('[data-dropzone]');
            d.dataset.state = 'uploading';
            d.style.setProperty('--p', '0.62');
            document.querySelector('[data-upload-progress]').hidden = false;
            document.querySelector('[data-upload-name]').textContent = 'podcast-episode-41.mp4';
            document.querySelector('[data-upload-pct]').textContent = '62%';
            document.querySelector('[data-upload-stats]').textContent = '2.9 GB of 4.7 GB · 21 MB/s · 2 min left';
            const cells = document.querySelector('[data-upload-digits]').children;
            ['0', '6', '2'].forEach((v, i) => { cells[i].textContent = v; });
        }"""},
        {"name": "app-new-batch", "path": "/app/new", "as": "main", "click": "#tab-batch", "eval": """() => {
            document.querySelector('[name=urls]').value = ['https://www.youtube.com/watch?v=6C-xmYnZ_Rc',
              'https://youtu.be/6C-xmYnZ_Rc?t=579'].join(String.fromCharCode(10));
        }"""},
        {"name": "app-job-running", "path": f"/app/jobs/{j['running']}", "as": "main", "settle": False},
        {"name": "app-job-done", "path": f"/app/jobs/{j['done']}", "as": "main"},
        {"name": "app-job-package", "path": f"/app/jobs/{j['done']}", "as": "main",
         "click": "[data-package-toggle]", "wait": "[data-package] [role=tablist]"},
        {"name": "app-job-failed", "path": f"/app/jobs/{j['failed']}", "as": "main"},
        {"name": "app-job-notes", "path": f"/app/jobs/{j['done_b']}", "as": "main"},
        {"name": "app-clips", "path": "/app/clips", "as": "main"},
        {"name": "app-editor", "path": f"/app/clips/{clips[0]}/edit", "as": "main", "settle": False,
         "wait": "[data-edit-state]"},
        {"name": "app-billing", "path": "/app/billing", "as": "main"},
        {"name": "app-settings", "path": "/app/settings", "as": "main"},
        {"name": "app-settings-2fa", "path": "/app/settings", "as": "main", "click": "[data-mfa-start]",
         "wait": "[data-mfa-setup]:not([hidden])"},
        {"name": "app-developers", "path": "/app/developers", "as": "main"},
        {"name": "app-brand", "path": "/app/brand", "as": "main"},
        {"name": "app-menu", "path": "/app", "as": "main", "click": "[data-app-menu]", "only": "phone"},
        # a brand-new account: the first-run states
        {"name": "app-dashboard-empty", "path": "/app", "as": "fresh", "laptop": True},
        {"name": "app-clips-empty", "path": "/app/clips", "as": "fresh"},
        {"name": "app-new-empty", "path": "/app/new", "as": "fresh"},
        # the owner's console (first-party analytics are off by default, so its visitor screens are not there)
        {"name": "admin-overview", "path": "/admin", "as": "admin"},
        {"name": "admin-users", "path": "/admin/users", "as": "admin"},
        {"name": "admin-user", "path": f"/admin/users/{seed['admin_user']}", "as": "admin"},
        {"name": "admin-waitlist", "path": "/admin/waitlist", "as": "admin"},
        {"name": "admin-security", "path": "/admin/security", "as": "admin"},
        {"name": "admin-audit", "path": "/admin/audit", "as": "admin"},
        # the doors: the admin as a customer sees it, and the public waitlist link with a bad token
        {"name": "admin-denied", "path": "/admin", "as": "main"},
        {"name": "waitlist-confirm", "path": "/waitlist/confirm/not-a-real-token", "as": None},
        {"name": "error-404", "path": "/no-such-page", "as": None, "wait_ms": 2200},
    ]
    if seed.get("invite"):
        s.insert(5, {"name": "auth-signup-invited", "path": f"/signup?invite={seed['invite']}", "as": None})
    return s


def shoot(base: str, seed: dict, out: Path, only: str | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"screens": []}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", args=["--autoplay-policy=no-user-gesture-required"])
        for kind, opts in VIEWPORTS.items():
            if only and kind != only:
                continue
            contexts: dict = {}

            def context(account):
                if account not in contexts:
                    ctx = browser.new_context(**opts, locale="en-IN", timezone_id="Asia/Kolkata",
                                              color_scheme="dark", reduced_motion="no-preference")
                    if account and account in seed["cookies"]:
                        ctx.add_cookies([{"name": "sid", "value": seed["cookies"][account], "url": base}])
                    contexts[account] = ctx
                return contexts[account]

            for sc in screens(seed):
                if sc.get("only") and sc["only"] != kind:
                    continue
                if kind == "laptop" and not sc.get("laptop"):
                    continue
                page = context(sc["as"]).new_page()
                errors: list[str] = []
                failed: list[str] = []
                page.on("console", lambda m, e=errors: e.append(m.text) if m.type == "error" else None)
                page.on("pageerror", lambda exc, e=errors: e.append(f"pageerror: {exc}"))
                page.on("requestfailed", lambda r, f=failed: f.append(f"{r.url} {r.failure}")
                        if "/api/t" not in r.url else None)
                started = time.monotonic()
                status = None
                try:
                    resp = page.goto(base + sc["path"], wait_until="load", timeout=30000)
                    status = resp.status if resp else None
                    if sc.get("settle", True):
                        try:
                            page.wait_for_function(SETTLED, timeout=10000)
                        except PlaywrightError:
                            errors.append("did not settle in 10 s (busy or skeleton left)")
                    # The first-visit privacy choice (t.js): decline it once per account, as a returning visitor has.
                    banner = page.locator(".ds-consent button")
                    if sc.get("consent"):
                        page.wait_for_timeout(1200)
                    elif banner.count():
                        banner.first.click(timeout=3000)
                        page.wait_for_timeout(300)
                    if sc.get("follow"):
                        link = page.locator(sc["follow"]).first
                        if link.count():
                            page.goto(base + link.get_attribute("href"), wait_until="load", timeout=30000)
                            page.wait_for_timeout(600)
                        else:
                            errors.append(f"nothing to follow: {sc['follow']}")
                    if sc.get("click"):
                        page.click(sc["click"], timeout=8000)
                    if sc.get("eval"):
                        page.evaluate(sc["eval"])
                    if sc.get("wait"):
                        page.wait_for_selector(sc["wait"], timeout=10000)
                    page.wait_for_timeout(sc.get("wait_ms", 900))  # transitions, posters, the first poll
                except PlaywrightError as exc:
                    errors.append(f"capture: {exc}".splitlines()[0])
                settle_ms = round((time.monotonic() - started) * 1000)
                overflow = None
                try:
                    overflow = page.evaluate(OVERFLOW)
                    loose = [x for x in overflow["scrollers"] if not x["shelf"]]
                    if overflow["page"] > 0 or overflow["wide"] or loose:
                        errors.append(f"overflow: page +{overflow['page']}px, {len(overflow['wide'])} past the edge, "
                                      f"{len(loose)} sideways boxes")
                except PlaywrightError as exc:
                    errors.append(f"overflow check: {exc}".splitlines()[0])
                stem = f"{sc['name']}--{kind}"
                try:
                    page.screenshot(path=str(out / f"{stem}.png"))
                    page.screenshot(path=str(out / f"{stem}-full.png"), full_page=True)
                except PlaywrightError as exc:
                    errors.append(f"screenshot: {exc}".splitlines()[0])
                report["screens"].append({"name": sc["name"], "kind": kind, "path": sc["path"], "status": status,
                                          "final_url": page.url.replace(base, ""), "settle_ms": settle_ms,
                                          "errors": errors, "failed_requests": failed, "overflow": overflow})
                print(f"{stem:42s} {status} {settle_ms:6d} ms  {len(errors)} errors  {len(failed)} failed", flush=True)
                page.close()
            for ctx in contexts.values():
                ctx.close()
        browser.close()
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def motion(seed: dict) -> list[dict]:
    """The screens that move, each recorded for a few seconds. `walk` steps the running job through its stages by
    rewriting the API's answer inside the browser (page.route): the app code itself has no demo mode."""
    j = seed["jobs"]
    return [
        {"name": "auth-login", "path": "/login", "as": None, "ms": 12000, "pointer": True},
        {"name": "app-dashboard-empty", "path": "/app", "as": "fresh", "ms": 11000, "scroll": 0.55},
        {"name": "app-dashboard", "path": "/app", "as": "main", "ms": 10000, "hover": "[data-shelf] .reel"},
        {"name": "app-job-running", "path": f"/app/jobs/{j['running']}", "as": "main", "ms": 25000, "walk": j["running"]},
        {"name": "app-job-done", "path": f"/app/jobs/{j['done']}", "as": "main", "ms": 6000, "click": "[data-download]"},
        {"name": "app-new", "path": "/app/new", "as": "main", "ms": 4000, "estimate": True,
         "type": ("#new-url", "https://www.youtube.com/watch?v=6C-xmYnZ_Rc"), "then": "[data-estimate]",
         "play": ["[data-preview]", '[data-track="new-opt-layout-fill"]', '[data-track="new-opt-layout-framed"]',
                  'label.switch:has([name="captions"])', '[data-track="new-opt-clips"]']},
        {"name": "app-clips", "path": "/app/clips", "as": "main", "ms": 7000, "hover": "[data-clips] .reel"},
    ]


# The preview server has no network, so a link's estimate is answered here, as the API answers for that video.
ESTIMATE = {"ok": True, "title": "Drive Around Earth In Lamborghini, Keep It!", "duration_s": 596.0,
            "thumbnail": "https://i.ytimg.com/vi/6C-xmYnZ_Rc/maxresdefault.jpg", "credits": 10, "basis": "source",
            "credits_source": 10, "credits_max": 10, "basis_max": "source", "credits_finished_max": 9, "clips_max": 3,
            "multiplier": 3, "seconds_per_short_guard": 30,
            "clips": 3, "max_clip_seconds": 60, "source": "Youtube", "balance": 230,
            "free": {"minutes": 0, "shorts": 0}, "funding": "credits", "covers": 3}

# (seconds into the recording, stage, progress): queued to rendering, held near the end.
WALK = [(0.0, "queued", 0.0), (2.5, "fetching", 0.08), (5.0, "fetching", 0.2), (7.5, "transcribing", 0.3),
        (10.5, "transcribing", 0.42), (13.0, "selecting", 0.5), (16.0, "selecting", 0.62), (18.0, "rendering", 0.74),
        (20.5, "rendering", 0.84), (23.0, "rendering", 0.94)]


def walker(t0: float):
    """A route handler (Playwright passes it the route only) that rewrites the job's stage by the clock."""
    def walk(route):
        resp = route.fetch()
        data = resp.json()
        if data.get("status") not in ("done", "failed", "canceled"):
            _, stage, progress = [w for w in WALK if w[0] <= time.monotonic() - t0][-1]
            data["status"] = data["stage"] = stage
            data["progress"] = progress
        route.fulfill(response=resp, json=data)
    return walk


def record(base: str, seed: dict, out: Path, only: str | None) -> list[str]:
    made: list[str] = []
    tmp = out / "_video"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", args=["--autoplay-policy=no-user-gesture-required"])
        for kind, opts in VIEWPORTS.items():
            if (only and kind != only) or kind == "laptop":
                continue
            for m in motion(seed):
                ctx = browser.new_context(**opts, locale="en-IN", timezone_id="Asia/Kolkata", color_scheme="dark",
                                          reduced_motion="no-preference", record_video_dir=str(tmp),
                                          record_video_size=opts["viewport"])
                if m["as"] and m["as"] in seed["cookies"]:
                    ctx.add_cookies([{"name": "sid", "value": seed["cookies"][m["as"]], "url": base}])
                page = ctx.new_page()
                try:
                    if m.get("walk"):
                        page.route(f"**/api/jobs/{m['walk']}", walker(time.monotonic()))
                    if m.get("estimate"):
                        page.route("**/api/jobs/estimate", lambda route: route.fulfill(json=ESTIMATE))
                    page.goto(base + m["path"], wait_until="load", timeout=30000)
                    banner = page.locator(".ds-consent button")
                    if banner.count():
                        banner.first.click(timeout=3000)
                    page.wait_for_timeout(1500)
                    if m.get("pointer") and kind == "desktop":
                        for x, y in ((300, 500), (700, 400), (1100, 380), (900, 600)):
                            page.mouse.move(x, y, steps=30)
                            page.wait_for_timeout(500)
                    if m.get("type"):
                        sel, text = m["type"]
                        page.click(sel, timeout=5000)
                        page.keyboard.type(text, delay=18)
                        page.wait_for_timeout(400)
                    if m.get("then"):
                        page.click(m["then"], timeout=5000)
                    for sel in m.get("play", []):  # bring the first into view, then use each control in turn
                        target = page.locator(sel).first
                        if sel == m["play"][0]:
                            page.wait_for_timeout(900)
                            target.scroll_into_view_if_needed(timeout=5000)
                        elif "range" in (target.get_attribute("class") or "") or "opt-clips" in sel:
                            target.focus()
                            key = "ArrowUp" if target.get_attribute("type") == "number" else "ArrowRight"
                            for _ in range(2):
                                page.keyboard.press(key)
                                page.wait_for_timeout(500)
                        else:
                            target.click(timeout=5000)
                        page.wait_for_timeout(1800)
                    if m.get("hover") and kind == "desktop":
                        target = page.locator(m["hover"]).first
                        if target.count():
                            target.scroll_into_view_if_needed(timeout=5000)
                            page.wait_for_timeout(400)
                            target.hover(timeout=5000)
                    if m.get("click"):
                        page.wait_for_timeout(1200)
                        page.locator(m["click"]).first.click(timeout=5000, no_wait_after=True)
                    if m.get("scroll") or (m.get("hover") and kind == "phone"):
                        page.wait_for_timeout(m["ms"] * 0.45)
                        page.mouse.wheel(0, int(opts["viewport"]["height"] * (m.get("scroll") or 0.6)))
                    page.wait_for_timeout(m["ms"] if m.get("walk") else m["ms"] * 0.55)
                except Exception as exc:  # noqa: BLE001 - one bad recording never loses the others
                    print(f"[record] {m['name']} {kind}: {exc}".splitlines()[0], flush=True)
                video = page.video
                page.close()
                ctx.close()
                if video:
                    target = out / f"{m['name']}--{kind}.webm"
                    try:
                        video.save_as(str(target))
                        made.append(target.name)
                        print(f"recorded {target.name}", flush=True)
                    except PlaywrightError as exc:
                        print(f"[record] save {target.name}: {exc}".splitlines()[0], flush=True)
        browser.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return made


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--seed", required=True)
    ap.add_argument("--out", default="app-shots")
    ap.add_argument("--only", choices=list(VIEWPORTS))
    ap.add_argument("--record", action="store_true", help="also record the screens that move, as .webm")
    args = ap.parse_args()
    seed = json.loads(Path(args.seed).read_text(encoding="utf-8"))
    report = shoot(args.base.rstrip("/"), seed, Path(args.out), args.only)
    if args.record:
        record(args.base.rstrip("/"), seed, Path(args.out), args.only)
    bad = [s for s in report["screens"] if s["errors"]]
    print(f"{len(report['screens'])} screens, {len(bad)} with errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
