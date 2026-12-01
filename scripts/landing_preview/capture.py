"""Record landing D for review: desktop (1440x900) and phone (390x844) scroll-throughs of the whole page as MP4
(the film, then scenes 4-7 with their controls played with), key-beat stills, the reduced-motion version, and
measurements.

    python scripts/landing_preview/capture.py --base http://127.0.0.1:8080 --out preview-out/ [--only desktop]
    python scripts/landing_preview/capture.py --base ... --out gpu-out/ --gpu       # real-time only, the machine's GL
    python scripts/landing_preview/capture.py --base ... --out out/ --path /preview/d-plus/   # the variant

--path picks the page: /preview/d/ (default) or / when the export made D the home page (--landing d). Where the page
has D's two kept screens (the publish package and the five questions), the recording plays them too: unpack, copy the
title, pull it apart into the next Short, Next, and two questions opened. Files are named after the page: home-* for
/, d-* for /preview/d/.

--keys is a short real-time pass over an export made with analytics and Turnstile keys (dummy GA4/Clarity ids and
Turnstile's always-pass test key): a still of the consent banner as it first appears, and of the way in with the
Turnstile widget, into keys.json and stills/. Third-party console noise is recorded there, not failed on; a CSP
violation or a page error still fails.

The browser is Google Chrome (channel "chrome"): Playwright's own Chromium has no H.264, and the Shorts are H.264.

Runs on GitHub Actions (.github/workflows/landing-preview.yml); the runner has no GPU, so WebGL runs on SwiftShader.
A real-time recording there would show the runner's lag, not the page's, so the scroll-throughs are frame-stepped:
the page's clock (requestAnimationFrame, performance.now, timers) is Playwright's fake clock, advanced 1/30 s per
video frame, and each frame waits for the film's decodes before the screenshot. The network is real (throttled
during the loader, so its count shows real progress). Frame timings in metrics.json come from a separate real-time
pass and are labelled software-GL: they measure the page's JavaScript cost, not a visitor's GPU.

Stillness is measured, not judged: metrics.json counts runs of identical consecutive frames after the cut (a frame that
does not change at all is the only kind of "static" a hash can prove), and records where a stop between two beats
glided to.

--gpu skips the recording and runs the real-time pass without SwiftShader, headless and headed, reporting the WebGL
renderer string each time, so a GPU-backed runner (if one exists) can be told apart from a software one honestly.

Exits non-zero (after writing everything) on any console error, page error or CSP violation, or if the film did not
run (so a review never shows the fallback by mistake).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ARGS = ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--enable-webgl",
        "--autoplay-policy=no-user-gesture-required"]
CHANNEL = "chrome"
SIZES = {"desktop": (1440, 900), "phone": (390, 844)}
RENDERER = """(() => { const gl = document.createElement('canvas').getContext('webgl2'); if (!gl) return null;
    const e = gl.getExtension('WEBGL_debug_renderer_info');
    return {vendor: gl.getParameter(e ? e.UNMASKED_VENDOR_WEBGL : gl.VENDOR),
            renderer: gl.getParameter(e ? e.UNMASKED_RENDERER_WEBGL : gl.RENDERER)}; })()"""
FPS = 30
STEP = 1000.0 / FPS
LOADER_SECONDS = 3.0   # how long the loader should count in the video
LOADER_STEP_REAL = 0.25  # real seconds per video frame while it counts (fixed, so the throttle can be derived)
PATH = "/preview/d/"  # --path
TAG = "d"  # file names: home-* for /, d-* for /preview/d/


def page_path(raw: str) -> str:
    """'/', 'preview/d' or '/preview/d/' -> '/' or '/preview/d/' (never '//')."""
    inner = raw.strip().strip("/")
    return f"/{inner}/" if inner else "/"


def page_tag(path: str) -> str:
    inner = path.strip("/")
    return inner.split("/")[-1].replace("-", "") if inner else "home"

WATCH = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', e => window.__csp.push(e.violatedDirective + ' ' + e.blockedURI));
window.__lcp = 0; window.__lcps = []; window.__cls = 0;
try {
  new PerformanceObserver(l => { for (const e of l.getEntries()) { window.__lcp = e.startTime;
    const el = e.element; window.__lcps.push({t: Math.round(e.startTime), size: e.size,
      el: el ? (el.className || el.tagName) + ': ' + (el.textContent || '').trim().slice(0, 40) : String(e.url || '')}); } })
    .observe({type: 'largest-contentful-paint', buffered: true});
  new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; })
    .observe({type: 'layout-shift', buffered: true});
} catch (e) {}
"""


def wait_js(page, expr: str, timeout: float = 60.0) -> None:
    """Poll a JavaScript expression until it is truthy. (page.wait_for_function evaluates its predicate with eval,
    which the production CSP rightly blocks.)"""
    end = time.time() + timeout
    while time.time() < end:
        if page.evaluate(expr):
            return
        time.sleep(0.1)
    raise TimeoutError(f"timed out waiting for {expr}")


def smooth(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)


class Recorder:
    def __init__(self, page, folder: Path):
        self.page = page
        self.dir = folder
        self.dir.mkdir(parents=True, exist_ok=True)
        self.n = 0
        self.ms = 0.0  # fake time owed, so 1/30 s steps never drift
        self.stills: dict[str, str] = {}
        self.holds: list[dict] = []  # the playhead during each hold: does the idle film breathe?

    def state(self):
        return self.page.evaluate("window.__d && window.__d.snapshot ? window.__d.snapshot() : null")

    def frame(self, real_wait: float = 0.0, pad_to: float = 0.0):
        t_start = time.time()
        self.ms += STEP
        whole = int(self.ms)
        self.ms -= whole
        self.page.clock.run_for(whole)
        if real_wait:
            time.sleep(real_wait)
        t0 = time.time()
        while time.time() - t0 < 2.0:  # let the film's decodes land before the picture is taken
            s = self.state()
            if not s or s.get("phase") != "film" or not s.get("pending"):
                break
            time.sleep(0.02)
        self.page.evaluate("window.__d && window.__d.draw && window.__d.draw()")
        self.page.screenshot(path=str(self.dir / f"{self.n:05d}.png"))
        self.n += 1
        if pad_to:
            time.sleep(max(0.0, pad_to - (time.time() - t_start)))

    def still(self, name: str, out: Path):
        src = self.dir / f"{self.n - 1:05d}.png"
        shutil.copyfile(src, out / f"{name}.png")
        self.stills[name] = f"{name}.png"

    def hold(self, seconds: float):
        heads = []
        for _ in range(round(seconds * FPS)):
            self.frame()
            s = self.state() or {}
            if s.get("head") is not None:
                heads.append(s["head"])
        if heads:
            self.holds.append({"at_video_s": round(self.n / FPS, 1), "seconds": seconds,
                               "head_min": round(min(heads), 2), "head_max": round(max(heads), 2)})

    def scroll_to(self, y_to: float, seconds: float, mouse=None):
        y0 = self.page.evaluate("window.scrollY")
        frames = max(1, round(seconds * FPS))
        for i in range(1, frames + 1):
            y = y0 + (y_to - y0) * smooth(i / frames)
            self.page.evaluate(f"window.scrollTo(0, {y:.1f})")
            if mouse:
                mouse(i / frames)
            self.frame()


def timeline(page) -> dict:
    """Where everything is, in scroll positions, as the page itself measured it (window.__d.timeline())."""
    return page.evaluate("window.__d.timeline()")


def beat_y(page, a: int, b: int, t: float) -> float:
    """A scroll position between two points of the opening's map (static/js/d/story.js storyMap): t of the way from
    point a to point b. Point 0 is scene 1's rest; 2-3 scene 2's; 3-4 the blades; 4-6 the parting and the decks; 6-7
    scene 3's rest."""
    m = timeline(page)["story"]["map"]
    return m[a][0] + (m[b][0] - m[a][0]) * t


def pin_y(page, n: int, q: float) -> float:
    """Scroll position for progress q (0..1) through pinned scene n (its pinned stretch, as scenes.js measures it)."""
    p = timeline(page)["pins"][str(n)]
    return p["start"] + q * (p["end"] - p["start"])


def plus_y(page, sid: str, q: float) -> float:
    """Scroll position for progress q (0..1) through one of D's optional screens' pinned stretch."""
    p = timeline(page)["plus"][sid]
    return p["start"] + q * (p["end"] - p["start"])


def has(page, selector: str) -> bool:
    return page.locator(selector).count() > 0


def tap_center(hand, page, selector: str) -> None:
    b = box(page, selector)
    hand.tap(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)


def box(page, selector: str) -> dict:
    b = page.locator(selector).first.bounding_box()
    if not b:
        raise RuntimeError(f"{selector} is not on screen")
    return b


class Hand:
    """A pointer for the recording: the mouse on desktop, a finger (real touch events, through CDP) on the phone."""

    def __init__(self, page, cdp, rec, phone: bool):
        self.page, self.cdp, self.rec, self.phone = page, cdp, rec, phone

    def _touch(self, kind: str, x: float = 0, y: float = 0):
        pts = [] if kind == "touchEnd" else [{"x": x, "y": y, "id": 1, "radiusX": 6, "radiusY": 6, "force": 1}]
        self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})

    def tap(self, x: float, y: float):
        if self.phone:
            self.page.touchscreen.tap(x, y)
        else:
            self.page.mouse.move(x, y, steps=8)
            self.page.mouse.click(x, y)

    def drag(self, x0: float, y0: float, x1: float, y1: float, seconds: float, still=None, hold_end: float = 0.3):
        frames = max(2, round(seconds * FPS))
        if self.phone:
            self._touch("touchStart", x0, y0)
        else:
            self.page.mouse.move(x0, y0)
            self.page.mouse.down()
        for i in range(1, frames + 1):
            t = smooth(i / frames)
            x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            if self.phone:
                self._touch("touchMove", x, y)
            else:
                self.page.mouse.move(x, y)
            self.rec.frame()
            if still and i == round(frames * 0.6):
                still()
        self.rec.hold(hold_end)
        if self.phone:
            self._touch("touchEnd")
        else:
            self.page.mouse.up()


