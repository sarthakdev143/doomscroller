"""Screenshot every signed-in, sign-in and admin screen of the SaaS app for review (app-ui-preview.yml).

Drives Google Chrome (channel "chrome": the clips are H.264) against a server started on a scratch database by
scripts/app_preview/seed.py: desktop (1440x900) and phone (390x844), and a set of laptop windows (1000 to 1366 wide,
some short, one tall and narrow) where the two-column layouts are tightest. The laptop windows keep the browser's
scrollbar, as Windows does, so the page is laid out in the width a visitor really has. Each screen is saved at the
fold and as a full page, and report.json lists console errors, failed requests and how long each screen took to
settle, so a broken script shows up even when the picture looks fine.

Each screen is also checked for layout faults (`layout` and `overflow` in the report), and the run fails on any:
  - the page wider than the window, or a box that scrolls sideways (fine for a shelf someone drags: data-hscroll);
  - text or a control past the window's edge, including what `body { overflow-x: clip }` hides from a scroll check;
  - text or a control cut by a box that clips it (overflow hidden or clip): a word cut off, a button half shown.
Text shortened on purpose with an ellipsis is listed (`ellipsis`), never failed. Decoration may bleed (the deck's
side cards, the glow); words and controls may not.

With --record, the screens that move (the sign-in film, the dashboards' Shorts, a job walking its stages) are
recorded for a few seconds each as .webm.

    python scripts/app_preview/capture.py --base http://127.0.0.1:8765 --seed out/seed.json --out shots [--record]
    python scripts/app_preview/capture.py ... --only w1024s,w1229        # some windows only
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
    # Laptop windows, with the scrollbar kept (LAPTOPS). w1024s is the owner's own case: a 1366x768 screen at 125%,
    # with tabs and a bookmarks bar, leaves a window about 1000-1090 wide and 540 tall. w1229 is 1536x864 at 125%.
    # w1024t is tall and narrow, where the deck (sized from the window's height) is widest against its column.
    "w1000": {"viewport": {"width": 1000, "height": 620}, "device_scale_factor": 1},
    "w1024s": {"viewport": {"width": 1024, "height": 540}, "device_scale_factor": 1.25},
    "w1024t": {"viewport": {"width": 1024, "height": 900}, "device_scale_factor": 1},
    "w1229": {"viewport": {"width": 1229, "height": 691}, "device_scale_factor": 1.25},
    "w1280": {"viewport": {"width": 1280, "height": 720}, "device_scale_factor": 1},
    "w1366": {"viewport": {"width": 1366, "height": 768}, "device_scale_factor": 1},
}
LAPTOPS = {k for k in VIEWPORTS if k.startswith("w")}
# The screens shot in every laptop window; the rest only at w1024s and w1366 (the narrowest real case and the commonest
# laptop), which keeps the run short.
LAPTOP_ALL = {"app-dashboard", "app-dashboard-empty", "app-dashboard-free-part", "app-dashboard-free-paid",
              "app-billing", "app-billing-empty", "app-job-done", "app-settings", "app-developers", "app-editor",
              "app-editor-transcript",
              "auth-login", "pricing", "app-dashboard-long-email"}

# The editor's screens drive the page as a customer would: wait for its transcript, then act on it. The page exposes
# seek() on its root (saas/web/static/js/editor/main.js) so a still lands on a word being said.
_EDITOR_READY = """
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  for (let i = 0; i < 150 && !document.querySelector('.ed-tok'); i += 1) await sleep(100);
  const ed = document.querySelector('[data-editor]');
  const seek = async (t) => { ed.editor && ed.editor.seek(t); await sleep(700); };
  const sentence = (text) => [...document.querySelectorAll('.ed-sent')].find((p) => p.textContent.includes(text));
  const press = (node, extra = {}) => node.dispatchEvent(new PointerEvent('pointerdown',
    { bubbles: true, pointerId: 1, button: 0, pointerType: 'mouse', ...extra }));
