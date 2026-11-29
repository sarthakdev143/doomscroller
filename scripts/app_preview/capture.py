"""Screenshot every signed-in, sign-in and admin screen of the SaaS app for review (app-ui-preview.yml).

Drives Google Chrome (channel "chrome": the clips are H.264) against a server started on a scratch database by
scripts/app_preview/seed.py, at 1440x900 and 390x844. Each screen is saved at the fold and as a full page, and
report.json lists console errors, failed requests and how long each screen took to settle, so a broken script
shows up even when the picture looks fine.

    python scripts/app_preview/capture.py --base http://127.0.0.1:8765 --seed out/seed.json --out shots
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

VIEWPORTS = {
    "desktop": {"viewport": {"width": 1440, "height": 900}, "device_scale_factor": 1},
    "phone": {"viewport": {"width": 390, "height": 844}, "device_scale_factor": 2, "is_mobile": True,
              "has_touch": True},
}

# Settled = nothing busy, no skeleton left, fonts in. Pages fetch their data after load.
SETTLED = """() => {
  if (document.querySelector('[aria-busy="true"]')) return false;
  const sk = [...document.querySelectorAll('.skeleton')].filter((n) => n.offsetParent !== null);
  if (sk.length) return false;
  return document.fonts ? document.fonts.status === 'loaded' : true;
}"""


def screens(seed: dict) -> list[dict]:
    j, clips = seed["jobs"], seed["clips"]
    s = [
        # signed out: Google-only sign-in (first as a first visit, with the privacy choice still open), the code
        # step, an ending of the Google round trip, the invite states
        {"name": "auth-login-first-visit", "path": "/login", "as": "first", "consent": True},
        {"name": "auth-login", "path": "/login", "as": None},
        {"name": "auth-2fa", "path": "/login?mfa=preview-mfa-token&next=/app", "as": None},
        {"name": "auth-error", "path": "/login?error=google_failed", "as": None},
        {"name": "auth-error-invite", "path": "/login?error=invite_required", "as": None},
        {"name": "auth-signup-waitlist", "path": "/signup", "as": None},
        {"name": "auth-signup-invalid", "path": "/signup?invite=NOPE-NOPE", "as": None},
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
            const cells = document.querySelector('[data-upload-digits]').children;
            ['0', '6', '2'].forEach((v, i) => { cells[i].textContent = v; });
        }"""},
        {"name": "app-new-batch", "path": "/app/new", "as": "main", "click": "#tab-batch", "eval": """() => {
            document.querySelector('[name=urls]').value = ['https://www.youtube.com/watch?v=preview-black-holes',
              'https://www.youtube.com/watch?v=preview-neptune'].join(String.fromCharCode(10));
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
        {"name": "app-dashboard-empty", "path": "/app", "as": "fresh"},
        {"name": "app-clips-empty", "path": "/app/clips", "as": "fresh"},
        {"name": "app-new-empty", "path": "/app/new", "as": "fresh"},
        # the owner's console
        {"name": "admin-overview", "path": "/admin", "as": "admin"},
        {"name": "admin-users", "path": "/admin/users", "as": "admin"},
        {"name": "admin-user", "path": f"/admin/users/{seed['admin_user']}", "as": "admin"},
        {"name": "admin-waitlist", "path": "/admin/waitlist", "as": "admin"},
        {"name": "admin-security", "path": "/admin/security", "as": "admin"},
        {"name": "admin-audit", "path": "/admin/audit", "as": "admin"},
        {"name": "admin-visitors", "path": "/admin/visitors", "as": "admin"},
        {"name": "admin-live", "path": "/admin/live", "as": "admin", "settle": False},
        {"name": "admin-funnel", "path": "/admin/funnel", "as": "admin"},
        {"name": "admin-pages", "path": "/admin/pages", "as": "admin"},
        {"name": "admin-page", "path": "/admin/pages/view?path=/login", "as": "admin"},
        {"name": "admin-sources", "path": "/admin/sources", "as": "admin"},
        {"name": "admin-visitor", "path": "/admin/visitors", "as": "admin", "follow": "main a[href^='/admin/visitors/']"},
        # the doors: the admin as a customer sees it, and the public waitlist link with a bad token
        {"name": "admin-denied", "path": "/admin", "as": "main"},
        {"name": "waitlist-confirm", "path": "/waitlist/confirm/not-a-real-token", "as": None},
        {"name": "error-404", "path": "/no-such-page", "as": None, "wait_ms": 2200},
    ]
    if seed.get("invite"):
        s.insert(5, {"name": "auth-signup-invited", "path": f"/signup?invite={seed['invite']}", "as": None})
    return s


AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 "
    "Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15",
]
VISITS = [
    ["/?utm_source=youtube&utm_medium=video", "/pricing", "/login"],
    ["/?utm_source=hn", "/pricing"],
    ["/", "/privacy"],
]


def warm_tracker(pw, base: str) -> None:
    """A few visits through the tracker's own API (as tests/saas/test_admin_panel.py does), so the admin's
    visitor, page and source screens have rows to show. Headless Chrome's own visits are flagged as automation."""
    now = time.time() * 1000
    for i, (agent, pages) in enumerate(zip(AGENTS, VISITS)):
        req = pw.request.new_context(base_url=base, extra_http_headers={"Origin": base, "User-Agent": agent})
        try:
            req.get("/api/t/config")
            req.post("/api/consent", data=json.dumps({"choice": "granted"}), headers={"Content-Type": "application/json"})
            for j, url in enumerate(pages):
                pv = "p_" + (f"{i}{j}" * 12)[:24]
                events = [{"t": "pageview"}, {"t": "dwell", "n": "hero", "v": 12000 + 9000 * j},
                          {"t": "click", "n": "cta-join", "x": 0.42, "y": 0.31}, {"t": "imp", "n": "cta-join"}]
                req.post("/api/t", data=json.dumps({"v": 1, "pv": pv, "now": now - 60000 * (len(pages) - j), "url": url,
                                                    "layout": [{"n": "hero", "t": 0, "h": 0.4}], "e": events}),
                         headers={"Content-Type": "application/json"})
        except PlaywrightError as exc:
            print(f"[warm] {exc}".splitlines()[0])
        finally:
            req.dispose()


def shoot(base: str, seed: dict, out: Path, only: str | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"screens": []}
    with sync_playwright() as pw:
        warm_tracker(pw, base)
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
                stem = f"{sc['name']}--{kind}"
                try:
                    page.screenshot(path=str(out / f"{stem}.png"))
                    page.screenshot(path=str(out / f"{stem}-full.png"), full_page=True)
                except PlaywrightError as exc:
                    errors.append(f"screenshot: {exc}".splitlines()[0])
                report["screens"].append({"name": sc["name"], "kind": kind, "path": sc["path"], "status": status,
                                          "final_url": page.url.replace(base, ""), "settle_ms": settle_ms,
                                          "errors": errors, "failed_requests": failed})
                print(f"{stem:42s} {status} {settle_ms:6d} ms  {len(errors)} errors  {len(failed)} failed", flush=True)
                page.close()
            for ctx in contexts.values():
                ctx.close()
        browser.close()
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--seed", required=True)
    ap.add_argument("--out", default="app-shots")
    ap.add_argument("--only", choices=list(VIEWPORTS))
    args = ap.parse_args()
    seed = json.loads(Path(args.seed).read_text(encoding="utf-8"))
    report = shoot(args.base.rstrip("/"), seed, Path(args.out), args.only)
    bad = [s for s in report["screens"] if s["errors"]]
    print(f"{len(report['screens'])} screens, {len(bad)} with errors")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