def frozen_runs(folder: Path, first: int, n: int) -> dict:
    """Runs of byte-identical consecutive frames from frame `first` on: the only stillness a hash can prove."""
    runs, prev, length, start = [], None, 0, first
    for i in range(first, n):
        h = hashlib.sha1((folder / f"{i:05d}.png").read_bytes()).hexdigest()
        if h == prev:
            length += 1
        else:
            if length:
                runs.append((start, length + 1))
            prev, length, start = h, 0, i
    if length:
        runs.append((start, length + 1))
    runs.sort(key=lambda r: -r[1])
    return {"frames_checked": n - first,
            "identical_runs_over_0_5s": sum(1 for _s, k in runs if k >= FPS // 2),
            "longest": [{"at_video_s": round(s0 / FPS, 1), "seconds": round(k / FPS, 2)} for s0, k in runs[:5]]}


def record(pw, base: str, out: Path, kind: str, errors: list) -> dict:
    phone = kind == "phone"
    browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        device_scale_factor=2 if phone else 1,
        is_mobile=phone,
        has_touch=phone,
        reduced_motion="no-preference",
    )
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)  # the package's Copy title
    page = ctx.new_page()
    page.add_init_script(WATCH)
    page.on("console", lambda m: errors.append(f"{kind} console {m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(f"{kind} pageerror: {e}"))
    cdp = ctx.new_cdp_session(page)
    cdp.send("Network.enable")
    # The loader counts real bytes, so the connection decides how long it shows. Derive the throughput from the
    # critical pack's real size (plus the page's own files, about 0.35 MB) so it counts for ~LOADER_SECONDS.
    manifest = json.loads(urllib.request.urlopen(base + "/static/media/d/film.json").read())
    critical = manifest["cams"]["phone" if phone else "desk"]["packs"][0]["bytes"]
    throughput = int((critical + 350_000) / (LOADER_SECONDS * FPS * LOADER_STEP_REAL))
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 30,
                                                   "downloadThroughput": throughput, "uploadThroughput": 100_000})
    start = 1_767_000_000_000
    page.clock.install(time=start)
    page.clock.pause_at(start + 1000)  # from here on, time moves only when the recorder steps it
    page.goto(base + PATH + "?capture=1", wait_until="commit")
    rec = Recorder(page, out / f"{kind}-frames")
    stills_dir = out / "stills"
    stills_dir.mkdir(parents=True, exist_ok=True)

    # 0. the loader, until the cut
    seen_half = False
    for _ in range(FPS * 60):
        rec.frame(pad_to=LOADER_STEP_REAL)
        s = rec.state() or {}
        if s.get("mode") == "still":
            raise SystemExit(f"{kind}: the page fell back to stills ({s}); not recording the fallback as the film")
        if not seen_half:
            now = page.evaluate("Number(document.querySelector('[data-d-loader]').getAttribute('aria-valuenow'))")
            if now >= 50:
                rec.still(f"{kind}-0-loader", stills_dir)
                seen_half = True
        if s.get("phase") == "film":
            break
    else:
        raise SystemExit(f"{kind}: the loader never cut to the film")
    rec.still(f"{kind}-1-cut", stills_dir)
    cut_frame = rec.n
    cdp.send("Network.emulateNetworkConditions", {"offline": False, "latency": 0, "downloadThroughput": -1,
                                                   "uploadThroughput": -1})
    w, h = (390, 844) if phone else (1440, 900)

    # 1. the intro plays, then scene 1 rests (and breathes)
    rec.hold(2.2)
    rec.still(f"{kind}-2-scene1", stills_dir)
    rec.hold(2.4)
    if not phone:  # the pointer as a light, grazing the glass
        page.mouse.move(w * 0.12, h * 0.42)
        for i in range(round(2.4 * FPS)):
            t = smooth(i / (2.4 * FPS))
            page.mouse.move(w * (0.12 + 0.7 * t), h * (0.42 + 0.08 * math.sin(t * math.pi)))
            rec.frame()
            if i == round(1.2 * FPS):
                rec.still(f"{kind}-3-light", stills_dir)

    # 2. along the strip to scene 2, rest there
    rec.scroll_to(beat_y(page, 2, 3, 0.45), 3.4)
    rec.hold(1.6)
    rec.still(f"{kind}-4-scene2", stills_dir)
    rec.hold(1.4)

    # drag to scrub: pull the strip left, hold, let go
    page.mouse.move(w * 0.7, h * 0.55)
    page.mouse.down()
    for i in range(round(1.2 * FPS)):
        page.mouse.move(w * (0.7 - 0.42 * smooth(i / (1.2 * FPS))), h * 0.55)
        rec.frame()
    rec.still(f"{kind}-5-drag", stills_dir)
    rec.hold(0.4)
    page.mouse.up()
    rec.hold(1.4)

    # 3. the cut, to scene 3
    rec.scroll_to(beat_y(page, 3, 4, 0.55), 3.0)  # the blades falling
    rec.still(f"{kind}-6-blade", stills_dir)
    rec.scroll_to(beat_y(page, 5, 6, 0.5), 3.4)
    rec.still(f"{kind}-7-gather", stills_dir)
    rec.scroll_to(beat_y(page, 6, 7, 0.55), 2.8)
    rec.hold(2.0)
    rec.still(f"{kind}-8-scene3", stills_dir)
    rec.hold(1.2)

    # scroll back: the strip re-joins; then forward again
    rec.scroll_to(beat_y(page, 3, 4, 0.2), 3.0)
    rec.still(f"{kind}-9-rejoin", stills_dir)
    rec.scroll_to(beat_y(page, 6, 7, 1.0), 2.6)
    rec.hold(0.8)

    hand = Hand(page, cdp, rec, phone)
    # 4. the left deck becomes the Short, and grows into the stage
    rec.scroll_to(pin_y(page, 4, 0.14), 1.8)  # scene 4 starts where the film's last rest ends
    rec.still(f"{kind}-11-handoff", stills_dir)
    rec.scroll_to(pin_y(page, 4, 0.55), 2.2)
    rec.hold(2.0)
    rec.still(f"{kind}-12-scene4", stills_dir)
    b = box(page, "[data-d-sound]")
    hand.tap(b["x"] + b["width"] / 2, b["y"] + b["height"] / 2)
    rec.hold(1.2)
    rec.still(f"{kind}-13-sound", stills_dir)
    b = box(page, "[data-d-scrub]")
    yb = b["y"] + b["height"] / 2
    hand.drag(b["x"] + b["width"] * 0.15, yb, b["x"] + b["width"] * 0.7, yb, 1.4,
              still=lambda: rec.still(f"{kind}-14-scrub", stills_dir))
    rec.hold(1.6)

    # a stop between two screens: the page stays exactly where the hand left it (nothing scrolls it by itself)
    mid = (pin_y(page, 4, 1.0) + pin_y(page, 5, 0.0)) / 2
    rec.scroll_to(mid, 1.8)
    stop = page.evaluate("window.scrollY")
    rec.still(f"{kind}-15-between", stills_dir)
    rec.hold(2.6)
    settle = {"stopped_at": round(stop), "after_2_6s": round(page.evaluate("window.scrollY")),
              "moved_by_itself": abs(page.evaluate("window.scrollY") - stop) > 2}
    rec.scroll_to(pin_y(page, 5, 0.04), 1.6)

    # 5. the shelf: drag it, then let the scroll carry it
    rec.hold(0.6)
    rec.still(f"{kind}-16-scene5", stills_dir)
    b = box(page, "[data-d-shelf]")
    ys = b["y"] + b["height"] * 0.4
    hand.drag(w * 0.66, ys, w * 0.2, ys, 1.0)
    rec.hold(1.4)
    rec.still(f"{kind}-17-drag", stills_dir)
    rec.scroll_to(pin_y(page, 5, 0.86), 3.4)
    rec.hold(1.4)
    rec.still(f"{kind}-18-shelf", stills_dir)

    package = None
    if has(page, '[data-d-plus="pack"]'):
        # the publish package: it arrives packed behind the Short, and the scroll unpacks it
        rec.scroll_to(plus_y(page, "pack", 0.03), 2.6)
        rec.hold(0.25)  # the page glides on to the unpacked rest after half a second still: catch the deck first
        rec.still(f"{kind}-18a-packed", stills_dir)
        rec.scroll_to(plus_y(page, "pack", 0.46), 3.8)
        rec.hold(1.6)
        rec.still(f"{kind}-18b-package", stills_dir)
        first = page.evaluate("document.querySelector('.d-pack__set:not(.is-off)').dataset.title")
        tap_center(hand, page, ".d-pack__set:not(.is-off) [data-d-copy]")
        rec.hold(1.0)
        rec.still(f"{kind}-18c-copied", stills_dir)
        copied = page.evaluate("navigator.clipboard.readText().catch(() => null)")
        label = page.text_content(".d-pack__set:not(.is-off) [data-d-copy-label]")
        rec.hold(1.4)
        # pull it apart, far enough to turn to the next Short
        b = box(page, "[data-d-mp4]")
        x0, y0 = b["x"] + b["width"] * 0.6, b["y"] + b["height"] * 0.5
        hand.drag(x0, y0, x0 - w * 0.3, y0, 1.3, still=lambda: rec.still(f"{kind}-18d-pull", stills_dir),
                  hold_end=0.25)
        rec.hold(0.45)
        rec.still(f"{kind}-18e-turn", stills_dir)
        rec.hold(1.6)
        rec.still(f"{kind}-18f-next", stills_dir)
        second = page.evaluate("document.querySelector('.d-pack__set:not(.is-off)').dataset.title")
        tap_center(hand, page, "[data-d-next]")
        rec.hold(2.0)
        rec.still(f"{kind}-18g-third", stills_dir)
        third = page.evaluate("document.querySelector('.d-pack__set:not(.is-off)').dataset.title")
        rec.hold(0.8)
        package = {"titles_shown": [first, second, third], "copy_label": label, "clipboard": copied,
                   "times": page.evaluate("[...document.querySelectorAll('[data-d-pack-when]')].map(e => e.textContent)")}

    # 6. the price: one control, red while a hand is on it
    rec.scroll_to(pin_y(page, 6, 0.5), 3.0)
    rec.hold(1.2)
    rec.still(f"{kind}-19-scene6", stills_dir)
    b = box(page, "#d-minutes")
    lo, hi = float(page.get_attribute("#d-minutes", "min")), float(page.get_attribute("#d-minutes", "max"))
    val = float(page.input_value("#d-minutes"))
    at = lambda v: b["x"] + 11 + (b["width"] - 22) * (v - lo) / (hi - lo)  # noqa: E731 (the thumb is 22 px)
    yr = b["y"] + b["height"] / 2
    hand.drag(at(val), yr, at(90), yr, 1.8, still=lambda: rec.still(f"{kind}-20-price", stills_dir), hold_end=0.5)
    price = {"minutes": page.input_value("#d-minutes"), "amount": page.text_content("[data-d-amount]"),
             "shorts": page.text_content("[data-d-shorts]")}
    rec.hold(1.2)

    faq = None
    if has(page, '[data-d-plus="faq"]'):
        # five questions; open one, then another (the first folds away)
        rec.scroll_to(plus_y(page, "faq", 0.3), 2.8)
        rec.hold(1.2)
        rec.still(f"{kind}-20a-faq", stills_dir)
        tap_center(hand, page, 'summary[data-track="d-faq-rights"]')
        rec.hold(1.6)
        rec.still(f"{kind}-20b-rights", stills_dir)
        tap_center(hand, page, 'summary[data-track="d-faq-api"]')
        rec.hold(0.3)
        rec.still(f"{kind}-20c-switch", stills_dir)
        rec.hold(1.4)
        rec.still(f"{kind}-20d-api", stills_dir)
        faq = page.evaluate("[...document.querySelectorAll('[data-d-q]')].map(d => d.open)")
        rec.hold(0.8)

    # 7. the way in, then the footer
    rec.scroll_to(page.evaluate("document.querySelector('#join').getBoundingClientRect().top + window.scrollY"), 2.6)
    rec.hold(1.8)
    rec.still(f"{kind}-21-join", stills_dir)
    rec.scroll_to(page.evaluate("document.documentElement.scrollHeight - window.innerHeight"), 1.4)
    rec.hold(0.8)
    rec.still(f"{kind}-22-footer", stills_dir)
    when = page.evaluate("[...document.querySelectorAll('[data-d-when]')].map(e => e.textContent)")
    videos = page.evaluate("""[...document.querySelectorAll('[data-d-video]')].map(v => ({src: v.currentSrc.split('/').pop(),
        ready: v.readyState, w: v.videoWidth, error: v.error ? v.error.code : null}))""")

    state = rec.state()
    csp = page.evaluate("window.__csp")
    errors.extend(f"{kind} csp: {c}" for c in csp)
    stats = page.evaluate("window.__d.perf ? window.__d.perf() : null")
    browser.close()

    still_frames = frozen_runs(rec.dir, cut_frame, rec.n)
    video = out / f"{TAG}-{kind}-{w}x{h}.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(FPS),
                    "-i", str(rec.dir / "%05d.png"), "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "17", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(video)], check=True)
    work = (stats or {}).get("work") or [0]
    return {"frames": rec.n, "seconds": round(rec.n / FPS, 1), "video": video.name, "final_state": state,
            "identical_frames_after_cut": still_frames, "stop_between_screens": settle, "price_after_drag": price,
            "post_times_shown": when, "videos": videos, "package": package, "faq_open": faq,
            "loader_throughput_bytes_per_s": throughput, "critical_bytes": critical, "holds": rec.holds,
            "stills": rec.stills,
            "js_ms_per_tick_stepped": {"p50": round(statistics.median(work), 2),
                                       "p95": round(sorted(work)[int(len(work) * 0.95) - 1], 2)}}


