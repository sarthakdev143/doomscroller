// The opening's timeline (scenes 1-3): one playhead, a fractional film frame, that is a pure function of the scroll
// position. The film and the words read the same number, so they can never drift apart, and scrolling back plays
// everything backwards exactly.
//
//   after the loader's cut  the intro runs frames 1-40 on its own clock (the strip lights up), and any scroll made
//                           meanwhile is added on top, so taking over is seamless
//   scroll                  sets the playhead through MAP: each beat's rest gets a full screen of scroll or more,
//                           with its line fully readable the whole time; the moves between them get their own
//   rest                    held still for a moment on a rest, the film drifts slowly across that rest (it was
//                           rendered with a slow camera drift there), and stops drifting the moment the hand moves
//   drag                    pulls the film forward or back, elastically; let go and it springs home
//   pointer                 a small warm light on the glass (film.js)

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const smooth = (t) => {
  const x = clamp(t, 0, 1);
  return x * x * (3 - 2 * x);
};
// the page's one easing family: a soft cubic in and out
export const ease = (t) => {
  const x = clamp(t, 0, 1);
  return x < 0.5 ? 4 * x * x * x : 1 - (-2 * x + 2) ** 3 / 2;
};

/** Scroll (in screens, from the top of the opening) -> film frame. Rests are flat-ish stretches of a screen or more. */
export function storyMap(b) {
  const part = b.cut[1] + Math.round(0.25 * (b.s3[0] - b.cut[1])); // the pieces have parted; the decks start to gather
  return [
    [0, b.s1[0]],
    [1.0, b.s1[1]], //   scene 1 rests: "Long video in." and the way in
    [2.5, b.s2[0]], //   along the strip
    [3.6, b.s2[1]], //   scene 2 rests: "We find the moments worth posting."
    [4.6, b.cut[1]], //  the four blades fall, slowly enough to follow
    [5.3, part], //      the strip parts; the unchosen pieces drop
    [6.7, b.s3[0]], //   the chosen stretches gather into decks and stand up
    [7.9, b.s3[1]], //   scene 3 rests: "Cut on the sentence."
  ];
}

/** Each line's [in from, in to, out from, out to], in the same screens as storyMap. Line 1 comes in with the intro. */
export const LINE_WINDOWS = {
  1: [null, null, 1.0, 1.3],
  2: [2.15, 2.5, 3.6, 3.85],
  3: [4.95, 5.3, Infinity, Infinity],
};

export class Story {
  constructor({ manifest, story, lines, cta, cue, hover, first = false }) {
    this.m = manifest;
    this.F = manifest.frames;
    this.beats = manifest.beats;
    this.map = storyMap(manifest.beats);
    this.units = this.map[this.map.length - 1][0];
    this.plateaus = [manifest.beats.s1, manifest.beats.s2, manifest.beats.s3];
    this.el = story;
    this.lines = lines; // n -> .d-line__in
    this.cta = cta; // the way in, under line 1 (d_plus)
    this.cue = cue;
    this.hover = hover;
    // the live page paints its first screen before the film (body.d-first): line 1 and the way in are already up, so
    // there is no intro to rise with; the film comes in behind them, at the frame the scroll gives
    this.first = first;
    this.top = 0;
    this.range = 1;
    this.intro = null; // start time of the intro clock
    this.introY = 0; // the scroll position when the intro started
    this.lastInput = 0;
    this.drift = { amp: 0, phase: 0, value: 0 };
    this.after = 0; // 0..1: scene 4 is taking over; the opening's lines step aside
    this.holdEnd = false; // scene 4's handoff: the film rests on its last frame, where the decks were measured
    this.tail = 0; // 0..1: how far through scenes 4-7; the film's last move sways with it, so the scroll is felt
    this.drag = { on: false, x0: 0, y0: 0, base: 0, offset: 0, axis: null };
    this.light = { x: 0.5, y: 0.55, tx: 0.5, ty: 0.55, k: 0, tk: 0, moved: 0 };
    this.head = this.map[0][1];
    this.scrollHead = this.head;
    this.dir = 1;
    this.written = new Map();
    this.stage = null;
  }

  /** On layout only: where the opening starts and how much scroll it has. */
  layout(scrollY) {
    const r = this.el.getBoundingClientRect();
    this.top = r.top + scrollY;
    this.range = Math.max(1, this.el.offsetHeight - window.innerHeight);
  }

  /** Scroll position -> screens into the opening (MAP's unit), from the layout measured on resize. */
  units_(y) {
    return (clamp((y - this.top) / this.range, 0, 1)) * this.units;
  }

