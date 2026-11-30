// Landing direction D. Decides between the film and the stills, runs the loader, and then runs the page on one clock:
// once per display frame it reads the scroll position (scroll.js), lets every scene compute what it shows from that
// one number (story.js for the film's scenes, scenes.js for the rest), and posts the film's state to its
// renderer, which draws in a worker (stage.js, film-worker.js). Layout is measured only when it changes. The mode is
// stamped on <html data-d="film|still"> before anything is drawn, so styles (and anyone recording the page) can tell
// which one is showing.

import { Loader } from "./loader.js?v=f211a0031b";
import { Stage } from "./stage.js?v=eb1c996699";
import { Story } from "./story.js?v=0f2f651ddf";
import { Scenes } from "./scenes.js?v=e3bd5c7e26";
import { Scroller } from "./scroll.js?v=1defb7a2ca";
import { Join } from "./join.js?v=729860259d";

const root = document.documentElement;
const storyEl = document.querySelector("[data-d-story]");
const loaderEl = document.querySelector("[data-d-loader]");
const stageEl = document.querySelector("[data-d-stage]");
const canvas = document.querySelector("[data-d-canvas]");
const reduce = window.matchMedia("(prefers-reduced-motion: reduce)");
const params = new URLSearchParams(window.location.search);
const capture = params.has("capture");
const hover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
// The live page (d.html's d_plus) paints its first screen itself: scene 1's still, line 1 and the way in, where the film
// puts them. The loader counts over that screen instead of covering it, and at the cut the film fades in behind it.
const first = document.body.classList.contains("d-first");
const REVEAL_MS = 700;

const probe = { mode: null, phase: null, error: null, marks: {}, bytes: { critical: 0, all: 0, light: 0 } };
window.__d = probe;
const perf = { work: [], intervals: [], quality: 0, steps: [], layouts: [], slow: [] };

function mark(name) {
  try {
    performance.mark(`d:${name}`);
  } catch (_) {
    /* marks are for measuring only */
  }
  probe.marks[name] = Math.round(performance.now());
}

function webgl2() {
  try {
    return !!document.createElement("canvas").getContext("webgl2");
  } catch (_) {
    return false;
  }
}

const join = new Join(document.querySelector("#join"));

function toStill(reason) {
  probe.mode = "still";
  probe.reason = reason;
  probe.phase = null;
  root.dataset.d = "still";
  delete root.dataset.dPhase;
  if (loaderEl) loaderEl.hidden = true;
  if (probe.loop) cancelAnimationFrame(probe.loop);
  probe.loop = null;
  // the calm version keeps scenes 4-7 (the Shorts, the price, the way in), without the film or its motion; if the film
  // was already running, its scenes go calm rather than a second set binding the same controls
  probe.story?.calm();
  probe.story = null;
  for (const el of document.querySelectorAll(".d-still")) el.style.opacity = ""; // a fade the film had begun
  let scenes = probe.scenes;
  if (scenes) scenes.calm();
  else scenes = new Scenes({ probe, filmMode: false, capture, reduce: reduce.matches });
  probe.scenes = scenes;
  scenes.layout(window.scrollY);
  let last = 0;
  const loop = (t) => {
    probe.loop = requestAnimationFrame(loop);
    const dt = last ? clamp((t - last) / 1000, 0, 0.1) : 1 / 60;
    last = t;
    scenes.update(window.scrollY, t, dt);
  };
  probe.loop = requestAnimationFrame(loop);
}

/** The way in from the first screen (and the header): a cut to it, not a fly-through the whole film. */
function bindCtas(scroller, scenes) {
  const veil = document.createElement("div");
  veil.className = "d-veil";
  veil.setAttribute("aria-hidden", "true");
  document.body.append(veil);
  const state = { t0: 0, jumped: true, active: false };
  for (const a of document.querySelectorAll("a[data-d-cta]")) {
    if (a.getAttribute("href") !== "#join") continue; // live: the link goes where it says
    a.addEventListener("click", (e) => {
      if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      Object.assign(state, { t0: performance.now(), jumped: false, active: true });
    });
  }
  return (now) => {
    if (!state.active) return;
    const t = (now - state.t0) / 1000;
    // down to black in 0.22 s, cut, back up in 0.42 s
    let k;
    if (t < 0.22) k = t / 0.22;
    else {
      if (!state.jumped) {
        state.jumped = true;
        scroller.jump(scenes.joinTop);
        join.focus();
      }
      k = 1 - clamp((t - 0.22) / 0.42, 0, 1);
    }
    k = k * k * (3 - 2 * k);
    veil.style.opacity = k.toFixed(3);
    veil.classList.toggle("is-on", k > 0.001);
    if (t > 0.7) {
      state.active = false;
      veil.style.opacity = "0";
      veil.classList.remove("is-on");
    }
  };
}