def measure(pw, base: str, kind: str, errors: list, args=None, headless: bool = True) -> dict:
    """Real time, no fake clock, no throttling: load, then a continuous scroll through the whole page."""
    phone = kind == "phone"
    browser = pw.chromium.launch(args=ARGS if args is None else args, channel=CHANNEL, headless=headless)
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        device_scale_factor=2 if phone else 1, is_mobile=phone, has_touch=phone)
    ctx.grant_permissions(["clipboard-read", "clipboard-write"], origin=base)
    page = ctx.new_page()
    page.add_init_script(WATCH)
    page.on("console", lambda m: errors.append(f"{kind} rt console {m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(f"{kind} rt pageerror: {e}"))
    t0 = time.time()
    page.goto(base + PATH, wait_until="load")
    wait_js(page, "window.__d && window.__d.phase === 'film'")
    cut_wall = time.time() - t0
    wait_js(page, "window.__d.marks['film-loaded'] !== undefined")
    page.wait_for_timeout(2500)
    # LCP as a visitor gets it: the candidates painted before they first scroll (a scripted scroll is not input,
    # so the browser would otherwise keep counting the lines that appear later)
    lcp_before_scroll = page.evaluate("window.__lcps.slice()")
    gl = page.evaluate(RENDERER)
    page.evaluate("window.__d.perf(true)")
    page.evaluate("""() => { window.__iv = []; let last = 0;
        const f = (t) => { if (last) window.__iv.push(t - last); last = t; requestAnimationFrame(f); };
        requestAnimationFrame(f); }""")
    page.evaluate("""() => new Promise(done => {
        const end = document.documentElement.scrollHeight - innerHeight; const t0 = performance.now(); const T = 20000;
        const go = (t) => { const k = Math.min(1, (t - t0) / T); scrollTo(0, end * (0.5 - 0.5 * Math.cos(Math.PI * k)));
          if (k < 1) requestAnimationFrame(go); else setTimeout(done, 600); };
        requestAnimationFrame(go); })""")
    data = page.evaluate("""(async () => { const own = await window.__d.perf(); return {
        lcp: window.__lcp, cls: window.__cls, marks: window.__d.marks, bytes: window.__d.bytes,
        intervals: window.__iv.slice(), work: own ? own.work : [], renderer: own ? own.renderer : null,
        film: own ? own.film : null, quality: own ? own.quality : null,
        resources: performance.getEntriesByType('resource').map(r => [r.name.replace(location.origin, ''), r.encodedBodySize]),
        canvas: own && own.film ? own.film.canvas : null,
        csp: window.__csp }; })()""")
    browser.close()
    errors.extend(f"{kind} rt csp: {c}" for c in data.pop("csp"))
    iv = sorted(data.pop("intervals") or [16.7])
    wk = sorted(data.pop("work") or [0])
    res = data.pop("resources")
    media = sum(b for n, b in res if "/media/d/" in n)
    data["lcp_after_scripted_scroll"] = data.pop("lcp")
    data["lcp_candidates_before_scroll"] = lcp_before_scroll
    data["lcp_visitor_ms"] = lcp_before_scroll[-1]["t"] if lcp_before_scroll else None
    data.update({
        "wall_seconds_to_cut": round(cut_wall, 2),
        "webgl": gl,
        "frame_interval_ms": {"p50": round(iv[len(iv) // 2], 2), "p95": round(iv[int(len(iv) * 0.95) - 1], 2),
                              "p99": round(iv[int(len(iv) * 0.99) - 1], 2),
                              "over_20ms_pct": round(100 * sum(1 for x in iv if x > 20) / len(iv), 1),
                              "over_34ms_pct": round(100 * sum(1 for x in iv if x > 34) / len(iv), 1),
                              "fps_mean": round(1000 * len(iv) / sum(iv), 1), "samples": len(iv)},
        "js_ms_per_tick": {"p50": round(wk[len(wk) // 2], 2), "p95": round(wk[int(len(wk) * 0.95) - 1], 2)},
        "media_bytes_loaded": media,
        "all_bytes_loaded": sum(b for _n, b in res),
        "requests": len(res),
    })
    return data


def reduced(pw, base: str, out: Path, kind: str, errors: list) -> dict:
    phone = kind == "phone"
    browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        # 1x: a full-page capture of a long page at 2x runs past Chromium's capture limit and repeats itself
        device_scale_factor=1, is_mobile=phone, has_touch=phone, reduced_motion="reduce")
    page = ctx.new_page()
    page.on("pageerror", lambda e: errors.append(f"{kind} reduced pageerror: {e}"))
    page.goto(base + PATH, wait_until="load")
    mode = page.evaluate("document.documentElement.dataset.d")
    page.evaluate("document.querySelectorAll('img').forEach(i => i.loading = 'eager')")
    page.wait_for_timeout(1500)
    shot = out / "stills" / f"{kind}-reduced-motion.png"
    page.screenshot(path=str(shot), full_page=True)
    browser.close()
    return {"mode": mode, "still": shot.name}


def keys(pw, base: str, out: Path, kind: str, errors: list) -> dict:
    """Real time, an export with analytics and Turnstile keys: the consent banner as it first shows, and the way in."""
    phone = kind == "phone"
    browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
    ctx = browser.new_context(
        viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
        device_scale_factor=2 if phone else 1, is_mobile=phone, has_touch=phone)
    page = ctx.new_page()
    page.add_init_script(WATCH)
    notes: list[str] = []
    page.on("console", lambda m: notes.append(f"{m.type}: {m.text}") if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: errors.append(f"{kind} keys pageerror: {e}"))
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    page.goto(base + PATH, wait_until="load")
    wait_js(page, "window.__d && (window.__d.phase === 'film' || window.__d.mode === 'still')", timeout=90)
    page.wait_for_timeout(1500)
    banner = page.evaluate("(() => { const b = document.querySelector('[data-consent]'); return !!b && !b.hidden; })()")
    page.screenshot(path=str(stills / f"{kind}-keys-consent.png"))
    page.evaluate("window.scrollTo(0, document.querySelector('#join').getBoundingClientRect().top + window.scrollY)")
    page.wait_for_timeout(4000)  # the rest glide, and Turnstile drawing its widget
    page.screenshot(path=str(stills / f"{kind}-keys-join.png"))
    # Turnstile draws its iframe inside a shadow root, so querySelector('.cf-turnstile iframe') never sees it (it read
    # false while the stills showed "Success!"). Judge what matters: the widget takes space, and it issued a token
    # into the form's hidden cf-turnstile-response field (the test key issues a dummy one).
    widget = page.evaluate("""(() => { const c = document.querySelector('#join .cf-turnstile');
        return !!c && c.getBoundingClientRect().height > 0; })()""")
    token = page.evaluate("""(() => { const t = document.querySelector('#join input[name="cf-turnstile-response"]');
        return !!(t && t.value); })()""")
    overlap = page.evaluate("""(() => { const b = document.querySelector('[data-consent]');
        const f = document.querySelector('#wl-end input[name=email]'); if (!b || b.hidden || !f) return null;
        const r1 = b.getBoundingClientRect(), r2 = f.getBoundingClientRect();
        return !(r1.right < r2.left || r1.left > r2.right || r1.bottom < r2.top || r1.top > r2.bottom); })()""")
    csp = page.evaluate("window.__csp")
    errors.extend(f"{kind} keys csp: {c}" for c in csp)
    browser.close()
    return {"consent_banner_shown": banner, "turnstile_widget": widget, "turnstile_token": token,
            "banner_covers_email": overlap,
            "console": notes[:40], "stills": [f"{kind}-keys-consent.png", f"{kind}-keys-join.png"]}


# ---- the checks pass (--perf): performance under 4x CPU throttling, scroll sync, the header, the hero CTA, pricing -----

# Viewports for the header and hero checks: phones upright and on their side, tablets, short laptops (Windows scaling
# makes 1280x600-720 common), and large desktops.
VIEWPORTS = [(360, 640), (375, 667), (390, 844), (414, 896), (844, 390), (768, 1024), (1024, 600), (1280, 600),
             (1280, 720), (1366, 768), (1440, 900), (1920, 1080)]
# What can sit on the stage: every element a scene draws, plus the stage itself (the film's canvas). The header's
# wordmark must never share a pixel with any of them while they are visible.
SCENE_BOXES = (".d-stage, .d-line, .d-cta, .d-cue, .d-credit, .d-hero, .d-hero__controls, .d-card, .d-shelf__hint, "
               ".d-price, .d-pack [data-d-piece], .d-pack__mp4, .d-pack__next, .d-pack__hint, .d-faq__item, .d-join, "
               ".d-foot")

LONGTASKS = """(() => { window.__lt = []; try { new PerformanceObserver(l => { for (const e of l.getEntries())
  window.__lt.push([Math.round(e.startTime), Math.round(e.duration)]); }).observe({type: 'longtask'}); } catch (e) {}
  window.__iv = []; let last = 0; const f = (t) => { if (last) window.__iv.push(t - last); last = t;
  window.__ivraf = requestAnimationFrame(f); }; window.__ivraf = requestAnimationFrame(f); })()"""

# The wordmark and what overlaps it, at the current scroll position. A box counts only where it is really visible:
# its own opacity/visibility and every ancestor's, clipped by any ancestor that clips (overflow other than visible).
OVERLAP = """((sel) => {
  const mark = document.querySelector('[data-d-wordmark]') || document.querySelector('.d-brand');
  if (!mark) return {mark: null, hits: []};
  const m = mark.getBoundingClientRect();
  const shown = (el) => { for (let e = el; e && e.nodeType === 1; e = e.parentElement) { const cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) < 0.02) return false; } return true; };
  const clip = (el) => { let r = el.getBoundingClientRect(); let box = {l: r.left, t: r.top, r: r.right, b: r.bottom};
    for (let e = el.parentElement; e && e !== document.body; e = e.parentElement) { const cs = getComputedStyle(e);
      if (cs.overflow !== 'visible' || cs.overflowX !== 'visible' || cs.overflowY !== 'visible') { const p = e.getBoundingClientRect();
        box = {l: Math.max(box.l, p.left), t: Math.max(box.t, p.top), r: Math.min(box.r, p.right), b: Math.min(box.b, p.bottom)}; } }
    return box; };
  // a header with an opaque background, drawn above the scenes, hides whatever scrolls under it: only what shows below
  // its bottom edge can touch the name (a header that lets the film through hides nothing)
  const head = mark.closest('header'); let cover = -Infinity;
  if (head) { const cs = getComputedStyle(head); const a = cs.backgroundColor.match(/[\\d.]+/g);
    if (a && (a.length < 4 || Number(a[3]) >= 0.99)) cover = head.getBoundingClientRect().bottom; }
  const hits = [];
  for (const el of document.querySelectorAll(sel)) {
    if (mark.contains(el) || el.contains(mark) || (head && head.contains(el)) || !shown(el)) continue;
    const c = clip(el); c.t = Math.max(c.t, cover); const w = Math.min(c.r, m.right) - Math.max(c.l, m.left); const h = Math.min(c.b, m.bottom) - Math.max(c.t, m.top);
    if (w > 0.5 && h > 0.5) hits.push((el.className && el.className.baseVal === undefined ? String(el.className) : el.tagName).split(' ')[0]);
  }
  const st = document.querySelector('[data-d-stage]'); const sr = st ? st.getBoundingClientRect() : null;
  return {mark: [Math.round(m.left), Math.round(m.top), Math.round(m.right), Math.round(m.bottom)], hits,
          band: cover === -Infinity ? null : Math.round(cover), stageTop: sr && sr.height ? Math.round(sr.top) : null};
})"""

# A primary call to action in the first screen: a visible link or button that leads to the way in.
HERO_CTA = """(() => { const vh = innerHeight; const out = [];
  for (const el of document.querySelectorAll('a[href], button')) {
    const href = el.getAttribute('href') || ''; const txt = (el.textContent || '').trim();
    if (!(/#join|signup|\\/app|auth\\//.test(href) || /join the waitlist|start free/i.test(txt))) continue;
    if (el.closest('#join, .d-foot')) continue;
    const r = el.getBoundingClientRect(); if (r.width < 2 || r.height < 2 || r.bottom <= 0 || r.top >= vh) continue;
    let ok = true; for (let e = el; e && e.nodeType === 1; e = e.parentElement) { const cs = getComputedStyle(e);
      if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) < 0.5) { ok = false; break; } }
    if (ok) out.push({text: txt.slice(0, 40), href, box: [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)]});
  } return out; })()"""


def _q(values: list, p: float):
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, int(len(v) * p))], 1)


def _page_for(pw, base: str, kind: str, errors: list, size=None, args=None, reduced_motion="no-preference"):
    phone = kind == "phone"
    w, h = size or ((390, 844) if phone else (1440, 900))
    browser = pw.chromium.launch(args=ARGS if args is None else args, channel=CHANNEL)
    ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=2 if phone else 1,
                              is_mobile=phone, has_touch=phone, reduced_motion=reduced_motion)
    page = ctx.new_page()
    page.add_init_script(WATCH)
    page.on("console", lambda m: errors.append(f"{kind} checks console {m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(f"{kind} checks pageerror: {e}"))
    return browser, page


def _open(page, base: str) -> None:
    page.goto(base + PATH, wait_until="load")
    wait_js(page, "window.__d && (window.__d.phase === 'film' || window.__d.mode === 'still')", timeout=90)
    page.wait_for_timeout(2600)  # the intro, then the first line and its call to action


def perf_scroll(pw, base: str, kind: str, errors: list, out: Path, args=None, throttle: int = 4) -> dict:
    """Real time, real input, the CPU throttled 4x: long tasks and frame intervals over a scroll through the whole
    page (wheel notches on desktop, touch scroll gestures on the phone), plus a Chrome trace of the first 8 seconds."""
    phone = kind == "phone"
    gesture_failed = False
    browser, page = _page_for(pw, base, kind, errors, args=args)
    try:
        _open(page, base)
        wait_js(page, "!window.__d.marks || window.__d.marks['film-loaded'] !== undefined || window.__d.mode === 'still'",
                timeout=60)
        cdp = page.context.new_cdp_session(page)
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": throttle})
        gl = page.evaluate(RENDERER)
        trace = out / f"{TAG}-{kind}-trace.json"
        browser.start_tracing(page=page, path=str(trace), screenshots=False,
                              categories=["devtools.timeline", "disabled-by-default-devtools.timeline", "v8.execute",
                                          "blink.user_timing", "gpu"])
        tracing = True
        page.evaluate(LONGTASKS)
        page.evaluate("window.__d && window.__d.perf && window.__d.perf(true)")  # reset the page's own counters
        end = page.evaluate("document.documentElement.scrollHeight - innerHeight")
        t0 = time.time()
        w, h = (390, 844) if phone else (1440, 900)
        stuck = 0
        last_y = -1
        while time.time() - t0 < 75:
            y = page.evaluate("window.scrollY")
            if y >= end - 4:
                break
            stuck = stuck + 1 if abs(y - last_y) < 1 else 0
            last_y = y
            if phone and stuck >= 2:
                phone = False  # touch gestures do not reach this page here: wheel notches instead, and say so
                gesture_failed = True
            if phone:
                # a thumb's upward swipe, as real touch events (the page's own touch scrolling, not a scripted scroll)
                def pts(yy):
                    return [{"x": w / 2, "y": yy, "id": 1, "radiusX": 6, "radiusY": 6, "force": 1}]
                cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": pts(h * 0.78)})
                for i in range(1, 11):
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": pts(h * (0.78 - 0.05 * i))})
                    page.wait_for_timeout(16)
                cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                page.wait_for_timeout(120)
            else:
                page.mouse.move(w / 2, h / 2)
                page.mouse.wheel(0, 100)
                page.wait_for_timeout(60)
            if tracing and time.time() - t0 > 8:
                browser.stop_tracing()
                tracing = False
        if tracing:
            browser.stop_tracing()
        page.wait_for_timeout(1200)
        data = page.evaluate("""(async () => ({iv: window.__iv.slice(), lt: window.__lt.slice(), y: scrollY,
            end: document.documentElement.scrollHeight - innerHeight,
            own: window.__d && window.__d.perf ? await window.__d.perf() :
                 (window.__d && window.__d.story ? {work: window.__d.story.stats.work.slice()} : null)}))()""")
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
    finally:
        browser.close()
    iv = data["iv"]
    lt = data["lt"]
    own = data.get("own") or {}
    work = own.get("work") or []
    seconds = round(time.time() - t0, 1)
    return {
        "throttle": f"{throttle}x CPU", "webgl": gl,
        "input": ("wheel notches of 100 px (touch drags did not scroll)" if gesture_failed else
                  "touch drags (real touch events)" if kind == "phone" else "wheel notches of 100 px"),
        "seconds": seconds, "reached_end": data["y"] >= data["end"] - 8, "scrolled_px": round(data["y"]),
        "long_tasks": {"count": len(lt), "over_50ms": sum(1 for _s, d in lt if d > 50), "total_ms": sum(d for _s, d in lt),
                       "worst_ms": max([d for _s, d in lt] or [0]), "first": lt[:12]},
        "frame_ms": {"p50": _q(iv, 0.5), "p95": _q(iv, 0.95), "p99": _q(iv, 0.99),
                     "over_20ms_pct": round(100 * sum(1 for x in iv if x > 20) / max(1, len(iv)), 1),
                     "over_34ms_pct": round(100 * sum(1 for x in iv if x > 34) / max(1, len(iv)), 1),
                     "over_50ms_pct": round(100 * sum(1 for x in iv if x > 50) / max(1, len(iv)), 1), "samples": len(iv)},
        "page_js_ms_per_frame": {"p50": _q(work, 0.5), "p95": _q(work, 0.95), "p99": _q(work, 0.99),
                                 "max": round(max(work or [0]), 1)},
        "page_reports": {k: v for k, v in own.items() if k not in ("work", "intervals")},
        "trace": trace.name,
    }


def sync_check(pw, base: str, kind: str, errors: list) -> dict:
    """Does the page go with the scroll? Stop at a series of positions and look: the page must stay where it was left
    (nothing scrolls it by itself), and what it shows must be a function of the scroll position (the same place
    reached from above and from below shows the same frame). Also: how long each line of copy is fully readable."""
    browser, page = _page_for(pw, base, kind, errors)
    try:
        _open(page, base)
        end = page.evaluate("document.documentElement.scrollHeight - innerHeight")
        vh = page.evaluate("innerHeight")
        # what the renderer last DREW (its ack), less a rest's slow drift; the old page reports only its playhead
        head = """(() => { const s = window.__d.snapshot(); if (s.drawn !== undefined && s.drawn !== null)
            return s.drawn - (s.drift || 0); return s.head === null || s.head === undefined ? null : s.head; })()"""
        # the expected frame: inside the opening, straight from the map of scroll positions to frames the page
        # publishes (not from its code); past it, the page's own rule for scenes 4-7
        tl = page.evaluate("window.__d.timeline ? window.__d.timeline() : null")
        fmap = tl["story"]["map"] if tl and tl.get("story") else None

        def expected(yy):
            if fmap and yy <= fmap[-1][0]:
                for (y0, f0), (y1, f1) in zip(fmap, fmap[1:]):
                    if yy <= y1:
                        return f0 + (f1 - f0) * (yy - y0) / max(1, y1 - y0)
            return page.evaluate(f"window.__d.expect ? window.__d.expect({yy}) : null")
        samples = [round(end * k / 24) for k in range(1, 24)]
        drift, mismatch, moved = [], [], []
        for direction in (1, -1):
            for y in (samples if direction == 1 else list(reversed(samples))):
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(1400)
                now = page.evaluate("window.scrollY")
                if abs(now - y) > 3:
                    moved.append({"left_at": y, "now": round(now)})
                for _ in range(20):  # the frames it needs have landed
                    if not page.evaluate("window.__d.snapshot().pending"):
                        break
                    page.wait_for_timeout(100)
                h_ = page.evaluate(head)
                want = expected(now)
                if direction == 1:
                    drift.append([y, h_])
                else:
                    up = next((d for d in drift if d[0] == y), None)
                    if up and up[1] is not None and h_ is not None and abs(up[1] - h_) > 1.0:
                        mismatch.append({"y": y, "from_above": round(up[1], 2), "from_below": round(h_, 2)})
                if want is not None and h_ is not None and abs(want - h_) > 1.0:
                    mismatch.append({"y": y, "expected": round(want, 2), "head": round(h_, 2)})
        # each line: the stretch of scroll over which it is fully in (its words inside their mask, visible)
        lines = page.evaluate("""[...document.querySelectorAll('.d-line')].map((l, i) => l.id || ('line-' + i))""")
        readable = {k: 0 for k in lines}
        at_end = set()
        step = max(40, round(vh * 0.05))
        y = 0
        while y <= end:
            page.evaluate(f"window.scrollTo(0, {y})")
            page.wait_for_timeout(260)
            full = page.evaluate("""[...document.querySelectorAll('.d-line')].map((l, i) => { const inn = l.querySelector('.d-line__in');
                if (!inn) return null; const a = l.getBoundingClientRect(), b = inn.getBoundingClientRect();
                const cs = getComputedStyle(l); let o = 1; for (let e = l; e && e.nodeType === 1; e = e.parentElement) o *= Number(getComputedStyle(e).opacity);
                const fully = cs.visibility !== 'hidden' && o > 0.95 && b.top >= a.top - 1 && b.bottom <= a.bottom + 1 && b.height > 4 &&
                  a.bottom > 0 && a.top < innerHeight;
                return fully ? (l.id || ('line-' + i)) : null; }).filter(Boolean)""")
            for k in full:
                readable[k] = readable.get(k, 0) + step
            if y >= end:
                at_end = set(full)
            y += step
            if y > end and y - step < end:
                y = end  # always look at the very end of the page too
    finally:
        browser.close()
    # a line still on screen where the page ends can be read for as long as anyone likes: the page stops there
    held = {k: v for k, v in readable.items() if k not in at_end}
    return {"page_moved_by_itself": moved, "frame_not_a_function_of_scroll": mismatch,
            "readable_vh_per_line": {k: round(v / vh, 2) for k, v in readable.items()},
            "readable_where_the_page_ends": sorted(at_end),
            "shortest_readable_vh": round(min(held.values() or [0]) / vh, 2), "viewport_h": vh}


def _band_pixels(page, band: int, keep: list):
    """Screenshot the header band and count pixels that are not the stage's black (#07070a, within a step of
    dither), outside the boxes in keep (the name and the button). A DOM box check cannot see the film's own light
    lines; this can. Needs Pillow; without it, None."""
    try:
        from io import BytesIO

        from PIL import Image
    except ImportError:
        return None
    w = page.viewport_size["width"]
    img = Image.open(BytesIO(page.screenshot(clip={"x": 0, "y": 0, "width": w, "height": band}))).convert("RGB")
    scale = img.width / w
    px = img.load()
    bad = total = 0
    for yy in range(0, img.height, 2):
        for xx in range(0, img.width, 2):
            cx, cy = xx / scale, yy / scale
            if any(k[0] - 6 <= cx <= k[2] + 6 and k[1] - 6 <= cy <= k[3] + 6 for k in keep):
                continue
            total += 1
            r, g, b = px[xx, yy]
            if max(abs(r - 7), abs(g - 7), abs(b - 10)) > 10:
                bad += 1
    return {"checked": total, "not_black": bad}


def header_check(pw, base: str, errors: list) -> dict:
    """At every viewport: nothing a scene draws (the film's canvas included) shares a pixel with the header's wordmark,
    at 40 scroll positions through the page; and a primary call to action is visible in the first screen."""
    report = {}
    for w, h in VIEWPORTS:
        kind = "phone" if w < 900 and h > w else ("tablet" if w < 1100 and h > w else "desktop")
        browser, page = _page_for(pw, base, "phone" if kind == "phone" else "desktop", errors, size=(w, h))
        try:
            _open(page, base)
            cta = page.evaluate(HERO_CTA)
            end = page.evaluate("document.documentElement.scrollHeight - innerHeight")
            hits = {}
            mark = None
            band = stage_top = None
            pixels = {"checked": 0, "not_black": 0, "positions": 0}
            for k in range(41):
                y = round(end * k / 40)
                page.evaluate(f"window.scrollTo(0, {y})")
                page.wait_for_timeout(180)
                r = page.evaluate(f"{OVERLAP}({json.dumps(SCENE_BOXES)})")
                mark = mark or r["mark"]
                band, stage_top = r.get("band"), r.get("stageTop")
                if band and k % 8 == 0:
                    keep = page.evaluate("""[...document.querySelectorAll('[data-d-header] .d-brand, [data-d-header] .d-cta')]
                        .map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; })""")
                    got = _band_pixels(page, band, keep)
                    if got:
                        pixels["checked"] += got["checked"]
                        pixels["not_black"] += got["not_black"]
                        pixels["positions"] += 1
                        if got["not_black"] > 0.002 * max(1, got["checked"]):
                            hits.setdefault("header band pixels (something drawn under the name)", []).append(y)
                if band is not None and stage_top is not None and stage_top < band - 0.5:
                    r["hits"].append("d-stage (under the header)")
                for name in r["hits"]:
                    hits.setdefault(name, []).append(y)
        finally:
            browser.close()
        report[f"{w}x{h}"] = {"wordmark": mark, "header_band_bottom": band, "stage_top": stage_top, "band_pixels": pixels,
                              "overlaps": {k: v[:6] for k, v in hits.items()},
                              "overlap_positions": sum(len(v) for v in hits.values()), "hero_cta": cta[:3]}
    report["viewports_with_overlap"] = [k for k, v in report.items() if isinstance(v, dict) and v["overlap_positions"]]
    report["viewports_without_hero_cta"] = [k for k, v in report.items() if isinstance(v, dict) and not v["hero_cta"]]
    return report


def price_sweep(pw, base: str, kind: str, errors: list) -> dict:
    """Drive the estimator through its whole range and read back what it shows, minute by minute."""
    browser, page = _page_for(pw, base, kind, errors)
    try:
        _open(page, base)
        rows = page.evaluate("""(() => { const r = document.querySelector('#d-minutes'); if (!r) return null; const out = [];
            for (let m = Number(r.min); m <= Number(r.max); m++) { r.value = String(m); r.dispatchEvent(new Event('input', {bubbles: true}));
              const t = (s) => { const e = document.querySelector(s); return e ? e.textContent.trim() : null; };
              const cap = document.querySelector('[data-d-cap]'); const capOn = !!cap && !cap.hidden && cap.getClientRects().length > 0;
              out.push([m, t('[data-d-amount]'), t('[data-d-shorts]'), t('[data-d-minutes]'), capOn]); } return out; })()""")
    finally:
        browser.close()
    if not rows:
        return {"rows": None}
    shorts = [r[2] for r in rows]
    flat_from = None
    for i in range(len(shorts) - 1, 0, -1):
        if shorts[i] != shorts[i - 1]:
            flat_from = rows[i][0]
            break
    # where the count stops changing, the page must say it is the most a video gives (a cap nobody names reads as a bug)
    plateau = [r for r in rows if flat_from is not None and r[0] >= flat_from]
    return {"first": rows[:3], "at_30": next((r for r in rows if r[0] == 30), None), "last": rows[-1],
            "distinct_shorts_values": len(set(shorts)), "shorts_stop_changing_at_minute": flat_from,
            "cap_named_on_plateau": bool(plateau) and all(r[4] for r in plateau),
            "cap_named_off_plateau": [r[0] for r in rows if r[4] and flat_from is not None and r[0] < flat_from - 1],
            "minutes_label_matches": all(str(r[0]) == r[3] for r in rows)}


def local_smoke(pw, base: str, errors: list) -> dict:
    """The film on the main thread (?local=1: what a browser without OffscreenCanvas gets): it must draw its first
    frame as soon as the critical frames are in, not after a timeout, and then run like the worker."""
    browser, page = _page_for(pw, base, "desktop", errors)
    try:
        page.goto(base + PATH + "?local=1", wait_until="load")
        wait_js(page, "window.__d && (window.__d.phase === 'film' || window.__d.mode === 'still')", timeout=90)
        page.wait_for_timeout(1500)
        snap = page.evaluate("window.__d.snapshot()")
        marks = snap.get("marks") or {}
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight * 0.2)")
        page.wait_for_timeout(1500)
        after = page.evaluate("window.__d.snapshot()")
    finally:
        browser.close()
    gap = (marks.get("first-frame", 0) - marks.get("critical-loaded", 0)) if marks else None
    return {"renderer": snap.get("renderer"), "mode": snap.get("mode"), "critical_to_first_frame_ms": gap,
            "critical_to_cut_ms": (marks.get("cut", 0) - marks.get("critical-loaded", 0)) if marks else None,
            "drew_after_scroll": after.get("drawn"), "error": after.get("error")}


def join_states(pw, base: str, out: Path, errors: list) -> dict:
    """The waitlist form's two outcomes, rendered: a join (place in line and link, in place) and a refusal (the
    server's message under the field). /api/waitlist is answered here, so nothing is sent anywhere."""
    report = {}
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    answers = {
        "joined": (200, {"ok": True, "position": 128, "referral_url": "https://example.test/?ref=k3x9", "already": False}),
        "error": (422, {"ok": False, "error": "invalid_email", "message": "That email address doesn't look right."}),
    }
    for kind in ("desktop", "phone"):
        for case, (status, body) in answers.items():
            seen = len(errors)
            browser, page = _page_for(pw, base, kind, errors)
            try:
                def answer(route, request=None, st=status, b=body):  # Playwright passes (route, request)
                    route.fulfill(status=st, content_type="application/json", body=json.dumps(b))
                page.route("**/api/waitlist", answer)
                _open(page, base)
                if not page.locator("#wl-end").count():
                    report[f"{kind}-{case}"] = "no form (live mode)"
                    continue
                page.evaluate("window.scrollTo(0, window.__d.timeline ? window.__d.timeline().join : "
                              "document.querySelector('#join').getBoundingClientRect().top + scrollY)")
                page.wait_for_timeout(900)
                local = None
                if case == "error":
                    # first the field's own check (no request), then the server's refusal
                    page.fill("#wl-end-email", "owner@example")
                    page.click("#wl-end button[type=submit]")
                    page.wait_for_timeout(400)
                    local = page.text_content("#wl-end [data-form-error]")
                page.fill("#wl-end-email", "owner@example.com")
                page.wait_for_timeout(200)
                page.click("#wl-end button[type=submit]")
                page.wait_for_timeout(900)
                shot = stills / f"join-{case}-{kind}.png"
                page.screenshot(path=str(shot))
                state = page.evaluate("""(() => { const f = document.querySelector('#wl-end'); const j = document.querySelector('[data-d-joined]');
                    const shown = (e) => !!e && getComputedStyle(e).display !== 'none' && e.getClientRects().length > 0;
                    const pos = document.querySelector('[data-d-pos-n]'); const ref = document.querySelector('[data-d-ref] input');
                    return {form_shown: shown(f), joined_shown: shown(j), position: pos ? pos.textContent : null,
                            link: ref ? ref.value : null, error: (f && f.querySelector('[data-form-error]') || {}).textContent || '',
                            error_state: !!f && f.classList.contains('is-error'), url: location.pathname}; })()""")
                if case == "error":
                    state["field_check_message"] = local
                state["still"] = shot.name
                report[f"{kind}-{case}"] = state
            finally:
                browser.close()
            if status >= 400:  # the browser logs the refusal this case answers with; anything else stays an error
                errors[seen:] = [e for e in errors[seen:] if f"status of {status}" not in e]
    return report


def legal_stills(pw, base: str, out: Path, errors: list) -> dict:
    """The legal pages in D's layout: a still of the privacy policy's first screen and of a section further down, on
    desktop and phone (the consent banner is dismissed first, as a visitor who chose would see it)."""
    shots = {}
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    for kind in ("desktop", "phone"):
        browser, page = _page_for(pw, base, kind, errors)
        try:
            page.goto(base + "/privacy/", wait_until="load")
            page.evaluate("""(() => { const b = document.querySelector('[data-consent]');
                const no = b && b.querySelector('[data-consent-reject], [data-consent-decline], button');
                if (b && !b.hidden && no) no.click(); })()""")
            page.wait_for_timeout(600)
            for name, y in (("top", 0), ("mid", 0.45)):
                page.evaluate(f"window.scrollTo(0, (document.documentElement.scrollHeight - innerHeight) * {y})")
                page.wait_for_timeout(400)
                path = stills / f"legal-privacy-{kind}-{name}.png"
                page.screenshot(path=str(path))
                shots[f"{kind}-{name}"] = path.name
            shots[f"{kind}-overflow_x"] = page.evaluate("document.documentElement.scrollWidth > innerWidth + 1")
        finally:
            browser.close()
    return shots


# ---- first paint on a slow phone (--perf): when the headline really shows, and Chrome's own LCP -------------------

# Lighthouse's mobile profile: "Slow 4G" (150 ms round trip, 1.6 Mbps down, 750 kbps up) and the CPU throttled 4x.
SLOW_4G = {"offline": False, "latency": 150, "downloadThroughput": int(1.6 * 1024 * 1024 / 8),
           "uploadThroughput": int(750 * 1024 / 8)}
# When the visitor can first read the headline: the page's <h1> has its words inside its own box (a mask line hides
# them by translating them out), nothing hides it (display, visibility, opacity), it is the top-most thing at a point
# on its words, and no opaque loader is up. Hit testing skips anything with pointer-events: none, which D's lines have
# while the film runs, so the line takes hits for the one test (and gives them back), and the loader is judged by its
# own background. Polled once per frame from the first one; performance.now() is on LCP's clock.
H1_SEEN = """
window.__h1 = null;
(() => {
  const covered = () => { const l = document.querySelector('[data-d-loader]'); if (!l || l.hidden) return false;
    const cs = getComputedStyle(l); if (cs.display === 'none' || cs.visibility === 'hidden') return false;
    const a = cs.backgroundColor.match(/[\\d.]+/g); return !!a && (a.length < 4 || Number(a[3]) > 0.5) && Number(cs.opacity) > 0.5; };
  const look = () => {
    const h = document.querySelector('main h1');
    if (h) {
      const inn = h.querySelector('.d-line__in') || h; const r = inn.getBoundingClientRect(); const box = h.getBoundingClientRect();
      let ok = r.width > 4 && r.height > 4 && r.bottom > 0 && r.top < innerHeight && r.top >= box.top - 2 && r.bottom <= box.bottom + 2;
      if (ok) for (let e = h; e && e.nodeType === 1; e = e.parentElement) { const cs = getComputedStyle(e);
        if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) < 0.5) { ok = false; break; } }
      if (ok) { const was = [h.style.pointerEvents, inn.style.pointerEvents];
        h.style.pointerEvents = 'auto'; inn.style.pointerEvents = 'auto';
        const top = document.elementFromPoint(r.left + Math.min(r.width / 2, 40), r.top + r.height / 2);
        h.style.pointerEvents = was[0]; inn.style.pointerEvents = was[1];
        ok = !!top && (top === h || h.contains(top)) && !covered(); }
      if (ok) { window.__h1 = Math.round(performance.now());
        const c = document.querySelector('.d-cta--hero'); const b = (e) => { if (!e) return null; const q = e.getBoundingClientRect();
          return [Math.round(q.left), Math.round(q.top), Math.round(q.width), Math.round(q.height)]; };
        window.__h1rect = b(h); window.__ctarect = b(c); return; }
    }
    requestAnimationFrame(look);
  };
  requestAnimationFrame(look);
})();
"""


def lcp_phone(pw, base: str, out: Path, errors: list, runs: int = 3) -> dict:
    """A phone (390x844 at 2x) on Slow 4G with the CPU throttled 4x, cache empty, no input: Chrome's LCP (and which
    element it named), first contentful paint, when the headline can first be read (H1_SEEN), when the film's critical
    frames landed and when the page cut to the film, and CLS. Three loads; the medians are the numbers to quote. Then
    one desktop load (1440x900) on the same connection. Each load also says how far the headline and the way in moved
    between first being readable and the film running (the first screen must not jump when the film takes over), and
    the first load of each leaves a still of the first screen while the footage is still loading."""
    loads = []
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    for i, kind in enumerate(["phone"] * runs + ["desktop"]):
        phone = kind == "phone"
        browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
        try:
            ctx = browser.new_context(viewport={"width": 390, "height": 844} if phone else {"width": 1440, "height": 900},
                                      device_scale_factor=2 if phone else 1, is_mobile=phone, has_touch=phone)
            page = ctx.new_page()
            page.add_init_script(WATCH)
            page.add_init_script(H1_SEEN)
            page.on("pageerror", lambda e: errors.append(f"lcp pageerror: {e}"))
            cdp = ctx.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
            cdp.send("Network.emulateNetworkConditions", SLOW_4G)
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4 if phone else 1})
            page.goto(base + PATH, wait_until="commit")
            shoot = i == 0 or not phone
            shot = None
            end = time.time() + 120
            while time.time() < end:
                s = page.evaluate("""(() => ({h1: window.__h1, phase: window.__d ? window.__d.phase : null,
                    mode: window.__d ? window.__d.mode : null,
                    count: Number((document.querySelector('[data-d-loader]') || {getAttribute: () => 0}).getAttribute('aria-valuenow') || 0)}))()""")
                if shoot and shot is None and s["phase"] == "load" and 30 <= s["count"] <= 85:
                    shot = stills / f"{kind}-slow4g-loading.png"
                    page.screenshot(path=str(shot))
                if s["phase"] == "film" or s["mode"] == "still":
                    break
                page.wait_for_timeout(100)
            page.wait_for_timeout(3000)  # the old page's intro and its first line; the browser keeps counting LCP
            data = page.evaluate("""(() => { const b = (e) => { if (!e) return null; const q = e.getBoundingClientRect();
                return [Math.round(q.left), Math.round(q.top), Math.round(q.width), Math.round(q.height)]; };
                return {lcps: window.__lcps.slice(), lcp: window.__lcp, cls: window.__cls, h1: window.__h1,
                fcp: (performance.getEntriesByName('first-contentful-paint')[0] || {}).startTime || null,
                marks: window.__d ? window.__d.marks : {}, mode: window.__d ? window.__d.mode : null,
                rects: {h1: [window.__h1rect || null, b(document.querySelector('main h1'))],
                        cta: [window.__ctarect || null, b(document.querySelector('.d-cta--hero'))]}}; })()""")
            if shoot:
                page.screenshot(path=str(stills / f"{kind}-slow4g-film.png"))
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": 1})
        finally:
            browser.close()
        last = data["lcps"][-1] if data["lcps"] else {}
        moved = {}
        for name, (a, b) in data["rects"].items():
            if a and b:
                moved[name] = max(abs(x - y) for x, y in zip(a, b))
        loads.append({"kind": kind, "first_screen_moved_px": moved,
                      "lcp_ms": round(data["lcp"]) if data["lcp"] else None, "lcp_element": last.get("el"),
                      "lcp_candidates": data["lcps"], "fcp_ms": round(data["fcp"]) if data["fcp"] else None,
                      "headline_readable_ms": data["h1"], "critical_frames_ms": data["marks"].get("critical-loaded"),
                      "cut_to_film_ms": data["marks"].get("cut"), "cls": round(data["cls"], 4), "mode": data["mode"],
                      "still": shot.name if shot else None})

    def med(key):
        vals = [x[key] for x in loads if x["kind"] == "phone" and isinstance(x.get(key), (int, float))]
        return round(statistics.median(vals)) if vals else None
    return {"profile": "390x844 @2x, Slow 4G (150 ms RTT, 1.6 Mbps down, 750 kbps up), CPU 4x, cache off, no input; "
                       "then 1440x900 on the same connection, CPU 1x",
            "desktop": next((x for x in loads if x["kind"] == "desktop"), None),
            "first_screen_moved_px": max([v for x in loads for v in x["first_screen_moved_px"].values()] or [0]),
            "median": {k: med(k) for k in ("lcp_ms", "fcp_ms", "headline_readable_ms", "critical_frames_ms",
                                           "cut_to_film_ms")},
            "loads": loads}


def first_screen_paths(pw, base: str, out: Path, errors: list) -> dict:
    """The first screen while the film loads, on a phone on Slow 4G (CPU 4x), the two paths a visitor can take before
    the cut: a tap on the hero's way in lands on the form (the page goes calm, and the browser's own jump finds #join),
    and someone who scrolls before the script runs keeps reading (the calm page, never a jump back to the top). The
    second can only happen when the headline is up before the script: if the script was first, it says so."""
    report = {}
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    for case in ("way-in", "reading"):
        browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
        try:
            ctx = browser.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True,
                                      has_touch=True)
            page = ctx.new_page()
            page.add_init_script(WATCH)
            page.add_init_script(H1_SEEN)
            page.on("pageerror", lambda e, c=case: errors.append(f"first screen {c} pageerror: {e}"))
            cdp = ctx.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
            cdp.send("Network.emulateNetworkConditions", SLOW_4G)
            cdp.send("Emulation.setCPUThrottlingRate", {"rate": 4})
            page.goto(base + PATH, wait_until="commit")
            if case == "way-in":
                wait_js(page, "window.__h1 && window.__d && window.__d.phase === 'load'", timeout=60)
                href = page.get_attribute(".d-cta--hero", "href")
                if href != "#join":
                    report[case] = {"skipped": f"the way in leaves the page ({href})"}
                    continue
                at = page.evaluate("Math.round(performance.now())")
                page.tap(".d-cta--hero")
                page.wait_for_timeout(3000)  # base.css scrolls smoothly, on a CPU four times slower
                st = page.evaluate("""(() => { const j = document.querySelector('#join').getBoundingClientRect();
                    const f = document.querySelector('#join form, #join .d-join__go, #join .d-join__google');
                    const r = f ? f.getBoundingClientRect() : j;
                    return {mode: window.__d.mode, reason: window.__d.reason || null, y: Math.round(scrollY),
                            form_in_view: r.top < innerHeight && r.bottom > 0,
                            film_cut: window.__d.marks.cut !== undefined}; })()""")
                st["tapped_at_ms"] = at
                page.screenshot(path=str(stills / "phone-slow4g-way-in.png"))
                st["still"] = "phone-slow4g-way-in.png"
            else:
                wait_js(page, "window.__h1", timeout=60)
                if page.evaluate("!!window.__d"):
                    report[case] = {"not_exercised": "the script ran before the headline could be read"}
                    continue
                page.evaluate("window.scrollTo({top: 400, behavior: 'instant'})")
                wait_js(page, "window.__d && window.__d.mode", timeout=60)
                page.wait_for_timeout(500)
                st = page.evaluate("""({mode: window.__d.mode, reason: window.__d.reason || null,
                    y: Math.round(scrollY)})""")
            report[case] = st
        except Exception as exc:
            report[case] = {"error": f"{type(exc).__name__}: {exc}"}
        finally:
            browser.close()
    return report


