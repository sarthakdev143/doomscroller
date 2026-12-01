// Scenes 4-7. Each is a pinned screen: it scrolls in with the page, holds still (pinned) for its own stretch of
// scroll while its one interaction plays out, and scrolls away with the page. Everything it shows is a function of the
// scroll position, so it stops when the hand stops and plays backwards when scrolled back. Nothing here scrolls the
// page by itself.
//
//   4  "Every word, captioned."  The left deck the film ends on becomes the real Short: the video starts exactly over
//      the deck's face (film.json measured where it lands on screen) and grows into its place while the film dims
//      behind it. Tap it to pause, drag the line under it to scrub, and the sound is one tap away.
//   5  "Ready to post."  The three Shorts on a shelf, each with its real AI title and a suggested time from the
//      product's own rules (saas/jobs/schedule.py), in the visitor's time zone. The scroll steps the shelf card by
//      card, holding on each; a drag or flick moves it too, and it always settles on a whole card.
//   6  The price per minute.  One control: the length of a video. The price and the number of Shorts are read from
//      the table the server rendered from billing's own rule (saas/web/redesign.py d_quotes), so the page has no
//      price arithmetic of its own; the frozen approved page, which has no table, falls back to quote() below.
//   7  The way in.
//
// The page's layout is measured only when it changes (main.js calls layout()); a frame only reads the scroll position
// it is given and writes transforms and opacities.
//
// The optional screens (the publish package and six questions, d.html's d_plus) live in plus.js, loaded only when
// they are on the page; this file calls it from layout, update and calm.

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const smooth = (t) => {
  const x = clamp(t, 0, 1);
  return x * x * (3 - 2 * x);
};
const ease = (t) => {
  const x = clamp(t, 0, 1);
  return x < 0.5 ? 4 * x * x * x : 1 - (-2 * x + 2) ** 3 / 2;
};
const mix = (a, b, t) => a + (b - a) * t;

/**
 * The CSS matrix3d that maps a w x h box (transform-origin 0 0) onto four points, in order top-left, top-right,
 * bottom-right, bottom-left: a homography, so the box sits in perspective exactly where the points are.
 */
export function quadMatrix(w, h, q) {
  const [[x0, y0], [x1, y1], [x2, y2], [x3, y3]] = q;
  const dx1 = x1 - x2;
  const dx2 = x3 - x2;
  const dx3 = x0 - x1 + x2 - x3;
  const dy1 = y1 - y2;
  const dy2 = y3 - y2;
  const dy3 = y0 - y1 + y2 - y3;
  let g = 0;
  let k = 0;
  if (Math.abs(dx3) > 1e-9 || Math.abs(dy3) > 1e-9) {
    const det = dx1 * dy2 - dx2 * dy1 || 1e-9;
    g = (dx3 * dy2 - dx2 * dy3) / det;
    k = (dx1 * dy3 - dx3 * dy1) / det;
  }
  const a = x1 - x0 + g * x1;
  const b = x3 - x0 + k * x3;
  const d = y1 - y0 + g * y1;
  const e = y3 - y0 + k * y3;
  const m = [a / w, d / w, 0, g / w, b / h, e / h, 0, k / h, 0, 0, 1, 0, x0, y0, 0, 1];
  return `matrix3d(${m.map((v) => +v.toPrecision(8)).join(",")})`;
}

/** Four points in any order -> top-left, top-right, bottom-right, bottom-left (fine for a mildly tilted face). */
export function corners(pts) {
  const by = (f) => pts.reduce((best, pt) => (f(pt) < f(best) ? pt : best));
  return [by((p) => p[0] + p[1]), by((p) => p[1] - p[0]), by((p) => -(p[0] + p[1])), by((p) => p[0] - p[1])];
}

/** Scene 6's rule; saas/web/redesign.py d_quote computes the same from the same numbers. Only the frozen approved
 *  page uses it: the live page reads the server's table (data-quotes). */