"""
EDITOR_AT = "async () => {" + _EDITOR_READY + "await seek($T); }"
# Cut a sentence (as a customer would: select it, then Cut), then select the next one, so the struck words, the
# shorter length, the seam on the timeline and the tools for a selection all show.
EDITOR_CUT = "async () => {" + _EDITOR_READY + """
  const cut = sentence('cereal aisle');
  const words = cut.querySelectorAll('.ed-tok');
  press(words[0]);
  if (document.querySelectorAll('.ed-tok[data-sel]').length < words.length) press(words[words.length - 1], { shiftKey: true });
  document.querySelector('[data-script-cut]').click();
  await sleep(300);
  const next = sentence('pacing myself').querySelectorAll('.ed-tok');
  press(next[0]);
  if (document.querySelectorAll('.ed-tok[data-sel]').length < next.length) press(next[next.length - 1], { shiftKey: true });
  await seek(9.8);
}"""
# Plays across a join the transcript edit made, at the clip's own speed, and fails the screen (an error in the report)
# unless the preview really played and never showed a moment the cut removed: the two decoders, the jump over the cut
# and the playback rate, in a real browser.
_EDITOR_PLAY = """
  const cut = sentence('cereal aisle');
  const words = cut.querySelectorAll('.ed-tok');
  press(words[0]);
  if (document.querySelectorAll('.ed-tok[data-sel]').length < words.length) press(words[words.length - 1], { shiftKey: true });
  document.querySelector('[data-script-cut]').click();
  await sleep(400);
  const m = ed.editor.model;
  const after = m.words.find((w) => w.text === 'What');
  await seek(Math.max(0, after.start_s - 1.4));
  const t0 = ed.editor.time;
  const seen = [];
  await ed.editor.play();
  for (let i = 0; i < 45; i += 1) { await sleep(100); seen.push(ed.editor.source); }
  const t1 = ed.editor.time;
  ed.editor.pause();
  const outside = seen.filter((x) => !m.segments.some(([a, b]) => x >= a - 0.1 && x <= b + 0.1));
  if (t1 - t0 < 2.5) throw new Error(`the preview did not play: ${t0.toFixed(2)} to ${t1.toFixed(2)}`);
  if (outside.length) throw new Error(`the preview played what the cut removed: ${outside.slice(0, 3).map((x) => x.toFixed(2)).join(', ')}`);
  if (Math.abs(ed.editor.rate - m.speed) > 0.001) throw new Error(`played at ${ed.editor.rate}, not the clip's ${m.speed}`);
  ed.dataset.playCheck = 'ok';
