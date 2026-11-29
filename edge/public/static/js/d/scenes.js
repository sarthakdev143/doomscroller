// Scenes 4-7, and the page's sense of rest.
//
//   4  "Every word, captioned."  The left deck the film ends on becomes the real Short: the video starts exactly over
//      the deck's face (film.json measured where it lands on screen) and grows to fill the stage while the film dims
//      behind it. Tap it to pause, drag the line under it to scrub, and the sound is one tap away.
//   5  "Ready to post."  The three Shorts on a shelf, each with its real AI title and a suggested time from the
//      product's own rules (saas/jobs/schedule.py), in the visitor's time zone. Scroll moves the shelf; so does a drag.
//   6  The price per minute.  One control: the length of a video. The price and the number of Shorts follow from the
//      catalog's numbers and billing's charge rule (the same rule as saas/web/redesign.py d_quote).
//   7  The way in.
//
// Rest: a scroll that stops between two beats glides onto the nearest one, gently and only after the hand has let
// go, so the page never stops on a half-finished move.
//
// The optional screens (the publish package and five questions, d.html's d_plus) live in plus.js, loaded only when
// they are on the page; this file calls it from measure, rests, tick and calm.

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

/** Scene 6's rule; saas/web/redesign.py d_quote computes the same from the same numbers. */
export function quote(minutes, p) {
  const n = p.multiplier;
  const per = p.short_seconds;
  let shorts = n <= 0 ? p.max_clips : Math.floor((minutes * 60) / (n * per));
  shorts = Math.max(1, Math.min(p.max_clips, shorts));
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

export class Scenes {
  constructor({ story = null, film = null, manifest = null, probe = {}, filmMode = false, capture = false, reduce }) {
    this.story = story;
    this.film = film;
    this.m = manifest;
    this.probe = probe;
    this.filmMode = filmMode;
    this.capture = capture;
    this.reduce = reduce;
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
    this.shelf = document.querySelector("[data-d-shelf]");
    this.track = document.querySelector("[data-d-track]");
    this.cards = [...document.querySelectorAll("[data-d-card]")];
    this.drag = { on: false, offset: 0, base: 0, x0: 0, vel: 0, lastX: 0, lastT: 0 };
    this.videos = [...document.querySelectorAll("[data-d-video]")];
    this.clock = new Map(); // capture mode: each video's own clock (start time on the page's clock)
    this.lastInput = 0;
    this.lastDir = 1;
    this.lastY = window.scrollY;
    this.glide = null;
    this.measure();
    this.bind();
    this.price();
    this.times();
    this.plus = null;
    if (document.querySelector("[data-d-plus]")) {
      import("./plus.js?v=a79e525240")
        .then(({ Plus }) => {
          this.plus = new Plus(this, { nextWindows });
        })
        .catch(() => {});
    }
  }

  measure() {
    this.vh = window.innerHeight;
    this.portrait = window.innerHeight > window.innerWidth * 1.05;
    for (const p of this.pins) {
      const r = p.el.getBoundingClientRect();
      p.top = r.top + window.scrollY;
      p.height = p.el.offsetHeight;
    }
    if (this.join) this.joinTop = this.join.getBoundingClientRect().top + window.scrollY;
    if (this.cards.length) {
      // offsets, not client rects: the cards are scaled by their nearness, and a rect would include that
      const a = this.cards[0];
      this.pitch = this.cards[1] ? this.cards[1].offsetLeft - a.offsetLeft : a.offsetWidth;
      this.cardW = a.offsetWidth;
    }
    this.layout = this.layoutKey();
    if (this.hero) {
      // the hero's resting place (its CSS box), measured without its transform
      const t = this.hero.style.transform;
      this.hero.style.transform = "none";
      const r = this.hero.querySelector(".d-hero__frame").getBoundingClientRect();
      const pin = this.pins.find((p) => p.n === 4).el.querySelector(".d-pin").getBoundingClientRect();
      this.heroRest = { x: r.left - pin.left, y: r.top - pin.top, w: r.width, h: r.height };
      this.hero.style.transform = t;
    }
    if (this.plus) this.plus.measure();
  }

  layoutKey() {
    return `${window.innerWidth}x${window.innerHeight}:${document.documentElement.scrollHeight}`;
  }

  pin(n) {
    return this.pins.find((p) => p.n === n);
  }

  q(n) {
    const p = this.pin(n);
    if (!p) return 0;
    return clamp((window.scrollY - p.top) / Math.max(1, p.height - this.vh), 0, 1);
  }

  bind() {
    const input = () => {
      this.lastInput = performance.now();
      this.glide = null;
    };
    for (const ev of ["wheel", "touchstart", "keydown", "pointerdown"]) {
      window.addEventListener(ev, input, { passive: true });
    }
    window.addEventListener(
      "scroll",
      () => {
        const y = window.scrollY;
        if (Math.abs(y - this.lastY) > 0.5) this.lastDir = y > this.lastY ? 1 : -1;
        this.lastY = y;
        if (!this.glide) this.lastInput = performance.now(); // a scrollbar drag is input too
      },
      { passive: true },
    );
    window.addEventListener("resize", () => this.measure());

    // scene 4: the sound, a tap to pause, a line to scrub
    const sound = document.querySelector("[data-d-sound]");
    if (sound && this.heroVideo) {
      sound.addEventListener("click", () => {
        const v = this.heroVideo;
        this.load(v);
        v.muted = !v.muted;
        sound.setAttribute("aria-pressed", String(!v.muted));
        sound.querySelector("[data-d-sound-label]").textContent = v.muted ? "Sound off" : "Sound on";
        if (!v.muted && v.paused && !this.capture) v.play().catch(() => {});
      });
      this.hero.addEventListener("click", () => {
        const v = this.heroVideo;
        this.load(v);
        this.userPaused = !v.paused;
        if (v.paused) {
          this.userPaused = false;
          if (!this.capture) v.play().catch(() => {});
        } else {
          v.pause();
        }
      });
    }
    const scrub = document.querySelector("[data-d-scrub]");
    if (scrub && this.heroVideo) {
      const seek = (e) => {
        const r = scrub.getBoundingClientRect();
        const v = this.heroVideo;
        if (!v.duration) return;
        v.currentTime = clamp((e.clientX - r.left) / r.width, 0, 0.999) * v.duration;
        // under capture the video follows the page's clock: move the clock with it, or the next tick undoes the seek
        if (this.clock.has(v)) this.clock.set(v, performance.now() - v.currentTime * 1000);
      };
      scrub.addEventListener("pointerdown", (e) => {
        this.load(this.heroVideo);
        scrub.setPointerCapture(e.pointerId);
        this.scrubbing = true;
        seek(e);
      });
      scrub.addEventListener("pointermove", (e) => this.scrubbing && seek(e));
      scrub.addEventListener("pointerup", () => (this.scrubbing = false));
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
        this.drag.on = true;
        this.drag.x0 = e.clientX;
        this.drag.y0 = e.clientY;
        this.drag.base = this.drag.offset;
        this.drag.axis = e.pointerType === "mouse" ? "x" : null;
        this.drag.lastX = e.clientX;
        this.drag.lastT = performance.now();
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

  price() {
    const box = document.querySelector("[data-d-price]");
    const range = document.querySelector("#d-minutes");
    if (!box || !range) return;
    const p = JSON.parse(box.dataset.price);
    const q = quote(Number(range.value), p);
    const fmt = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    box.querySelector("[data-d-amount]").textContent = `${p.symbol}${fmt.format(q.amount)}`;
    box.querySelector("[data-d-shorts]").textContent = String(q.shorts);
    box.querySelector("[data-d-minutes]").textContent = String(q.minutes);
    const unit = box.querySelector("[data-d-unit]");
    if (unit) unit.textContent = q.minutes === 1 ? "minute" : "minutes";
    range.style.setProperty("--d-fill", `${((q.minutes - 1) / (p.max_minutes - 1)) * 100}%`);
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

  load(v) {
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
    this.load(v);
    v.classList.toggle("is-live", v.readyState >= 2);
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

  rests() {
    const out = this.story ? this.story.restWindows() : [];
    const span = (p, a, b) => [p.top + a * (p.height - this.vh), p.top + b * (p.height - this.vh)];
    const p4 = this.pin(4);
    const p5 = this.pin(5);
    const p6 = this.pin(6);
    if (p4) out.push(span(p4, 0.42, 0.9));
    if (p5) out.push(span(p5, 0.12, 0.88));
    if (p6) out.push(span(p6, 0.15, 0.85));
    if (this.plus) out.push(...this.plus.rests());
    if (this.join) out.push([this.joinTop - this.vh * 0.05, document.documentElement.scrollHeight]);
    return out;
  }

  settle(now) {
    if (this.glide) {
      const g = this.glide;
      const t = clamp((now - g.t0) / g.dur, 0, 1);
      window.scrollTo(0, mix(g.from, g.to, ease(t)));
      if (t >= 1) this.glide = null;
      return;
    }
    const idle = now - this.lastInput;
    const typing = document.activeElement?.matches?.("input:not([type=range]), select, textarea");
    if (idle < 520 || this.drag.on || typing || (this.plus && this.plus.holding())) return;
    const y = window.scrollY;
    const rests = this.rests();
    if (!rests.length || rests.some(([a, b]) => y >= a - 2 && y <= b + 2)) return;
    let best = null;
    for (const [a, b] of rests) {
      for (const edge of [a, b]) {
        const d = edge - y;
        const ahead = Math.sign(d) === this.lastDir;
        const score = Math.abs(d) * (ahead ? 1 : 2.2);
        if (!best || score < best.score) best = { to: edge + Math.sign(d) * 4, score };
      }
    }
    if (!best || Math.abs(best.to - y) > this.vh * 1.6) return;
    this.glide = { from: y, to: best.to, t0: now, dur: clamp((Math.abs(best.to - y) / this.vh) * 900, 420, 1100) };
  }

  tick(now) {
    if (this.layoutKey() !== this.layout) this.measure();
    const dt = this.lastT ? clamp((now - this.lastT) / 1000, 0, 0.1) : 1 / 60;
    this.lastT = now;
    const y = window.scrollY;
    const story = this.story;
    const film = this.film;
    const q4 = this.q(4);
    const p4 = this.pin(4);
    // strictly inside scene 4 (its top is where the film's last rest ends, and that rest still breathes)
    const reached4 = p4 ? y > p4.top + 2 : false;
    if (p4) p4.el.classList.toggle("is-ahead", this.filmMode && !reached4);

    // the film hands over to scene 4, and stays behind everything after it, dimmed but alive
    if (story && film) {
      const take = reached4 ? smooth(q4 / 0.08) : 0;
      story.after = take;
      story.holdEnd = reached4 && q4 < 0.42;
      const end = document.documentElement.scrollHeight - this.vh;
      story.tail = reached4 && p4 ? clamp((y - p4.top) / Math.max(1, end - p4.top), 0, 1) : 0;
      // behind the Short the decks stay readable (it came from one); behind the shelf, the price and the way in the
      // film is only a breathing dark, so nothing competes with the cards or the number
      const past = p4 ? clamp((y - p4.top) / (this.vh * 0.5), 0, 1) : 0;
      const p5 = this.pin(5);
      const later = p5 ? clamp((y - p5.top + this.vh) / this.vh, 0, 1) : 0;
      film.dim(1 - 0.6 * smooth(past) - 0.16 * smooth(later));
    }
    if (this.credit && story) {
      const pr = story.progress();
      this.credit.classList.toggle("is-on", this.filmMode && pr > 0.02 && !(reached4 && q4 > 0.03));
    }

    // scene 4: the deck becomes the Short
    if (this.hero && this.heroRest) {
      const near = p4 ? y > p4.top - this.vh * 2.2 : false;
      if (near) this.load(this.heroVideo);
      let show = 1;
      if (this.filmMode) {
        // hidden until scene 4 begins, whatever the film knows; without a measured deck it simply fades in at rest
        show = reached4 ? smooth(q4 / 0.025) : 0;
        this.hero.style.opacity = show.toFixed(3);
      }
      if (this.filmMode && film && this.m && this.m.deck_faces) {
        const cam = this.probe.cam || "desk";
        const face = (this.m.deck_faces[cam] || [])[0];
        const h = ease(q4 / 0.34);
        if (face) {
          // the deck's face on screen (film.json measured it in Blender), in the hero's own coordinates; the Short
          // starts in perspective exactly there and flattens into its resting box as it grows
          const R = this.heroRest;
          const deck = corners(face.map(([u, v]) => film.fromFrame(u, 1 - v))).map(([x, yy]) => [x - R.x, yy - R.y]);
          const rest = [[0, 0], [R.w, 0], [R.w, R.h], [0, R.h]];
          const q = deck.map((c, i) => [mix(c[0], rest[i][0], h), mix(c[1], rest[i][1], h)]);
          this.hero.style.transform = h >= 0.999 ? "none" : quadMatrix(R.w, R.h, q);
          this.hero.classList.toggle("is-handing", h < 0.999);
        }
      }
      if (this.controls) {
        // the sound and the scrub belong to the Short: they arrive once it has landed
        const k = this.filmMode ? smooth((q4 - 0.3) / 0.12) : 1;
        this.controls.style.opacity = k.toFixed(3);
        this.controls.style.visibility = k > 0.001 ? "visible" : "hidden";
      }
      const onStage = reached4 ? q4 < 1 || y < p4.top + p4.height - this.vh * 0.2 : false;
      this.run(this.heroVideo, (onStage && show > 0.02) || (!this.filmMode && this.visible(this.hero)), now);
      const v = this.heroVideo;
      const fill = document.querySelector("[data-d-scrub-fill]");
      if (fill && v && v.duration) {
        fill.style.transform = `scaleX(${(v.currentTime / v.duration).toFixed(4)})`;
        fill.parentElement.setAttribute("aria-valuenow", String(Math.round((100 * v.currentTime) / v.duration)));
      }
    }

    // scene 5: the shelf moves with the scroll and with a drag, and settles on a whole card
    if (this.track && this.cards.length) {
      const q5 = this.q(5);
      const p5 = this.pin(5);
      if (p5 && y > p5.top - this.vh * 1.6) this.cards.forEach((c) => this.load(c.querySelector("video")));
      const n = this.cards.length;
      const base = this.filmMode ? smooth(clamp((q5 - 0.14) / 0.72, 0, 1)) * (n - 1) : 0;
      if (!this.drag.on) {
        const want = clamp(Math.round(base + this.drag.offset), 0, n - 1) - base;
        this.drag.offset += (want - this.drag.offset) * (1 - Math.exp(-dt * 9));
      }
      let at = base + this.drag.offset;
      if (at < 0) at = -0.3 * Math.tanh(-at / 0.3);
      if (at > n - 1) at = n - 1 + 0.3 * Math.tanh((at - n + 1) / 0.3);
      const shelfW = this.shelf.clientWidth;
      const x = shelfW / 2 - this.cardW / 2 - at * this.pitch;
      this.track.style.transform = `translate3d(${x.toFixed(2)}px, 0, 0)`;
      const shelfOn = p5 ? y > p5.top - this.vh * 0.6 && y < p5.top + p5.height - this.vh * 0.3 : this.visible(this.shelf);
      this.cards.forEach((c, i) => {
        const d = Math.min(1, Math.abs(i - at));
        c.style.setProperty("--d-near", (1 - d).toFixed(3));
        c.classList.toggle("is-active", d < 0.5);
        this.run(c.querySelector("video"), shelfOn && d < 0.5, now);
      });
    }

    // the scenes' lines rise into their masks and leave upward, keyed to each scene's own progress; each scene comes up
    // out of the dark as it arrives and goes back into it before the next, so two scenes never share the screen
    for (const p of this.pins) {
      if (!this.filmMode) continue;
      const q = this.q(p.n);
      if (p.box) {
        const arrive = p.n === 4 ? 1 : smooth((y - (p.top - this.vh * 0.9)) / (this.vh * 0.8));
        const k = arrive * (1 - smooth((q - 0.92) / 0.08));
        const key = k.toFixed(3);
        if (p.box.dataset.k !== key) {
          p.box.dataset.k = key;
          p.box.style.opacity = key;
          p.box.style.visibility = k > 0.001 ? "visible" : "hidden";
        }
      }
      if (!p.line) continue;
      const enter = clamp((y - (p.top - this.vh * 0.35)) / (this.vh * 0.35), 0, 1);
      const inn = p.n === 4 ? smooth((q - 0.14) / 0.2) : smooth(enter);
      const out = smooth((q - 0.9) / 0.1);
      this.mask(p.line, inn, out);
    }
    if (this.joinLine && this.filmMode) {
      const r = this.join.getBoundingClientRect();
      this.mask(this.joinLine, smooth((this.vh * 0.85 - r.top) / (this.vh * 0.3)), 0);
    }
    if (this.plus) this.plus.tick(now, y, dt);

    if (this.filmMode && !this.reduce) this.settle(now);
  }

  /** Reduced motion switched on mid-film: the same scenes, calm (no film, no glides, no autoplay). */
  calm() {
    this.filmMode = false;
    this.reduce = true;
    this.story = null;
    this.film = null;
    this.glide = null;
    if (this.hero) {
      this.hero.style.transform = "";
      this.hero.style.opacity = "";
      this.hero.classList.remove("is-handing");
    }
    if (this.controls) {
      this.controls.style.opacity = "";
      this.controls.style.visibility = "";
    }
    for (const el of [...this.pins.map((p) => p.line), this.joinLine]) {
      if (!el) continue;
      el.style.transform = "";
      delete el.dataset.y;
      el.parentElement.classList.remove("is-on");
    }
    this.pins.forEach((p) => {
      p.el.classList.remove("is-ahead");
      if (p.box) {
        p.box.style.opacity = "";
        p.box.style.visibility = "";
        delete p.box.dataset.k;
      }
    });
    this.videos.forEach((v) => v.pause());
    if (this.plus) this.plus.calm();
    this.measure();
  }

  mask(el, inn, out) {
    const yv = (1 - inn) * 108 - out * 108;
    const key = yv.toFixed(2);
    if (el.dataset.y === key) return;
    el.dataset.y = key;
    el.style.transform = `translate3d(0, ${key}%, 0)`;
    el.parentElement.classList.toggle("is-on", inn > 0.001 && out < 0.999);
  }

  visible(el) {
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.top < this.vh;
  }
}