async function boot() {
  if (!storyEl || !loaderEl || !canvas || !stageEl) return;
  if (reduce.matches) return toStill("reduced-motion");
  if (!webgl2() || !("createImageBitmap" in window) || !window.fetch) return toStill("no-webgl2");
  // someone already reading the first screen's page (it was up before this script) keeps it: the film would take
  // them back to the top. A reload or a step back restores its own position, and gets the film as before.
  const nav = performance.getEntriesByType?.("navigation")?.[0];
  if (first && window.scrollY > 4 && !(nav && (nav.type === "reload" || nav.type === "back_forward"))) {
    return toStill("reading");
  }
  probe.mode = "film";
  root.dataset.d = "film";
  root.dataset.dPhase = "load";
  probe.phase = "load";
  if ("scrollRestoration" in history) history.scrollRestoration = "manual";
  window.scrollTo(0, 0);
  reduce.addEventListener?.("change", (e) => {
    if (e.matches) toStill("reduced-motion");
  });

  const giveUp = setTimeout(() => {
    if (probe.phase === "load") toStill("timeout");
  }, 25000);
  if (first) {
    // the way in is live from the first paint; a jump to the form before the film is ready goes to the calm page
    // (main.js's own cut to the form only exists once the film runs), where the browser's own jump lands on it
    for (const a of document.querySelectorAll('a[data-d-cta][href="#join"]')) {
      a.addEventListener("click", () => {
        if (probe.phase === "load") toStill("way-in");
      });
    }
  }

  const loader = new Loader(loaderEl);
  let loaderRaf = 0;
  const spin = (now) => {
    if (probe.mode !== "film") return;
    loader.tick(now);
    loaderRaf = requestAnimationFrame(spin);
  };
  loaderRaf = requestAnimationFrame(spin);

  const manifestUrl = storyEl.dataset.dFilm;
  const base = manifestUrl.slice(0, manifestUrl.lastIndexOf("/") + 1);
  const manifest = await (await fetch(manifestUrl, { credentials: "same-origin" })).json();
  const portrait = () => window.innerHeight > window.innerWidth * 1.05;
  const camName = portrait() && manifest.cams.phone ? "phone" : "desk";
  probe.cam = camName;

  // the loader counts the bytes of the critical pack as they arrive (the renderer fetches them, in its worker)
  const stage = new Stage(canvas, { manifest, base, cam: camName, hover, local: params.has("local"), immediate: capture });
  probe.stage = stage;
  stage.onProgress = (n) => {
    const critical = stage.bytes.total;
    probe.bytes.critical = n;
    loader.set(n / critical);
  };
  stage.onMark = (name) => {
    if (name === "film-loaded") probe.bytes.all = stage.bytes.all;
    if (name === "light-loaded") probe.bytes.light = stage.bytes.light;
    if (name === "film-loaded" || name === "light-loaded") mark(name);
  };
  stage.start(stageEl);
  await stage.critical;
  loader.set(1);
  mark("critical-loaded");
  // the first frame drawn is the one the film starts on: the intro's dark first frame, or, behind a first screen that
  // is already up, the frame the scroll gives at the top (the still's own rest)
  stage.post({ head: first ? manifest.beats.s1[0] : 1, dir: 1, pointer: [0.5, 0.5, 0], dim: 1, quality: 0, light: hover });
  await Promise.race([stage.first, new Promise((r) => setTimeout(r, 6000))]);
  mark("first-frame");
  if (document.fonts?.ready) await Promise.race([document.fonts.ready, new Promise((r) => setTimeout(r, 1500))]);

  // wait for the number to reach 100 on its own clock, hold a beat, then cut
  await new Promise((resolve) => {
    const wait = (now) => {
      if (probe.mode !== "film") return;
      if (loader.tick(now)) resolve();
      else requestAnimationFrame(wait);
    };
    requestAnimationFrame(wait);
  });
  cancelAnimationFrame(loaderRaf);
  await new Promise((r) => setTimeout(r, 280));
  if (probe.mode !== "film") return;
  clearTimeout(giveUp);

  const lines = {};
  storyEl.querySelectorAll("[data-d-line]").forEach((el) => {
    lines[el.dataset.dLine] = el.querySelector(".d-line__in");
  });
  const story = new Story({
    manifest,
    story: storyEl,
    lines,
    cta: storyEl.querySelector("[data-d-cta]"),
    cue: storyEl.querySelector("[data-d-cue]"),
    hover,
    first,
  });
  story.bind(stage);
  probe.story = story;
  const scenes = new Scenes({ story, stage, manifest, probe, filmMode: true, capture, reduce: false });
  probe.scenes = scenes;
  // the recordings scroll the page themselves (and step a fake clock), so they get the browser's own scroll
  const scroller = new Scroller({ smooth: !capture });
  probe.scroller = scroller;
  const veil = bindCtas(scroller, scenes);

  // the first screen's still fades out over the film, which is drawn lit behind it, on the page's own clock
  const still = first ? storyEl.querySelector(".d-scene--1 .d-still") : null;
  let revealFrom = null;
  const reveal = (now) => {
    if (!still || revealFrom === null) return;
    const k = clamp((now - revealFrom) / REVEAL_MS, 0, 1);
    still.style.opacity = (1 - k * k * (3 - 2 * k)).toFixed(3);
    if (k >= 1) {
      revealFrom = null;
      root.dataset.dLit = "";
      still.style.opacity = "";
      mark("lit");
    }
  };

  // layout: measured when it changes (a resize, the page's height, fonts), at the start of a frame, never mid-frame
  let dirty = true;
  let why = "start";
  const relayout = (reason) => () => {
    dirty = true;
    why = why ? `${why},${reason}` : reason;
  };
  window.addEventListener("resize", relayout("resize"));
  window.addEventListener("load", relayout("load"));
  document.fonts?.ready?.then(relayout("fonts")).catch(() => {});
  if (typeof ResizeObserver !== "undefined") new ResizeObserver(relayout("body")).observe(document.body);
  const layout = () => {
    dirty = false;
    const l0 = performance.now();
    const y = window.scrollY;
    scroller.measure();
    story.layout(y);
    scenes.layout(y);
    stage.measure(stageEl);
    // turning a phone (or resizing across portrait) swaps to the other camera's frames, without a second loader
    const want = portrait() && manifest.cams.phone ? "phone" : "desk";
    if (want !== stage.camName) {
      stage.swap(want);
      probe.cam = want;
    }
    perf.layouts.push([Math.round(l0), Math.round((performance.now() - l0) * 10) / 10, why]);
    if (perf.layouts.length > 60) perf.layouts.shift();
    why = "";
  };

  // quality: a machine that cannot hold its display's frame rate while the page moves drops the pointer light, then
  // pixels (never the motion). The display's own rate is learnt from frames where nothing moves, so a 48 or 40 Hz
  // screen is not mistaken for a slow machine.
  let quality = 0;
  let windowStart = 0;
  let slow = 0;
  let refresh = 0; // the display's own frame interval, learnt from frames where nothing moves
  const idle = [];
  const govern = (t, interval, moving) => {
    if (capture || document.hidden) return;
    if (!moving) {
      idle.push(interval);
      if (idle.length >= 40) {
        const s = idle.sort((a, b) => a - b);
        const med = s[Math.floor(s.length / 2)];
        refresh = refresh ? Math.min(refresh, med) : med;
        idle.length = 0;
      }
      return;
    }
    perf.steps.push(interval);
    if (!windowStart) windowStart = t;
    if (t - windowStart < 1500) return;
    const s = perf.steps.slice().sort((a, b) => a - b);
    const p75 = s[Math.floor(s.length * 0.75)] || 16;
    perf.steps.length = 0;
    windowStart = t;
    perf.refresh = refresh;
    slow = p75 > Math.max(refresh || 16.7, 12) * 1.45 ? slow + 1 : 0;
    if (slow >= 2 && quality < 3) {
      quality++;
      slow = 0;
      perf.quality = quality;
      mark(`quality-${quality}`);
    }
  };

  let last = 0;
  let lastY = -1;
  const frame = (now) => {
    probe.loop = requestAnimationFrame(frame);
    if (probe.mode !== "film") return;
    const t0 = performance.now();
    const dt = last ? clamp((now - last) / 1000, 0, 0.1) : 1 / 60;
    if (last) {
      perf.intervals.push(now - last);
      if (perf.intervals.length > 1800) perf.intervals.shift();
    }
    last = now;
    try {
      if (dirty) layout();
      const y = scroller.tick(dt);
      const moving = Math.abs(y - lastY) > 0.25 || story.drag.on;
      if (moving) story.input(now);
      lastY = y;
      // scene 4 decides how far it has taken over (and the film's hold, dim and sway) before the film's frame is set
      const ta = performance.now();
      scenes.update(y, now, dt);
      const tb = performance.now();
      story.update(y, now, dt);
      const tc = performance.now();
      stage.post({ ...story.filmState(), dim: scenes.dim, quality, light: hover && quality < 1 });
      stage.tick();
      veil(now);
      reveal(now);
      const td = performance.now();
      if (td - t0 > 16 && perf.slow.length < 40) {
        perf.slow.push({ at: Math.round(t0), y: Math.round(y), pre: Math.round(ta - t0), scenes: Math.round(tb - ta),
          story: Math.round(tc - tb), post: Math.round(td - tc) });
      }
      govern(now, perf.intervals[perf.intervals.length - 1] || 16.7, moving);
    } catch (err) {
      if (!probe.error) probe.error = String(err && err.stack ? err.stack : err);
    }
    const spent = performance.now() - t0;
    perf.work.push(spent);
    if (perf.work.length > 1800) perf.work.shift();
  };

  // the cut: the loader goes and the film is there, in the same frame
  requestAnimationFrame((now) => {
    layout();
    if (first) {
      story.input(now);
      revealFrom = now;
    } else {
      story.startIntro(now, window.scrollY);
    }
    loader.cut();
    root.dataset.dPhase = "film";
    probe.phase = "film";
    mark("cut");
    frame(now);
  });
}