export function quote(minutes, p) {
  const n = p.multiplier;
  const per = p.short_seconds;
  // the most Shorts whose finished minutes, rounded up as billing rounds them, cost no more than the source; there is
  // no cap per job, and Shorts never overlap, so they can't run longer, together, than the video itself
  const most = Math.max(1, Math.floor((minutes * 60) / per));
  let shorts = 1;
  for (let k = 1; k <= most; k++) if (n <= 0 || n * Math.ceil((k * per) / 60) <= minutes) shorts = k;
  const credits = Math.max(minutes, n * Math.ceil((shorts * per) / 60));
  const amount = (credits * p.per_credit_minor) / 100;
  return { minutes, shorts, credits, amount };
}

/** The next posting windows under the product's rules (rules-v1), from now, in this browser's time zone. */
export function nextWindows(rules, now, count) {
  const out = [];
  const lead = new Date(now.getTime() + 30 * 60 * 1000);
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  for (let d = 0; d < 21 && out.length < count; d++) {
    const date = new Date(day.getFullYear(), day.getMonth(), day.getDate() + d);
    const weekend = date.getDay() === 0 || date.getDay() === 6;
    for (const hhmm of weekend ? rules.weekend : rules.weekday) {
      const [h, m] = hhmm.split(":").map(Number);
      const slot = new Date(date.getFullYear(), date.getMonth(), date.getDate(), h, m);
      if (slot >= lead) out.push(slot);
      if (out.length >= count) break;
    }
  }
  return out;
}

/** 0..n-1 through t in 0..1, holding on each card and moving between them (n-1 eased moves, holds between). */
export function stairs(t, n) {
  if (n < 2) return 0;
  let at = 0;
  const w = 0.5 / (n - 1);
  for (let k = 0; k < n - 1; k++) {
    const c = (k + 0.5) / (n - 1);
    at += ease((t - (c - w / 2)) / w);
  }
  return at;
}

export class Scenes {
  constructor({ story = null, stage = null, manifest = null, probe = {}, filmMode = false, capture = false, reduce }) {
    this.story = story;
    this.stage = stage;
    this.m = manifest;
    this.probe = probe;
    this.filmMode = filmMode;
    this.capture = capture;
    this.reduce = reduce;
    this.y = window.scrollY;
    this.vh = window.innerHeight;
    this.root = document.querySelector("[data-d-after]");
    this.pins = [...document.querySelectorAll("[data-d-pin]")].map((el) => ({
      n: Number(el.dataset.dPin),
      el,
      box: el.querySelector(".d-pin"),
      line: el.querySelector("[data-d-dline] .d-line__in"),
    }));
    this.join = document.querySelector(".d-scene--7");
    this.joinLine = this.join ? this.join.querySelector(".d-line__in") : null;
    this.credit = document.querySelector("[data-d-credit]");
    this.hero = document.querySelector("[data-d-hero]");
    this.controls = document.querySelector("[data-d-controls]");
    this.heroVideo = this.hero ? this.hero.querySelector("video") : null;
    this.scrubFill = document.querySelector("[data-d-scrub-fill]");
    this.shelf = document.querySelector("[data-d-shelf]");
    this.track = document.querySelector("[data-d-track]");
    this.cards = [...document.querySelectorAll("[data-d-card]")];
    this.drag = { on: false, offset: 0, base: 0, x0: 0, vel: 0, lastX: 0, lastT: 0 };
    this.videos = [...document.querySelectorAll("[data-d-video]")];
    this.clock = new Map(); // capture mode: each video's own clock (start time on the page's clock)
    this.queue = []; // videos waiting to start loading, one at a time
    this.lastLoad = -1e9;
    this.lastInput = 0;
    this.written = new Map();
    this.seen = new Set(); // calm layout: what is on screen (an IntersectionObserver keeps it)
    this.geoCache = new Map();
    this.bind();
    this.price();
    this.times();
    this.observe();
    this.plus = null;
    if (document.querySelector("[data-d-plus]")) {
      import("./plus.js?v=fe98e0d89a")
        .then(({ Plus }) => {
          this.plus = new Plus(this, { nextWindows });
          this.plus.measure();
        })
        .catch(() => {});
    }
  }

  // ---- layout (on resize and when the page's height changes, never per frame) ---------------------------------