# ---- /pricing/ (--perf): stills at a desktop, a 125%-scaled laptop and a phone ------------------------------------

PRICING_VIEWS = (("desktop", 1440, 900, 1, False), ("laptop125", 1024, 540, 1.25, False), ("phone", 390, 844, 2, True))


def pricing_stills(pw, base: str, out: Path, errors: list) -> dict:
    """/pricing/ as a visitor sees it: the first screen, then a screen at a time down the page, and the whole page,
    at 1440x900, at 1024x540 (a 1280x675 laptop at Windows' 125% scaling) and on a phone (390x844). The consent banner
    is dismissed first. Also: sideways overflow, and console errors."""
    report = {}
    stills = out / "stills"
    stills.mkdir(parents=True, exist_ok=True)
    for name, w, h, dpr, phone in PRICING_VIEWS:
        browser = pw.chromium.launch(args=ARGS, channel=CHANNEL)
        try:
            ctx = browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=dpr, is_mobile=phone,
                                      has_touch=phone)
            page = ctx.new_page()
            page.add_init_script(WATCH)
            page.on("console", lambda m, n=name: errors.append(f"pricing {n} console {m.type}: {m.text}")
                    if m.type == "error" else None)
            page.on("pageerror", lambda e, n=name: errors.append(f"pricing {n} pageerror: {e}"))
            page.goto(base + "/pricing/", wait_until="load")
            page.evaluate("""(() => { const b = document.querySelector('[data-consent]');
                const no = b && b.querySelector('[data-consent-choice="denied"], button');
                if (b && !b.hidden && no) no.click(); })()""")
            page.wait_for_timeout(900)
            sweep = None
            if page.locator("[data-p-est]").count():
                # play the estimator as a hand would (the controls' own input events), and read back what it says
                sweep = page.evaluate("""(() => { const box = document.querySelector('[data-p-est]');
                    const m = box.querySelector('[data-p-range="minutes"]'); const k = box.querySelector('[data-p-range="shorts"]');
                    const set = (r, v) => { r.value = String(v); r.dispatchEvent(new Event('input', {bubbles: true})); };
                    const t = (s) => { const e = box.querySelector(s); return e ? e.textContent.trim() : null; };
                    const out = [];
                    for (const [mm, kk] of [[1, 1], [1, 5], [5, 4], [20, 3], [20, 14], [45, 30], [119, 3], [120, 240], [60, 200]]) {
                      set(m, mm); set(k, kk);
                      out.push({m: mm, k: kk, k_shown: Number(k.value), cap: Number(k.max), fin: Number(t('[data-p-val="shorts"]')),
                                charged: Number(t('[data-p-charged]')), amount: t('[data-p-amount]'), win: box.dataset.win}); }
                    set(m, 20); set(k, 14); return out; })()""")
                page.wait_for_timeout(700)  # the bars grow to their terms
                page.locator("[data-p-est]").screenshot(path=str(stills / f"pricing-{name}-estimator-shorts.png"))
                page.evaluate("""(() => { const box = document.querySelector('[data-p-est]');
                    for (const [sel, v] of [['minutes', 20], ['shorts', 3]]) { const r = box.querySelector(`[data-p-range="${sel}"]`);
                      r.value = String(v); r.dispatchEvent(new Event('input', {bubbles: true})); } })()""")
                page.wait_for_timeout(700)
            shots = []
            end = page.evaluate("document.documentElement.scrollHeight - innerHeight")
            y, k = 0, 0
            while k < 10:
                page.evaluate(f"window.scrollTo({{top: {y}, behavior: 'instant'}})")  # base.css scrolls smoothly
                page.wait_for_timeout(350)
                path = stills / f"pricing-{name}-{k}.png"
                page.screenshot(path=str(path))
                shots.append(path.name)
                if y >= end:
                    break
                y = min(end, y + round(h * 0.85))
                k += 1
            page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.wait_for_timeout(300)
            full = stills / f"pricing-{name}-full.png"
            page.screenshot(path=str(full), full_page=True, scale="css")
            report[name] = {"viewport": f"{w}x{h}@{dpr}", "screens": shots, "full": full.name, "estimator": sweep,
                            # against the width asked for: a phone widens its layout viewport to fit what overflows,
                            # so innerWidth can grow with the page and hide it
                            "overflow_x": page.evaluate(f"""Math.max(document.documentElement.scrollWidth,
                                document.body.scrollWidth, innerWidth) > {w} + 1"""),
                            "h1": page.evaluate("[...document.querySelectorAll('h1')].map(e => e.textContent.trim())"),
                            "csp": page.evaluate("window.__csp")}
            errors.extend(f"pricing {name} csp: {c}" for c in report[name]["csp"])
        finally:
            browser.close()
    return report