  frameAtUnits(u) {
    const m = this.map;
    for (let i = 0; i < m.length - 1; i++) {
      if (u <= m[i + 1][0]) {
        const t = (u - m[i][0]) / (m[i + 1][0] - m[i][0]);
        return m[i][1] + (m[i + 1][1] - m[i][1]) * t;
      }
    }
    return m[m.length - 1][1];
  }

  /** The film frame the scroll alone puts on screen at y (the review checks the page against this). */
  expect(y) {
    return this.frameAtUnits(this.units_(y));
  }

  /** Scroll position for a point of MAP (screens), for anyone who needs to go there (the recordings). */
  yAt(units) {
    return this.top + (clamp(units, 0, this.units) / this.units) * this.range;
  }

  startIntro(now, y) {
    this.intro = now;
    this.introY = y;
    this.lastInput = now;
  }

  input(now) {
    this.lastInput = now;
  }

  bind(stage) {
    this.stage = stage;
    // drag to scrub: horizontal drags anywhere on the film (links, controls and the later scenes keep their own)
    const down = (e) => {
      if (e.button !== 0 || e.target.closest("a, button, input, select, label, summary, .d-foot, .d-after, .d-head")) return;
      Object.assign(this.drag, { on: true, x0: e.clientX, y0: e.clientY, base: this.drag.offset,
        axis: e.pointerType === "mouse" ? "x" : null });
      this.setLight(e.clientX, e.clientY, 1);
      this.lastInput = performance.now();
    };
    const move = (e) => {
      if (this.hover || this.drag.on) this.setLight(e.clientX, e.clientY, 1);
      if (!this.drag.on) return;
      const dx = e.clientX - this.drag.x0;
      const dy = e.clientY - this.drag.y0;
      if (!this.drag.axis && Math.hypot(dx, dy) > 8) this.drag.axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
      if (this.drag.axis !== "x") return;
      document.documentElement.classList.add("d-dragging");
      // pulling the strip left brings later footage in: forward in time; the further you pull, the harder it gets
      const raw = this.drag.base - (dx / window.innerWidth) * 64;
      this.drag.offset = 28 * Math.tanh(raw / 28);
      this.lastInput = performance.now();
    };
    const up = () => {
      if (!this.drag.on) return;
      this.drag.on = false;
      document.documentElement.classList.remove("d-dragging");
      if (!this.hover) this.light.tk = 0;
      this.lastInput = performance.now();
    };
    window.addEventListener("pointerdown", down, { passive: true });
    window.addEventListener("pointermove", move, { passive: true });
    window.addEventListener("pointerup", up, { passive: true });
    window.addEventListener("pointercancel", up, { passive: true });
    document.documentElement.addEventListener("pointerleave", () => {
      if (this.hover) this.light.tk = 0;
    });
  }

  setLight(x, y, k) {
    if (!this.stage) return;
    const [u, v] = this.stage.toFrame(x, y);
    const L = this.light;
    L.tx = u;
    L.ty = v;
    L.tk = k;
    L.moved = performance.now();
    if (L.k < 0.01) {
      L.x = u;
      L.y = v;
    }
  }