"""
EDITOR_PLAY = "async () => {" + _EDITOR_READY + _EDITOR_PLAY + "}"
EDITOR_STYLE = "async () => {" + _EDITOR_READY + """
  document.querySelector('#ed-tab-text').click();
  document.querySelector('input[name=ed-caption-style][value=karaoke]').click();
  await seek(4.05);
}"""
EDITOR_FORMAT = "async () => {" + _EDITOR_READY + """
  const wide = document.querySelector('input[name=ed-format][value="16:9"]');
  if (wide) wide.click();
  await sleep(600);
  await seek(17.2);
}"""

# Settled = nothing busy, no skeleton left, fonts in. Pages fetch their data after load.
SETTLED = """() => {
  if (document.querySelector('[aria-busy="true"]')) return false;
  const sk = [...document.querySelectorAll('.skeleton')].filter((n) => n.offsetParent !== null);
  if (sk.length) return false;
  return document.fonts ? document.fonts.status === 'loaded' : true;
}"""


# Layout faults. `page`: the document wider than the window. `scrollers`: boxes that scroll sideways (fine inside
# data-hscroll, a shelf someone drags). `wide`: text or a control past the window's edge, whether the page scrolls or
# body's overflow-x: clip hides it. `clipped`: text or a control cut by a box that clips (overflow hidden or clip),
# sideways or at the bottom. `ellipsis`: text cut on purpose with text-overflow: ellipsis (listed, not a fault).
# Skipped: what is not drawn, what is only for screen readers, the deck's stage (its side cards bleed on purpose),
# the closed phone menu, and the inside of a box that scrolls (that box is judged as a scroller).
OVERFLOW = """() => {
  const W = document.documentElement.clientWidth;
  const name = (n) => n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
    [...n.classList].slice(0, 3).map((c) => '.' + c).join('');
  const SKIP = '.visually-hidden, .skip-link, .adm-skip, [aria-hidden="true"], .deck__stage, .skeleton, option, ' +
    'dialog:not([open]), details:not([open]) > :not(summary)';
  const CONTROL = 'a[href], button, input:not([type=hidden]), select, textarea, [role=button], [role=tab]';
  const ownText = (n) => [...n.childNodes].some((c) => c.nodeType === 3 && c.textContent.trim());
  const clipper = (n) => {
    for (let p = n.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (['auto', 'scroll'].includes(s.overflowX) || ['auto', 'scroll'].includes(s.overflowY)) return { box: p, scrolls: true };
      if (s.overflowX !== 'visible' || s.overflowY !== 'visible') return { box: p, scrolls: false };
    }
    return null;
  };
  const scrollers = [], wide = [], clipped = [], ellipsis = [];
  for (const n of document.querySelectorAll('body *')) {
    const cs = getComputedStyle(n);
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.display === 'contents' || cs.opacity === '0') continue;
    if (n.closest(SKIP)) continue;
    if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && n.scrollWidth > n.clientWidth + 1) {
      scrollers.push({ box: name(n), by: n.scrollWidth - n.clientWidth, shelf: n.closest('[data-hscroll]') !== null });
    }
    const r = n.getBoundingClientRect();
    if (r.width < 1 || r.height < 1) continue;
    const words = ownText(n);
    if (!words && !n.matches(CONTROL)) continue;
    const text = (n.innerText || n.value || n.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ').slice(0, 48);
    const c = clipper(n);
    if (c && c.scrolls) continue;
    if (r.right > W + 1 || r.left < -1) {
      if (!c || c.box.getBoundingClientRect().right > W + 1) {
        wide.push({ box: name(n), text, left: Math.round(r.left), right: Math.round(r.right), width: W });
      }
    }
    if (words && !n.matches('input, textarea, select') && cs.overflowX !== 'visible' && n.scrollWidth > n.clientWidth + 1) {
      (cs.textOverflow === 'ellipsis' ? ellipsis : clipped)
        .push({ box: name(n), text, by: n.scrollWidth - n.clientWidth, how: 'own box' });
    }
    if (c) {
      const b = c.box.getBoundingClientRect();
      const out = Math.max(r.right - b.right, b.left - r.left, r.bottom - b.bottom, 0);
      if (out > 1 && r.left < b.right && r.right > b.left && r.top < b.bottom) {
        clipped.push({ box: name(n), text, by: Math.round(out), how: 'cut by ' + name(c.box) });
      }
    }
  }
  return { page: document.documentElement.scrollWidth - W, scrollbar: window.innerWidth - W,
           scrollers, wide: wide.slice(0, 12), clipped: clipped.slice(0, 12), ellipsis: ellipsis.slice(0, 12) };
}"""


def faults(overflow: dict | None) -> list[str]:
    """One screen's layout faults as short lines; empty when the screen is clean."""
    if not overflow:
        return []
    out = []
    if overflow["page"] > 0:
        out.append(f"page +{overflow['page']}px wider than the window")
    out += [f"scrolls sideways: {x['box']} +{x['by']}px" for x in overflow["scrollers"] if not x["shelf"]]
    out += [f'past the edge: {x["box"]} "{x["text"]}" {x["left"]}..{x["right"]} of {x["width"]}'
            for x in overflow["wide"]]
    out += [f'clipped: {x["box"]} "{x["text"]}" by {x["by"]}px ({x["how"]})' for x in overflow["clipped"]]
    return out


# /api/me as the free tier really diverges: the seed's fresh account has both meters full (10 and 10), so these
# rewrite its answer in the browser to show the balance when one meter runs ahead of the other, and when bought
# minutes sit beside free Shorts. The app code itself has no demo mode.
ME_PATCHES = {
    "free-part": {"balance": 0, "free": {"shorts": 7, "minutes": 2}},
    "free-paid": {"balance": 250, "free": {"shorts": 3, "minutes": 6}},
}


def me_patcher(patch: dict):
    """A route handler (Playwright passes it the route only) that rewrites /api/me's answer with `patch`."""
    def answer(route):
        resp = route.fetch()
        data = resp.json()
        for key, value in patch.items():
            data[key] = {**(data.get(key) or {}), **value} if isinstance(value, dict) else value
        route.fulfill(response=resp, json=data)
    return answer