/** For recordings and measurements: the state, the timeline, a way to draw now, and the page's own timings. */
probe.snapshot = () => {
  const s = probe.story;
  const st = probe.stage;
  const film = st && st.mode;
  return {
    mode: probe.mode,
    phase: probe.phase,
    cam: probe.cam,
    renderer: film || null,
    y: Math.round(window.scrollY),
    head: s ? s.scrollHead : null, // what the scroll alone puts on screen
    drawn: st ? st.ack.head : null, // what the renderer last drew (the scroll, plus a rest's drift or a drag)
    drift: s ? s.drift.value : 0,
    target: s ? s.scrollHead : null,
    settled: st ? st.pending() === 0 : false,
    pending: (st ? st.pending() : 0) + (probe.scenes && probe.scenes.busy() ? 1 : 0),
    quality: perf.quality,
    marks: probe.marks,
    bytes: probe.bytes,
    error: probe.error || (st && st.error) || null,
  };
};
/** The film frame the scroll alone gives at y: the page must show exactly this (scripts/landing_preview checks it). */
probe.expect = (y) => {
  const s = probe.story;
  const sc = probe.scenes;
  if (!s || !sc) return null;
  const p4 = sc.pin(4);
  if (p4 && y > p4.start + 2) {
    const q4 = sc.at(p4, y).q;
    if (q4 < 0.3) return s.F;
    const tail = clamp((y - p4.start) / Math.max(1, sc.max - p4.start), 0, 1);
    const sway = 0.5 - 0.5 * Math.cos(Math.PI * 2 * 2 * tail);
    return s.F - Math.min(12, s.F - s.beats.s3[0]) * sway;
  }
  return s.expect(y);
};
/** Where things are, in scroll positions: the opening's map and each pinned screen's stretch. */
probe.timeline = () => {
  const s = probe.story;
  const sc = probe.scenes;
  if (!sc) return null;
  const pins = {};
  for (const p of sc.pins) pins[p.n] = { start: Math.round(p.start), end: Math.round(p.end) };
  const plus = {};
  for (const x of sc.plus ? sc.plus.screens : []) if (x.g) plus[x.id] = { start: Math.round(x.g.start), end: Math.round(x.g.end) };
  return {
    vh: window.innerHeight,
    max: Math.round(sc.max),
    story: s ? { top: Math.round(s.top), range: Math.round(s.range), units: s.units,
      map: s.map.map(([u, f]) => [Math.round(s.yAt(u)), f]) } : null,
    pins, plus, join: Math.round(sc.joinTop || 0),
  };
};
probe.draw = () => {
  const s = probe.story;
  const sc = probe.scenes;
  const now = performance.now();
  if (sc) sc.update(window.scrollY, now, 0);
  if (s && probe.stage) {
    s.update(window.scrollY, now, 0); // after the scenes, as on every frame
    probe.stage.post({ ...s.filmState(), dim: sc ? sc.dim : 1 });
    return probe.stage.drawNow();
  }
  return Promise.resolve(null);
};
probe.perf = async (reset) => {
  if (reset) {
    perf.work.length = 0;
    perf.intervals.length = 0;
    return null;
  }
  const worker = probe.stage ? await probe.stage.report() : null;
  return { work: perf.work.slice(), intervals: perf.intervals.slice(), quality: perf.quality,
    layouts: perf.layouts.slice(), slow: perf.slow.slice(),
    renderer: probe.stage ? probe.stage.mode : null, film: worker };
};

boot().catch((err) => {
  probe.error = String(err && err.message ? err.message : err);
  toStill("error");
});