  /** One frame: the playhead from the scroll, the drift, the drag; the lines; then the state for the film. */
  update(y, now, dt) {
    const b = this.beats;
    const u = this.units_(y);
    let frame = this.frameAtUnits(u);
    if (u >= this.units && this.tail > 0) {
      // past the opening: scrolling through scenes 4-7 sways the film's last camera move there and back, twice,
      // within the frames the renderer already holds
      const sway = 0.5 - 0.5 * Math.cos(Math.PI * 2 * 2 * this.tail);
      frame = this.F - Math.min(12, this.F - b.s3[0]) * sway;
    }
    if (this.holdEnd) frame = this.F;

    // the intro: frames 1 .. intro end on the film's own clock; a scroll meanwhile adds on top of it
    let introOn = false;
    if (this.intro !== null) {
      const f = 1 + ((now - this.intro) / 1000) * this.m.fps;
      if (f < b.intro[1]) {
        introOn = true;
        frame = Math.min(frame, f + Math.max(0, frame - b.intro[1]));
      }
    }
    this.introOn = introOn;
    this.scrollHead = frame;

    // drifting across a rest, once the hand has been still for a moment
    const idle = (now - this.lastInput) / 1000;
    const rest = !introOn && !this.drag.on && !this.holdEnd ? this.plateaus.find(([a, z]) => frame >= a - 0.5 && frame <= z + 0.5) : null;
    const want = rest && idle > 0.7 ? smooth((idle - 0.7) / 1.4) : 0;
    this.drift.amp += (want - this.drift.amp) * (1 - Math.exp(-dt * (want > this.drift.amp ? 2.2 : 7)));
    if (this.drift.amp < 0.002) {
      this.drift.amp = 0;
      this.drift.phase = 0;
    } else {
      this.drift.phase += dt * ((Math.PI * 2) / 11);
    }
    let drift = 0;
    if (rest && this.drift.amp > 0) {
      const [a, z] = rest;
      const room = Math.min(frame - a, z - frame, (z - a) / 2) * 0.8 + (z - a) * 0.12;
      drift = Math.sin(this.drift.phase) * room * this.drift.amp;
      drift = clamp(frame + drift, a, z) - frame;
    }
    this.drift.value = drift;

    // the drag: an elastic offset that springs home when let go
    if (!this.drag.on && Math.abs(this.drag.offset) > 0.001) {
      this.drag.offset *= Math.exp(-dt * 4.2);
      if (Math.abs(this.drag.offset) < 0.01) this.drag.offset = 0;
    }
    const head = clamp(frame + drift + this.drag.offset, 1, this.F);
    if (Math.abs(head - this.head) > 0.001) this.dir = head > this.head ? 1 : -1;
    this.head = head;

    // the light trails the pointer a little, like something with mass; a held hand lets it settle to a glow
    const L = this.light;
    L.x += (L.tx - L.x) * (1 - Math.exp(-dt * 10));
    L.y += (L.ty - L.y) * (1 - Math.exp(-dt * 10));
    const still = L.moved ? (now - L.moved) / 1000 : 0;
    const wantK = L.tk * (this.drag.on ? 1 : 1 - 0.45 * smooth((still - 2.0) / 2.0));
    L.k += (wantK - L.k) * (1 - Math.exp(-dt * (wantK > L.k ? 6 : 1.6)));
    if (L.k < 0.003 && wantK === 0) L.k = 0;

    this.updateLines(u, introOn ? frame : null);
    if (this.cue) this.set(this.cue, "on", (this.first || this.intro !== null) && !introOn && u < 0.06 ? 1 : 0);
  }

  /** Write a property only when it changes (no style churn on frames where nothing moved). */
  set(el, key, value) {
    const prev = this.written.get(el)?.[key];
    if (prev === value) return false;
    if (!this.written.has(el)) this.written.set(el, {});
    this.written.get(el)[key] = value;
    if (key === "on") el.classList.toggle("is-on", !!value);
    else if (key === "y") el.style.transform = `translate3d(0, ${value}%, 0)`;
    else if (key === "o") el.style.opacity = value;
    else if (key === "pe") el.classList.toggle("is-live", !!value);
    return true;
  }

  lineState(n, u, introFrame) {
    const [i0, i1, o0, o1] = LINE_WINDOWS[n];
    let inn;
    if (i0 === null) {
      // line 1 rises as the intro ends: keyed to the intro's own frames, then held
      if (this.intro === null) inn = this.first ? 1 : 0;
      else if (introFrame !== null) inn = smooth((introFrame - (this.beats.intro[1] - 16)) / 16);
      else inn = 1;
    } else {
      inn = smooth((u - i0) / (i1 - i0));
    }
    const out = Math.max(o0 === Infinity ? 0 : smooth((u - o0) / (o1 - o0)), this.after);
    return [inn, out];
  }

  updateLines(u, introFrame) {
    for (const [n, el] of Object.entries(this.lines)) {
      const [inn, out] = this.lineState(n, u, introFrame);
      // a line is a mask: its words rise into it and leave upward
      const y = ((1 - inn) * 108 - out * 108).toFixed(2);
      this.set(el, "y", y);
      this.set(el.parentElement, "on", inn > 0.001 && out < 0.999 ? 1 : 0);
    }
    if (this.cta) {
      // the way in arrives with line 1, a beat after it, and leaves with it; live (clickable) only while it is there
      const [inn, out] = this.lineState(1, u, introFrame);
      const k = smooth((inn - 0.35) / 0.65) * (1 - smooth(out / 0.7));
      this.set(this.cta, "o", k.toFixed(3));
      this.set(this.cta, "y", ((1 - k) * 40).toFixed(2));
      this.set(this.cta, "on", k > 0.001 ? 1 : 0);
      this.set(this.cta, "pe", k > 0.6 ? 1 : 0);
    }
  }

  /** The state the film needs this frame. */
  filmState() {
    const L = this.light;
    return { head: this.head, dir: this.dir, pointer: [L.x, L.y, L.k] };
  }

  /** Every write this module made, undone (reduced motion switched on mid-film). */
  calm() {
    for (const [el, w] of this.written) {
      if ("y" in w) el.style.transform = "";
      if ("o" in w) el.style.opacity = "";
      if ("on" in w) el.classList.remove("is-on");
      if ("pe" in w) el.classList.remove("is-live");
    }
    this.written.clear();
  }
}