  layout(scrollY) {
    this.vh = window.innerHeight;
    this.portrait = window.innerHeight > window.innerWidth * 1.05;
    this.geoCache.clear();
    for (const p of this.pins) Object.assign(p, this.geo(p.el, scrollY));
    if (this.join) this.joinTop = this.join.getBoundingClientRect().top + scrollY;
    this.max = Math.max(0, document.documentElement.scrollHeight - this.vh);
    if (this.cards.length) {
      // offsets, not client rects: the cards are scaled by their nearness, and a rect would include that
      const a = this.cards[0];
      this.pitch = this.cards[1] ? this.cards[1].offsetLeft - a.offsetLeft : a.offsetWidth;
      this.cardW = a.offsetWidth;
      this.shelfW = this.shelf.clientWidth;
    }
    if (this.hero) {
      // the hero's resting place (its CSS box), measured without its transform, in its pin's coordinates
      const t = this.hero.style.transform;
      this.hero.style.transform = "none";
      const r = this.hero.querySelector(".d-hero__frame").getBoundingClientRect();
      const pin = this.pin(4).box.getBoundingClientRect();
      // where the pin sits on screen while it is stuck: below the header, at the stage's own top
      this.heroRest = { x: r.left - pin.left, y: r.top - pin.top, w: r.width, h: r.height, pinLeft: pin.left,
        pinTop: this.pin(4).stickTop };
      this.hero.style.transform = t;
      this.written.delete(this.hero);
    }
    if (this.plus) this.plus.measure(scrollY);
  }

  /** A pinned section's geometry: when its pin sticks and unsticks, in scroll positions. */
  geo(el, scrollY = this.y) {
    if (this.geoCache.has(el)) return this.geoCache.get(el);
    const box = el.querySelector(".d-pin") || el;
    const top = el.getBoundingClientRect().top + scrollY;
    const height = el.offsetHeight;
    const cs = getComputedStyle(box);
    const stickTop = cs.position === "sticky" ? parseFloat(cs.top) || 0 : 0;
    const pinH = box.offsetHeight;
    const start = top - stickTop;
    const end = Math.max(start + 1, top + height - pinH - stickTop);
    const g = { top, height, pinH, stickTop, start, end, approach: Math.max(1, this.vh - stickTop) };
    this.geoCache.set(el, g);
    return g;
  }

  /** Where the scroll is in a pinned section: approach (scrolling in), q (pinned), departure (scrolling away). */
  at(g, y = this.y) {
    return {
      a: clamp((y - (g.start - g.approach)) / g.approach, 0, 1),
      q: clamp((y - g.start) / (g.end - g.start), 0, 1),
      d: clamp((y - g.end) / Math.max(1, g.pinH), 0, 1),
      stuck: y >= g.start && y <= g.end,
    };
  }

  pin(n) {
    return this.pins.find((p) => p.n === n);
  }

  q(n) {
    const p = this.pin(n);
    return p ? this.at(p).q : 0;
  }

  /** Scroll position for progress q through pinned scene n (the recordings and the checks go there). */
  yAt(n, q) {
    const p = this.pin(n);
    return p ? p.start + clamp(q, 0, 1) * (p.end - p.start) : 0;
  }

  // ---- input ---------------------------------------------------------------------------------------------------