def checks(args, out: Path, errors: list) -> int:
    """--perf: the measurements and checks above, into checks.json (no frame-stepped recording, so minutes, not an
    hour). The verdict lists what failed; the run itself fails only on page errors, so a baseline can be recorded."""
    report: dict = {"page": PATH}
    kinds = [args.only] if args.only else ["desktop", "phone"]
    gl_args = ["--ignore-gpu-blocklist"] if args.gpu_checks else None
    with sync_playwright() as pw:
        for kind in kinds:
            parts = [("perf_4x", lambda k: perf_scroll(pw, args.base, k, errors, out, args=gl_args)),
                     ("sync", lambda k: sync_check(pw, args.base, k, errors)),
                     ("price", lambda k: price_sweep(pw, args.base, k, errors))]
            for part, fn in parts[:1] if args.perf_only else parts:
                try:
                    report.setdefault(kind, {})[part] = fn(kind)
                except Exception as exc:
                    errors.append(f"{kind} {part} failed: {type(exc).__name__}: {exc}")
        if not args.perf_only and (not args.only or args.only == "desktop"):
            try:
                report["header"] = header_check(pw, args.base, errors)
            except Exception as exc:
                errors.append(f"header failed: {type(exc).__name__}: {exc}")
            try:
                report["legal"] = legal_stills(pw, args.base, out, errors)
            except Exception as exc:
                errors.append(f"legal stills failed: {type(exc).__name__}: {exc}")
            try:
                report["join"] = join_states(pw, args.base, out, errors)
            except Exception as exc:
                errors.append(f"join states failed: {type(exc).__name__}: {exc}")
            try:
                report["main_thread_film"] = local_smoke(pw, args.base, errors)
            except Exception as exc:
                errors.append(f"main-thread film failed: {type(exc).__name__}: {exc}")
            try:
                report["lcp_phone_slow4g"] = lcp_phone(pw, args.base, out, errors)
            except Exception as exc:
                errors.append(f"slow-phone LCP failed: {type(exc).__name__}: {exc}")
            try:
                report["first_screen_paths"] = first_screen_paths(pw, args.base, out, errors)
            except Exception as exc:
                errors.append(f"first screen paths failed: {type(exc).__name__}: {exc}")
            try:
                report["pricing"] = pricing_stills(pw, args.base, out, errors)
            except Exception as exc:
                errors.append(f"pricing stills failed: {type(exc).__name__}: {exc}")
    fails = []
    for kind in kinds:
        p = report.get(kind, {}).get("perf_4x") or {}
        if p.get("long_tasks", {}).get("over_50ms"):
            fails.append(f"{kind}: {p['long_tasks']['over_50ms']} long tasks over 50 ms during the scroll (4x CPU)")
        s = report.get(kind, {}).get("sync") or {}
        if s.get("page_moved_by_itself"):
            fails.append(f"{kind}: the page scrolled by itself after a stop ({len(s['page_moved_by_itself'])} of 46 stops)")
        if s.get("frame_not_a_function_of_scroll"):
            fails.append(f"{kind}: the film's frame did not follow the scroll position at {len(s['frame_not_a_function_of_scroll'])} stops")
        if s and s.get("shortest_readable_vh", 0) < 0.9:
            fails.append(f"{kind}: a line of copy is fully readable for only {s.get('shortest_readable_vh')} screens of scroll")
        pr = report.get(kind, {}).get("price") or {}
        if pr.get("shorts_stop_changing_at_minute") and pr["shorts_stop_changing_at_minute"] < 100                 and not pr.get("cap_named_on_plateau"):
            fails.append(f"{kind}: the Shorts count stops changing at minute {pr['shorts_stop_changing_at_minute']} "
                         "and nothing on the page says that is the most per video")
        if pr and not pr.get("minutes_label_matches"):
            fails.append(f"{kind}: the minutes shown do not follow the slider")
    hd = report.get("header") or {}
    for v in hd.get("viewports_with_overlap", []):
        fails.append(f"header: a scene overlaps the wordmark at {v}")
    for v in hd.get("viewports_without_hero_cta", []):
        fails.append(f"hero: no call to action in the first screen at {v}")
    for key, st in (report.get("join") or {}).items():
        if not isinstance(st, dict):
            continue
        if key.endswith("joined") and (st["form_shown"] or not st["joined_shown"] or st["position"] != "128" or
                                       "ref=k3x9" not in (st["link"] or "") or st["url"] not in ("/", "/preview/d/")):
            fails.append(f"join: joining did not show its result in place ({key}: {st})")
        if key.endswith("error") and (not st["error"] or not st["error_state"] or not st["form_shown"]):
            fails.append(f"join: a refused join did not say why under the field ({key}: {st})")
    lo = report.get("main_thread_film") or {}
    if lo and (lo.get("renderer") != "local" or (lo.get("critical_to_first_frame_ms") or 0) > 2000 or lo.get("error")):
        fails.append(f"the main-thread film (no OffscreenCanvas) is not right: {lo}")
    lg = report.get("legal") or {}
    for k in ("desktop", "phone"):
        if lg.get(f"{k}-overflow_x"):
            fails.append(f"legal: the privacy page scrolls sideways on {k}")
    lcp = (report.get("lcp_phone_slow4g") or {}).get("median") or {}
    if lcp and (lcp.get("headline_readable_ms") is None or lcp["headline_readable_ms"] > 2500):
        fails.append(f"slow phone: the headline is readable only after {lcp.get('headline_readable_ms')} ms (good is 2500)")
    if lcp and (lcp.get("lcp_ms") or 0) > 2500:
        fails.append(f"slow phone: LCP {lcp.get('lcp_ms')} ms (good is 2500)")
    paths = report.get("first_screen_paths") or {}
    way = paths.get("way-in") or {}
    if way and not way.get("skipped") and not (way.get("mode") == "still" and way.get("form_in_view")):
        fails.append(f"slow phone: a tap on the way in before the film did not land on the form: {way}")
    reading = paths.get("reading") or {}
    if reading and "mode" in reading and not (reading["mode"] == "still" and reading.get("y", 0) > 0):
        fails.append(f"slow phone: someone reading before the script ran was taken away from it: {reading}")
    for case, st in paths.items():
        if isinstance(st, dict) and st.get("error"):
            fails.append(f"slow phone: the first screen's {case} path could not be checked: {st['error']}")
    moved = (report.get("lcp_phone_slow4g") or {}).get("first_screen_moved_px") or 0
    if moved > 2:
        fails.append(f"the first screen's line or way in moved {moved} px when the film took over")
    for name, st in (report.get("pricing") or {}).items():
        if isinstance(st, dict) and st.get("overflow_x"):
            fails.append(f"pricing: the page scrolls sideways at {st['viewport']}")
        for row in (st or {}).get("estimator") or []:
            # billing's rule (saas/jobs/service.py): at most one Short per 30 s of video, Shorts of about 30 s, and a
            # job costs max(its minutes, 3 x the Shorts' minutes rounded up)
            k = min(row["k"], 2 * row["m"])
            fin = 3 * math.ceil(k * 30 / 60)
            want = {"cap": 2 * row["m"], "k_shown": k, "fin": fin, "charged": max(row["m"], fin),
                    "win": "shorts" if fin > row["m"] else "video"}
            got = {key: row[key] for key in want}
            if got != want:
                fails.append(f"pricing: the estimator at {row['m']} min and {row['k']} Shorts shows {got}, not {want}")
    report["verdict"] = {"failed": fails, "ok": not fails}
    report["errors"] = errors
    (out / "checks.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1)[:8000])
    return 1 if errors else 0


def gpu(args, out: Path, errors: list) -> int:
    """Whatever GL this machine has: headless and headed Chrome, no SwiftShader flags."""
    report: dict = {"note": "real-time passes without SwiftShader; 'webgl.renderer' says what actually drew"}
    kinds = [args.only] if args.only else ["desktop", "phone"]
    with sync_playwright() as pw:
        for headless in (True, False):
            for kind in kinds:
                key = f"{kind}-{'headless' if headless else 'headed'}"
                try:
                    report[key] = measure(pw, args.base, kind, errors, args=["--ignore-gpu-blocklist"],
                                          headless=headless)
                except Exception as exc:
                    errors.append(f"{key} failed: {type(exc).__name__}: {exc}")
    report["errors"] = errors
    (out / "gpu.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(json.dumps(report, indent=1)[:6000])
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--base", default="http://127.0.0.1:8080")
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", default="", help="desktop or phone")
    ap.add_argument("--gpu", action="store_true", help="real-time passes only, on this machine's own GL")
    ap.add_argument("--path", default="/preview/d/", help="the page: / (D as the home page) or /preview/d/")
    ap.add_argument("--keys", action="store_true", help="the consent banner and Turnstile pass (see the docstring)")
    ap.add_argument("--perf", action="store_true",
                    help="the checks pass: 4x CPU perf, scroll sync, header overlap, hero CTA, price sweep (checks.json)")
    ap.add_argument("--gpu-checks", action="store_true", help="with --perf: use this machine's GL, not SwiftShader")
    ap.add_argument("--perf-only", action="store_true", help="with --perf: only the 4x CPU performance pass")
    args = ap.parse_args()
    global PATH, TAG
    PATH = page_path(args.path)
    TAG = page_tag(PATH)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    if args.perf:
        return checks(args, out, errors)
    if args.gpu:
        return gpu(args, out, errors)
    if args.keys:
        report = {}
        with sync_playwright() as pw:
            for kind in ([args.only] if args.only else ["desktop", "phone"]):
                try:
                    report[kind] = keys(pw, args.base, out, kind, errors)
                except Exception as exc:
                    errors.append(f"{kind} keys failed: {type(exc).__name__}: {exc}")
        report["errors"] = errors
        (out / "keys.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        print(json.dumps(report, indent=1)[:4000])
        return 1 if errors else 0
    report: dict = {"note": "frame timings are from GitHub's CPU-only runner (SwiftShader WebGL); they show the "
                            "page's JavaScript cost per frame, not a visitor's GPU"}
    kinds = [args.only] if args.only else ["desktop", "phone"]
    try:
        with sync_playwright() as pw:
            for kind in kinds:
                report[kind] = {}
                for part, fn in (("recording", record), ("real_time", measure), ("reduced_motion", reduced)):
                    try:
                        report[kind][part] = fn(pw, args.base, out, kind, errors) if fn is not measure                             else fn(pw, args.base, kind, errors)
                    except Exception as exc:  # keep going: the other parts are still worth seeing
                        errors.append(f"{kind} {part} failed: {type(exc).__name__}: {exc}")
    finally:
        report["errors"] = errors
        (out / "metrics.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        for kind in kinds:
            shutil.rmtree(out / f"{kind}-frames", ignore_errors=True)
    print(json.dumps(report, indent=1)[:6000])
    if errors:
        print("errors:\n" + "\n".join(errors), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