def screens(seed: dict) -> list[dict]:
    j, clips = seed["jobs"], seed["clips"]
    ed = seed.get("editor_clip") or clips[0]
    s = [
        # signed out: Google-only sign-in, the code step, an ending of the Google round trip, the invite states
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
            document.querySelector('[data-upload-stats]').textContent = '2.9 GB of 4.7 GB · 21 MB/s · 2 min left';
            const cells = document.querySelector('[data-upload-digits]').children;
            ['0', '6', '2'].forEach((v, i) => { cells[i].textContent = v; });
        }"""},
        {"name": "app-new-batch", "path": "/app/new", "as": "main", "click": "#tab-batch", "eval": """() => {
            document.querySelector('[name=urls]').value = ['https://www.youtube.com/watch?v=6C-xmYnZ_Rc',
              'https://youtu.be/6C-xmYnZ_Rc?t=579'].join(String.fromCharCode(10));
        }"""},
        # Prompt to video: its form, and a script waiting for review (each beat with its fact-check)
        {"name": "app-new-motion", "path": "/app/new", "as": "main", "click": "[data-track=new-make-motion]",
         "eval": """() => {
            document.querySelector('[name=prompt]').value = 'What would happen if the Moon disappeared';
        }"""},
        {"name": "app-job-review", "path": f"/app/jobs/{j['review']}", "as": "main", "wait": "[data-beat]"},
        {"name": "app-job-running", "path": f"/app/jobs/{j['running']}", "as": "main", "settle": False},
        {"name": "app-job-done", "path": f"/app/jobs/{j['done']}", "as": "main"},
        {"name": "app-job-package", "path": f"/app/jobs/{j['done']}", "as": "main",
         "click": "[data-package-toggle]", "wait": "[data-package] [role=tablist]"},
        {"name": "app-job-failed", "path": f"/app/jobs/{j['failed']}", "as": "main"},
        {"name": "app-job-notes", "path": f"/app/jobs/{j['done_b']}", "as": "main"},
        {"name": "app-clips", "path": "/app/clips", "as": "main"},
        # The editor: the transcript and the clean preview, a transcript edit, a caption look, another format.
        {"name": "app-editor", "path": f"/app/clips/{ed}/edit", "as": "main", "settle": False,
         "eval": EDITOR_AT.replace("$T", "11.6"), "wait": "[data-edit-state]", "wait_ms": 1800},
        {"name": "app-editor-transcript", "path": f"/app/clips/{ed}/edit", "as": "main", "settle": False,
         "eval": EDITOR_CUT, "wait": ".ed-tok[data-gone]", "wait_ms": 1800},
        {"name": "app-editor-style", "path": f"/app/clips/{ed}/edit", "as": "main", "settle": False,
         "eval": EDITOR_STYLE, "wait": "[data-ov-caps][data-style=karaoke]", "wait_ms": 1800},
        {"name": "app-editor-format", "path": f"/app/clips/{ed}/edit", "as": "main", "settle": False,
         "eval": EDITOR_FORMAT, "wait": "[data-player][data-aspect='16:9']", "wait_ms": 2000},
        {"name": "app-editor-play", "path": f"/app/clips/{ed}/edit", "as": "main", "settle": False,
         "eval": EDITOR_PLAY, "wait": "[data-editor][data-play-check=ok]", "wait_ms": 600},
        {"name": "app-billing", "path": "/app/billing", "as": "main"},
        {"name": "app-settings", "path": "/app/settings", "as": "main"},
        {"name": "app-settings-2fa", "path": "/app/settings", "as": "main", "click": "[data-mfa-start]",
         "wait": "[data-mfa-setup]:not([hidden])"},
        {"name": "app-developers", "path": "/app/developers", "as": "main"},
        {"name": "app-brand", "path": "/app/brand", "as": "main"},
        {"name": "app-autopilot", "path": "/app/autopilot", "as": "main"},
        {"name": "app-menu", "path": "/app", "as": "main", "click": "[data-app-menu]", "only": "phone"},
        # a brand-new account: the first-run states
        {"name": "app-dashboard-empty", "path": "/app", "as": "fresh"},
        {"name": "app-clips-empty", "path": "/app/clips", "as": "fresh"},
        {"name": "app-new-empty", "path": "/app/new", "as": "fresh"},
        {"name": "app-billing-empty", "path": "/app/billing", "as": "fresh"},
        {"name": "app-autopilot-upsell", "path": "/app/autopilot", "as": "fresh"},
        # the free meters apart (7 Shorts, 2 min), and bought minutes beside free Shorts (ME_PATCHES)
        {"name": "app-dashboard-free-part", "path": "/app", "as": "fresh", "me": "free-part"},
        {"name": "app-billing-free-part", "path": "/app/billing", "as": "fresh", "me": "free-part"},
        {"name": "app-dashboard-free-paid", "path": "/app", "as": "fresh", "me": "free-paid"},
        # the bar at its fullest: "10 free Shorts" beside a long address (the seed's are short)
        {"name": "app-dashboard-long-email", "path": "/app", "as": "fresh", "eval": """() => {
            document.querySelector('.bar__email').textContent = 'firstname.lastname.creator@example.com';
        }"""},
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
        # the website's pages this server renders from the same templates as the static export (landing D has its
        # own recording: landing-preview.yml)
        {"name": "pricing", "path": "/pricing", "as": None},
        {"name": "legal-privacy", "path": "/privacy", "as": None},
        {"name": "legal-terms", "path": "/terms", "as": None},
        {"name": "legal-refunds", "path": "/refunds", "as": None},
        {"name": "legal-cookies", "path": "/cookies", "as": None},
    ]
    if seed.get("invite"):
        s.insert(5, {"name": "auth-signup-invited", "path": f"/signup?invite={seed['invite']}", "as": None})
    return s


def wanted(sc: dict, kind: str) -> bool:
    if sc.get("only") and sc["only"] != kind:
        return False
    if kind in LAPTOPS:
        return sc["name"] in LAPTOP_ALL or kind in ("w1024s", "w1366")
    return True


def shoot(base: str, seed: dict, out: Path, only: set[str] | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"screens": []}
    with sync_playwright() as pw:
        args = ["--autoplay-policy=no-user-gesture-required"]
        plain = pw.chromium.launch(channel="chrome", args=args)
        # a laptop keeps its scrollbar (Playwright hides it by default), so the page gets the width Windows gives it
        barred = pw.chromium.launch(channel="chrome", args=args, ignore_default_args=["--hide-scrollbars"])
        for kind, opts in VIEWPORTS.items():
            if only and kind not in only:
                continue
            browser = barred if kind in LAPTOPS else plain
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
                if not wanted(sc, kind):
                    continue
                page = context(sc["as"]).new_page()
                if sc.get("me"):
                    page.route("**/api/me", me_patcher(ME_PATCHES[sc["me"]]))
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
                layout: list[str] = []
                try:
                    overflow = page.evaluate(OVERFLOW)
                    layout = faults(overflow)
                except PlaywrightError as exc:
                    layout = [f"overflow check: {exc}".splitlines()[0]]
                stem = f"{sc['name']}--{kind}"
                try:
                    page.screenshot(path=str(out / f"{stem}.png"))
                    page.screenshot(path=str(out / f"{stem}-full.png"), full_page=True)
                except PlaywrightError as exc:
                    errors.append(f"screenshot: {exc}".splitlines()[0])
                report["screens"].append({"name": sc["name"], "kind": kind, "path": sc["path"], "status": status,
                                          "final_url": page.url.replace(base, ""), "settle_ms": settle_ms,
                                          "errors": errors, "layout": layout, "failed_requests": failed,
                                          "overflow": overflow})
                print(f"{stem:42s} {status} {settle_ms:6d} ms  {len(errors)} errors  {len(layout)} layout  "
                      f"{len(failed)} failed", flush=True)
                for line in layout:
                    print(f"    {line}", flush=True)
                page.close()
            for ctx in contexts.values():
                ctx.close()
        plain.close()
        barred.close()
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
        # The editor playing a transcript edit across its join, captions and all.
        {"name": "app-editor-play", "path": f"/app/clips/{seed.get('editor_clip') or seed['clips'][0]}/edit",
         "as": "main", "ms": 2500, "eval": EDITOR_PLAY},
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
            if (only and kind not in only) or kind in LAPTOPS:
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
                    if m.get("eval"):
                        page.evaluate(m["eval"])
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
    ap.add_argument("--only", help=f"comma-separated windows, of: {', '.join(VIEWPORTS)}")
    ap.add_argument("--record", action="store_true", help="also record the screens that move, as .webm")
    args = ap.parse_args()
    only = {k.strip() for k in args.only.split(",") if k.strip()} if args.only else None
    unknown = (only or set()) - set(VIEWPORTS)
    if unknown:
        ap.error(f"unknown window(s): {', '.join(sorted(unknown))}")
    seed = json.loads(Path(args.seed).read_text(encoding="utf-8"))
    report = shoot(args.base.rstrip("/"), seed, Path(args.out), only)
    if args.record:
        record(args.base.rstrip("/"), seed, Path(args.out), only)
    bad = [s for s in report["screens"] if s["errors"]]
    broken = [s for s in report["screens"] if s["layout"]]
    print(f"{len(report['screens'])} screens, {len(bad)} with errors, {len(broken)} with layout faults")
    for s in broken:
        print(f"  {s['name']}--{s['kind']}: {'; '.join(s['layout'][:4])}")
    # Console noise (the 403 and 404 pages log their own status) is for reading; a layout fault fails the run.
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