  bind() {
    const input = () => {
      this.lastInput = performance.now();
    };
    for (const ev of ["wheel", "touchstart", "keydown", "pointerdown"]) {
      window.addEventListener(ev, input, { passive: true });
    }

    // scene 4: the sound, a tap to pause, a line to scrub
    const sound = document.querySelector("[data-d-sound]");
    if (sound && this.heroVideo) {
      sound.addEventListener("click", () => {
        const v = this.heroVideo;
        this.loadNow(v);
        v.muted = !v.muted;
        sound.setAttribute("aria-pressed", String(!v.muted));
        sound.querySelector("[data-d-sound-label]").textContent = v.muted ? "Sound off" : "Sound on";
        if (!v.muted && v.paused && !this.capture) v.play().catch(() => {});
      });
      this.hero.addEventListener("click", () => {
        const v = this.heroVideo;
        this.loadNow(v);
        if (v.paused) {
          this.userPaused = false;
          if (!this.capture) v.play().catch(() => {});
        } else {
          this.userPaused = true;
          v.pause();
        }
      });
    }
    const scrub = document.querySelector("[data-d-scrub]");
    if (scrub && this.heroVideo) {
      let box = null;
      const seek = (e) => {
        const v = this.heroVideo;
        if (!v.duration || !box) return;
        v.currentTime = clamp((e.clientX - box.left) / box.width, 0, 0.999) * v.duration;
        // under capture the video follows the page's clock: move the clock with it, or the next tick undoes the seek
        if (this.clock.has(v)) this.clock.set(v, performance.now() - v.currentTime * 1000);
      };
      scrub.addEventListener("pointerdown", (e) => {
        this.loadNow(this.heroVideo);
        box = scrub.getBoundingClientRect(); // measured once per drag, not per move
        scrub.setPointerCapture(e.pointerId);
        this.scrubbing = true;
        seek(e);
      });
      scrub.addEventListener("pointermove", (e) => this.scrubbing && seek(e));
      scrub.addEventListener("pointerup", () => (this.scrubbing = false));
      scrub.addEventListener("pointercancel", () => (this.scrubbing = false));
      scrub.addEventListener("keydown", (e) => {
        const v = this.heroVideo;
        if (!v.duration) return;
        if (e.key === "ArrowRight") v.currentTime = Math.min(v.duration - 0.05, v.currentTime + 1);
        if (e.key === "ArrowLeft") v.currentTime = Math.max(0, v.currentTime - 1);
      });
    }

    // scene 5: drag the shelf
    if (this.track) {
      this.track.addEventListener("pointerdown", (e) => {
        if (e.button !== 0) return;
        Object.assign(this.drag, { on: true, x0: e.clientX, y0: e.clientY, base: this.drag.offset,
          axis: e.pointerType === "mouse" ? "x" : null, lastX: e.clientX, lastT: performance.now(), vel: 0 });
        this.track.setPointerCapture(e.pointerId);
      });
      this.track.addEventListener("pointermove", (e) => {
        if (!this.drag.on) return;
        const dx = e.clientX - this.drag.x0;
        const dy = e.clientY - this.drag.y0;
        if (!this.drag.axis && Math.hypot(dx, dy) > 8) this.drag.axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
        if (this.drag.axis !== "x") return;
        document.documentElement.classList.add("d-dragging");
        this.drag.offset = this.drag.base - dx / (this.pitch || 300);
        const now = performance.now();
        this.drag.vel = (e.clientX - this.drag.lastX) / Math.max(1, now - this.drag.lastT);
        this.drag.lastX = e.clientX;
        this.drag.lastT = now;
        this.lastInput = now;
      });
      const up = () => {
        if (!this.drag.on) return;
        this.drag.on = false;
        document.documentElement.classList.remove("d-dragging");
        // a flick carries on a little, then the shelf settles on a whole card
        this.drag.offset -= (this.drag.vel * 220) / (this.pitch || 300);
      };
      this.track.addEventListener("pointerup", up);
      this.track.addEventListener("pointercancel", up);
    }

    // scene 6: the one control
    const range = document.querySelector("#d-minutes");
    if (range) {
      range.addEventListener("input", () => this.price());
      range.addEventListener("pointerdown", () => range.classList.add("is-live"));
      window.addEventListener("pointerup", () => range.classList.remove("is-live"));
    }
  }

  /** The calm layout has no pins: an IntersectionObserver says what is on screen, so nothing is measured per frame. */
  observe() {
    if (typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (e.isIntersecting) this.seen.add(e.target);
        else this.seen.delete(e.target);
      }
    }, { rootMargin: "10% 0px" });
    for (const el of [this.hero, this.shelf, document.querySelector("[data-d-pack]")]) if (el) io.observe(el);
  }

  visible(el) {
    return this.seen.has(el);
  }

  // ---- the price ----------------------------------------------------------------------------------------------

  price() {
    const box = document.querySelector("[data-d-price]");
    const range = document.querySelector("#d-minutes");
    if (!box || !range) return;
    const minutes = Number(range.value);
    let row = null;
    if (box.dataset.quotes) {
      this.quotes = this.quotes || JSON.parse(box.dataset.quotes);
      row = this.quotes.rows.find((r) => r[0] === minutes) || null;
    }
    const p = JSON.parse(box.dataset.price);
    let amount;
    let shorts;
    if (row) {
      [, shorts, , amount] = row;
    } else {
      const qt = quote(minutes, p);
      const fmt = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
      amount = `${p.symbol}${fmt.format(qt.amount)}`;
      shorts = qt.shorts;
    }
    box.querySelector("[data-d-amount]").textContent = amount;
    box.querySelector("[data-d-shorts]").textContent = String(shorts);
    box.querySelector("[data-d-minutes]").textContent = String(minutes);
    const unit = box.querySelector("[data-d-unit]");
    if (unit) unit.textContent = minutes === 1 ? "minute" : "minutes";
    range.style.setProperty("--d-fill", `${((minutes - 1) / (p.max_minutes - 1)) * 100}%`);
    range.setAttribute("aria-valuetext", `${minutes} ${minutes === 1 ? "minute" : "minutes"}: ${amount}, up to ${shorts} Shorts`);
  }

  times() {
    if (!this.shelf) return;
    const rules = JSON.parse(this.shelf.dataset.schedule);
    const slots = nextWindows(rules, new Date(), this.cards.length);
    const fmt = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" });
    document.querySelectorAll("[data-d-when]").forEach((el) => {
      const slot = slots[Number(el.dataset.dWhen)];
      if (slot) el.textContent = `Post ${fmt.format(slot)} · ${rules.label}`;
    });
  }

  // ---- videos -------------------------------------------------------------------------------------------------

  /** A video coming near: queued, and started one at a time (creating several media players in one frame was a
   *  long task on a slow machine). One that must play now (on screen, or tapped) starts at once. */
  load(v) {
    if (v && !v.getAttribute("src") && v.dataset.src && !this.queue.includes(v)) this.queue.push(v);
  }

  pumpVideos(now) {
    if (!this.queue.length || now - this.lastLoad < 220) return;
    this.lastLoad = now;
    this.loadNow(this.queue.shift());
  }

  loadNow(v) {
    const i = this.queue.indexOf(v);
    if (i >= 0) this.queue.splice(i, 1);
    if (v && !v.getAttribute("src") && v.dataset.src) {
      v.preload = "auto";
      // the Short starts on the frame the deck showed when the film ended
      const at = Number(v.dataset.handoff || 0);
      if (at && !this.capture) v.addEventListener("loadedmetadata", () => (v.currentTime = at), { once: true });
      v.src = v.dataset.src;
      v.load();
    }
  }

  /** Play or pause a video; under capture its clock is the page's (fake) clock, so recordings keep real time. */
  run(v, on, now) {
    if (!v) return;
    if (!on) {
      if (!v.paused) v.pause();
      this.clock.delete(v);
      if (v !== this.heroVideo || !this.userPaused) v.classList.remove("is-live");
      return;
    }
    this.loadNow(v);
    if (v.readyState >= 2 && !v.classList.contains("is-live")) v.classList.add("is-live");
    if (this.capture) {
      if (!this.clock.has(v)) this.clock.set(v, now - (v === this.heroVideo ? Number(v.dataset.handoff || 0) * 1000 : 0));
      if (v.readyState >= 1 && v.duration) {
        const t = ((now - this.clock.get(v)) / 1000) % v.duration;
        if (Math.abs(v.currentTime - t) > 0.03) v.currentTime = t;
      }
      return;
    }
    if (v.paused && !(v === this.heroVideo && this.userPaused) && !this.reduce) v.play().catch(() => {});
  }

  busy() {
    return this.videos.some((v) => v.getAttribute("src") && (v.seeking || (this.clock.has(v) && v.readyState < 2)));
  }

  // ---- writes -------------------------------------------------------------------------------------------------

  /** Write a style only when it changes. */
  set(el, prop, value) {
    let w = this.written.get(el);
    if (!w) {
      w = {};
      this.written.set(el, w);
    }
    if (w[prop] === value) return;
    w[prop] = value;
    if (prop === "transform") el.style.transform = value;
    else if (prop === "opacity") el.style.opacity = value;
    else if (prop === "visibility") el.style.visibility = value;
    else if (prop.startsWith("--")) el.style.setProperty(prop, value);
    else if (prop.startsWith(".")) el.classList.toggle(prop.slice(1), value === "1");
  }

  mask(el, inn, out) {
    const yv = ((1 - inn) * 108 - out * 108).toFixed(2);
    this.set(el, "transform", `translate3d(0, ${yv}%, 0)`);
    this.set(el.parentElement, ".is-on", inn > 0.001 && out < 0.999 ? "1" : "0");
  }

  /** A pinned box: it comes up out of the dark as it scrolls in and goes back into it as it scrolls away. */
  boxIn(box, s) {
    const k = smooth((s.a - 0.2) / 0.8) * (1 - smooth(s.d / 0.8));
    const key = k.toFixed(3);
    this.set(box, "opacity", key);
    this.set(box, "visibility", k > 0.001 ? "visible" : "hidden");
    return k;
  }

  // ---- the frame ----------------------------------------------------------------------------------------------

  update(y, now, dt) {
    this.y = y;
    this.pumpVideos(now);
    const story = this.story;
    const stage = this.stage;
    const p4 = this.pin(4);
    const s4 = p4 ? this.at(p4, y) : null;
    // strictly inside scene 4 (its start is where the film's last rest ends, and that rest still drifts)
    const reached4 = p4 ? y > p4.start + 2 : false;
    if (p4) this.set(p4.el, ".is-ahead", this.filmMode && !reached4 ? "1" : "0");
    const q4 = s4 ? s4.q : 0;

    // the film hands over to scene 4, and stays behind everything after it, dimmed but alive
    let dim = 1;
    if (story) {
      story.after = reached4 ? smooth(q4 / 0.06) : 0;
      story.holdEnd = reached4 && q4 < 0.3;
      story.tail = reached4 && p4 ? clamp((y - p4.start) / Math.max(1, this.max - p4.start), 0, 1) : 0;
      // behind the Short the decks stay readable (it came from one); behind the shelf, the price and the way in the
      // film is only a breathing dark, so nothing competes with the cards or the number
      const past = p4 ? clamp((y - p4.start) / (p4.end - p4.start) / 0.3, 0, 1) : 0;
      const p5 = this.pin(5);
      const later = p5 ? this.at(p5, y).a : 0;
      dim = 1 - 0.6 * smooth(past) - 0.16 * smooth(later);
    }
    this.dim = dim;
    if (this.credit && story) {
      const pr = clamp((y - story.top) / story.range, 0, 1);
      this.set(this.credit, ".is-on", this.filmMode && pr > 0.02 && !(reached4 && q4 > 0.03) ? "1" : "0");
    }

    // scene 4: the deck becomes the Short
    if (this.hero && this.heroRest) {
      const near = p4 ? y > p4.start - this.vh * 2.2 : false;
      if (near || !this.filmMode) this.load(this.heroVideo);
      let show = 1;
      if (this.filmMode) {
        // hidden until scene 4 begins; without a measured deck it simply fades in at rest
        show = reached4 ? smooth(q4 / 0.02) : 0;
        this.set(this.hero, "opacity", show.toFixed(3));
      }
      if (this.filmMode && stage && this.m && this.m.deck_faces) {
        const cam = stage.camName || "desk";
        const face = (this.m.deck_faces[cam] || [])[0];
        const h = ease(q4 / 0.3);
        if (face) {
          // the deck's face on screen (film.json measured it in Blender), in the hero's own coordinates; the Short
          // starts in perspective exactly there and flattens into its resting box as it grows
          const R = this.heroRest;
          const deck = corners(face.map(([u, v]) => stage.fromFrame(u, 1 - v)))
            .map(([x, yy]) => [x - R.pinLeft - R.x, yy - R.pinTop - R.y]);
          const rest = [[0, 0], [R.w, 0], [R.w, R.h], [0, R.h]];
          const q = deck.map((c, i) => [mix(c[0], rest[i][0], h), mix(c[1], rest[i][1], h)]);
          this.set(this.hero, "transform", h >= 0.999 ? "none" : quadMatrix(R.w, R.h, q));
          this.set(this.hero, ".is-handing", h < 0.999 ? "1" : "0");
        }
      }
      if (this.controls) {
        // the sound and the scrub belong to the Short: they arrive once it has landed
        const k = this.filmMode ? smooth((q4 - 0.28) / 0.1) : 1;
        this.set(this.controls, "opacity", k.toFixed(3));
        this.set(this.controls, "visibility", k > 0.001 ? "visible" : "hidden");
      }
      const onStage = this.filmMode ? reached4 && s4.d < 0.6 : this.visible(this.hero);
      this.run(this.heroVideo, onStage && show > 0.02, now);
      const v = this.heroVideo;
      if (this.scrubFill && v && v.duration && onStage) {
        const f = (v.currentTime / v.duration).toFixed(3);
        this.set(this.scrubFill, "transform", `scaleX(${f})`);
        const pct = String(Math.round(f * 100));
        if (this.scrubFill.parentElement.getAttribute("aria-valuenow") !== pct) {
          this.scrubFill.parentElement.setAttribute("aria-valuenow", pct);
        }
      }
    }

    // scene 5: the scroll steps the shelf card by card; a drag moves it too; it settles on a whole card
    if (this.track && this.cards.length) {
      const p5 = this.pin(5);
      const s5 = p5 ? this.at(p5, y) : { a: 1, q: 0, d: 0 };
      if (p5 && y > p5.start - this.vh * 1.6) this.cards.forEach((c) => this.load(c.querySelector("video")));
      const n = this.cards.length;
      const base = this.filmMode ? stairs(clamp((s5.q - 0.06) / 0.88, 0, 1), n) : 0;
      if (!this.drag.on) {
        const want = clamp(Math.round(base + this.drag.offset), 0, n - 1) - base;
        this.drag.offset += (want - this.drag.offset) * (1 - Math.exp(-dt * 9));
        if (Math.abs(want - this.drag.offset) < 0.0005) this.drag.offset = want;
      }
      let at = base + this.drag.offset;
      if (at < 0) at = -0.3 * Math.tanh(-at / 0.3);
      if (at > n - 1) at = n - 1 + 0.3 * Math.tanh((at - n + 1) / 0.3);
      const x = (this.shelfW || 0) / 2 - (this.cardW || 0) / 2 - at * (this.pitch || 0);
      this.set(this.track, "transform", `translate3d(${x.toFixed(1)}px, 0, 0)`);
      const shelfOn = this.filmMode ? s5.a > 0.4 && s5.d < 0.7 : this.visible(this.shelf);
      this.cards.forEach((c, i) => {
        const d = Math.min(1, Math.abs(i - at));
        this.set(c, "--d-near", (1 - d).toFixed(3));
        this.set(c, ".is-active", d < 0.5 ? "1" : "0");
        this.run(c.querySelector("video"), shelfOn && d < 0.5, now);
      });
    }

    // each pinned screen comes up out of the dark as it scrolls in and goes back into it as it scrolls away; its line
    // rises into its mask as it arrives (scene 4's once the Short has landed) and scrolls away with the page
    if (this.filmMode) {
      for (const p of this.pins) {
        const s = this.at(p, y);
        if (p.box) {
          if (p.n === 4) {
            const k = 1 - smooth(s.d / 0.8);
            this.set(p.box, "opacity", k.toFixed(3));
            this.set(p.box, "visibility", k > 0.001 ? "visible" : "hidden");
          } else {
            this.boxIn(p.box, s);
          }
        }
        if (!p.line) continue;
        const inn = p.n === 4 ? smooth((s.q - 0.16) / 0.16) : smooth((s.a - 0.45) / 0.55);
        this.mask(p.line, inn, 0);
      }
      if (this.joinLine && this.join) {
        const a = clamp((y - (this.joinTop - this.vh)) / this.vh, 0, 1);
        this.mask(this.joinLine, smooth((a - 0.15) / 0.4), 0);
      }
    }
    if (this.plus) this.plus.tick(now, y, dt);
  }

  /** Reduced motion switched on mid-film: the same scenes, calm (no film, no autoplay). */
  calm() {
    this.filmMode = false;
    this.reduce = true;
    this.story = null;
    this.stage = null;
    for (const [el, w] of this.written) {
      if ("transform" in w) el.style.transform = "";
      if ("opacity" in w) el.style.opacity = "";
      if ("visibility" in w) el.style.visibility = "";
      for (const k of Object.keys(w)) {
        if (k.startsWith("--")) el.style.removeProperty(k);
        if (k.startsWith(".")) el.classList.remove(k.slice(1));
      }
    }
    this.written.clear();
    this.pins.forEach((p) => p.el.classList.remove("is-ahead"));
    this.videos.forEach((v) => v.pause());
    if (this.plus) this.plus.calm();
  }
}
