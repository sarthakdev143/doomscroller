// Direction D's two optional screens (templates/redesign/d.html with d_plus on). scenes.js loads this module only when
// they are on the page, so the approved page never fetches it.
//
//   pack  "Everything you need to post."  One Short's publish package, as saas/jobs/package.py hands it over: the MP4,
//         its thumbnail, the AI title (one tap copies it), the description, the hashtags and suggested times from
//         the product's own rules, in the visitor's time zone. Scrolling unpacks the pieces from behind the Short; a
//         sideways drag pulls them apart, and far enough (or a tap on the Short, or Next) turns to the next Short.
//   faq   "Before you ask."  Five questions that open on a tap, one at a time.
//
// Every movement is written here on the page's tick, never left to a CSS transition: the review recordings step a
// fake clock, and a transition would run on the real one.

const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
const smooth = (t) => {
  const x = clamp(t, 0, 1);
  return x * x * (3 - 2 * x);
};
const out3 = (t) => 1 - (1 - clamp(t, 0, 1)) ** 3;
const mix = (a, b, t) => a + (b - a) * t;
const px = (v) => v.toFixed(1);

const FLIP_MS = 1150; // one turn to the next Short: the pieces go in, the Short turns, the next comes out
const STAGGER = 0.12; // each piece leaves a little after the one before
const LENS = 1400; // perspective, px

export class Plus {
  constructor(scenes, { nextWindows }) {
    this.s = scenes;
    this.nextWindows = nextWindows;
    this.screens = [...document.querySelectorAll("[data-d-plus]")].map((el) => ({
      id: el.dataset.dPlus,
      el,
      box: el.querySelector(".d-pin"),
      line: el.querySelector("[data-d-pline] .d-line__in"),
      top: 0,
      height: 0,
    }));
    this.pack = this.initPack(document.querySelector("[data-d-pack]"));
    this.faq = this.initFaq(document.querySelector("[data-d-faq]"));
    this.measure();
    document.fonts?.ready?.then(() => this.measure()).catch(() => {});
  }

  screen(id) {
    return this.screens.find((sc) => sc.id === id) || null;
  }

  q(sc) {
    return clamp((window.scrollY - sc.top) / Math.max(1, sc.height - this.s.vh), 0, 1);
  }

  // ---- the package -------------------------------------------------------------------------------------------

  initPack(el) {
    if (!el) return null;
    const sets = [...el.querySelectorAll("[data-d-set]")].map((set) => ({
      el: set,
      card: Number(set.dataset.card), // its place on the shelf (scene 5)
      idx: Number(set.dataset.idx || 0), // its index in its own job: the times start that many windows later
      pieces: [...set.querySelectorAll("[data-d-piece]")].map((p) => ({
        el: p,
        rest: null,
        key: "",
        btn: p.querySelector("button"),
        focusable: true,
      })),
      copy: set.querySelector("[data-d-copy]"),
    }));
    if (!sets.length) return null;
    // all three lay out in the same cells (so each can be measured); only the shown one is visible
    sets.forEach((st, i) => {
      st.el.hidden = false;
      st.el.classList.toggle("is-off", i !== 0);
    });
    const pk = {
      el,
      sets,
      at: 0,
      mp4: el.querySelector("[data-d-mp4]"),
      frame: el.querySelector(".d-pack__frame"),
      video: el.querySelector("[data-d-pack-video]"),
      poster: el.querySelector("[data-d-pack-poster]"),
      dur: el.querySelector("[data-d-pack-dur]"),
      status: el.querySelector("[data-d-status]"),
      rules: JSON.parse(el.dataset.schedule || "null"),
      drag: { on: false, axis: null, x0: 0, y0: 0, dx: 0, vel: 0, lastX: 0, lastT: 0, moved: false, onShort: false },
      pull: 0,
      flip: null,
      frameBox: null,
      width: 0,
      mp4Key: "",
      copied: null,
    };
    this.times(pk);
    el.querySelector("[data-d-next]")?.addEventListener("click", () => this.next(1));
    for (const st of sets) {
      st.copy?.addEventListener("click", () => {
        this.copy(st).catch(() => {});
      });
    }
    // the calm page has no drag: a click on the Short is "next"
    pk.mp4?.addEventListener("click", () => {
      if (!this.s.filmMode) this.next(1);
    });
    el.addEventListener("pointerdown", (e) => this.down(e));
    el.addEventListener("pointermove", (e) => this.move(e));
    el.addEventListener("pointerup", () => this.up(false));
    el.addEventListener("pointercancel", () => this.up(true));
    return pk;
  }

  /** Suggested times as saas/jobs/package.py gives them (rules-v1): three per clip, and clip idx of a job starts idx
   *  windows later. idx is the clip's place in its own job, not on the shelf. */
  times(pk) {
    if (!pk.rules) return;
    const slots = this.nextWindows(pk.rules, new Date(), Math.max(...pk.sets.map((st) => st.idx)) + 3);
    const fmt = new Intl.DateTimeFormat(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" });
    for (const st of pk.sets) {
      const el = st.el.querySelector("[data-d-pack-when]");
      const mine = slots.slice(st.idx, st.idx + 3);
      if (el && mine.length) el.textContent = mine.map((d) => fmt.format(d)).join("  ·  ");
    }
  }

  async copy(st) {
    const pk = this.pack;
    const text = st.el.dataset.title || "";
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (_) {
      ok = false;
    }
    if (!ok) {
      // no clipboard here (or no permission): select the title, so the visitor's own copy takes it
      const span = st.el.querySelector("[data-d-title]");
      const sel = window.getSelection();
      if (span && sel) {
        const range = document.createRange();
        range.selectNodeContents(span);
        sel.removeAllRanges();
        sel.addRange(range);
      }
      try {
        ok = document.execCommand("copy");
      } catch (_) {
        ok = false;
      }
    }
    if (pk.copied && pk.copied.st !== st) this.uncopy();
    pk.copied = { st, until: performance.now() + 1800 };
    st.copy.classList.toggle("is-done", ok);
    // the button keeps its name (aria-label); what happened is said once, by the status line
    st.copy.querySelector("[data-d-copy-label]").textContent = ok ? "Copied" : "Selected";
    this.say(ok ? `Title copied: ${text}` : `Title selected: ${text}`);
  }

  say(text) {
    const pk = this.pack;
    if (pk && pk.status) pk.status.textContent = text;
  }

  uncopy() {
    const pk = this.pack;
    if (!pk || !pk.copied) return;
    const btn = pk.copied.st.copy;
    btn.classList.remove("is-done");
    btn.querySelector("[data-d-copy-label]").textContent = "Copy title";
    pk.copied = null;
  }

  down(e) {
    const pk = this.pack;
    if (!this.s.filmMode || e.button !== 0 || e.target.closest("button, a")) return;
    Object.assign(pk.drag, {
      on: true,
      axis: e.pointerType === "mouse" ? "x" : null,
      x0: e.clientX,
      y0: e.clientY,
      dx: 0,
      vel: 0,
      lastX: e.clientX,
      lastT: performance.now(),
      moved: false,
      onShort: !!e.target.closest("[data-d-mp4]"),
    });
    try {
      pk.el.setPointerCapture(e.pointerId);
    } catch (_) {
      /* a pointer that is already gone */
    }
  }

  move(e) {
    const d = this.pack.drag;
    if (!d.on) return;
    const dx = e.clientX - d.x0;
    const dy = e.clientY - d.y0;
    if (!d.axis && Math.hypot(dx, dy) > 8) d.axis = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
    if (d.axis !== "x") return;
    if (Math.abs(dx) > 4) d.moved = true;
    document.documentElement.classList.add("d-dragging");
    const now = performance.now();
    d.vel = (e.clientX - d.lastX) / Math.max(1, now - d.lastT);
    d.lastX = e.clientX;
    d.lastT = now;
    d.dx = dx;
    this.s.lastInput = now;
  }

  up(cancel) {
    const pk = this.pack;
    const d = pk.drag;
    if (!d.on) return;
    d.on = false;
    document.documentElement.classList.remove("d-dragging");
    const W = pk.width || window.innerWidth;
    if (!cancel && d.axis === "x" && (Math.abs(d.dx) > W * 0.14 || Math.abs(d.vel) > 0.7)) this.next(d.dx < 0 ? 1 : -1);
    else if (!cancel && !d.moved && d.onShort) this.next(1); // a tap on the Short
    d.dx = 0;
  }

  next(dir) {
    const pk = this.pack;
    const n = pk.sets.length;
    if (n < 2) return;
    this.s.lastInput = performance.now();
    const to = (pk.at + dir + n) % n;
    if (!this.s.filmMode || this.s.reduce) {
      this.show(to, true);
      return;
    }
    if (pk.flip) return; // one turn at a time
    pk.flip = { t0: null, dir, to, a0: this.angle(), s0: pk.pull * 0.16, swapped: false };
  }

  angle() {
    const pk = this.pack;
    return clamp((pk.pull / (pk.width || window.innerWidth)) * 46, -36, 36);
  }

  /** Show Short i's package at once: its words and thumbnail, and the one video element switched to its file.
   *  announce: a visitor asked for it (Next, a tap, a drag), so the status line says which Short is showing. */
  show(i, announce = false) {
    const pk = this.pack;
    if (i === pk.at) return;
    this.uncopy();
    pk.sets[pk.at].el.classList.add("is-off");
    pk.at = i;
    const st = pk.sets[i];
    st.el.classList.remove("is-off");
    for (const p of st.pieces) p.key = "";
    const v = pk.video;
    if (v) {
      const loaded = !!v.getAttribute("src");
      v.pause();
      this.s.clock.delete(v);
      v.classList.remove("is-live");
      v.removeAttribute("src");
      v.dataset.src = st.el.dataset.src;
      v.setAttribute("aria-label", `${st.el.dataset.title}: the MP4 in its package`);
      if (loaded) this.s.load(v);
    }
    if (pk.poster) pk.poster.src = st.el.dataset.poster;
    if (pk.dur) pk.dur.textContent = st.el.dataset.dur;
    if (announce) this.say(`Showing: ${st.el.dataset.title}`);
  }

  tickPack(now, y, dt) {
    const s = this.s;
    const pk = this.pack;
    const sc = this.screen("pack");
    const vh = s.vh;
    // until the package is on screen, it is the Short the shelf settled on
    if (sc && y < sc.top - vh * 0.6 && !pk.flip && s.cards.length) {
      const card = s.cards.findIndex((c) => c.classList.contains("is-active"));
      const i = pk.sets.findIndex((st) => st.card === card);
      if (i >= 0) this.show(i);
    }
    if (pk.copied && now > pk.copied.until) this.uncopy();
    if (pk.video && (!sc || y > sc.top - vh * 1.6)) s.load(pk.video);
    const onStage = sc && s.filmMode ? y > sc.top - vh * 0.6 && y < sc.top + sc.height - vh * 0.3 : s.visible(pk.el);
    if (!s.filmMode || !pk.frameBox) {
      s.run(pk.video, onStage, now);
      return;
    }

    // scrolling in unpacks; a drag pulls the pieces apart and springs back when let go
    const W = pk.width || window.innerWidth;
    const uScroll = smooth(((sc ? this.q(sc) : 1) - 0.04) / 0.34);
    const want = pk.drag.on && pk.drag.axis === "x" ? pk.drag.dx : 0;
    pk.pull += (want - pk.pull) * (1 - Math.exp(-dt * (pk.drag.on ? 18 : 8)));
    if (!pk.drag.on && Math.abs(pk.pull) < 0.05) pk.pull = 0;
    let angle = this.angle();
    let shift = pk.pull * 0.16;
    let uFlip = 1;
    const f = pk.flip;
    if (f) {
      // the pieces go back into the Short, it turns away edge-on, the next Short turns in, its pieces come out
      if (f.t0 === null) f.t0 = now;
      const t = (now - f.t0) / FLIP_MS;
      const turnOut = 0.32;
      const turnIn = 0.62;
      if (t < turnOut) {
        uFlip = 1 - smooth(t / 0.22);
        const k = (t / turnOut) ** 2;
        angle = mix(f.a0, -90 * f.dir, k);
        shift = mix(f.s0, 0, k);
      } else {
        if (!f.swapped) {
          f.swapped = true;
          this.show(f.to, true);
        }
        uFlip = smooth((t - 0.55) / 0.45);
        angle = mix(90 * f.dir, 0, out3((t - turnOut) / (turnIn - turnOut)));
        shift = 0;
      }
      if (t >= 1) {
        pk.flip = null;
        uFlip = 1;
        angle = 0;
      }
    }
    s.run(pk.video, onStage && Math.abs(angle) < 84, now);

    const mp4Key = `${angle.toFixed(2)}:${shift.toFixed(1)}`;
    if (mp4Key !== pk.mp4Key) {
      pk.mp4Key = mp4Key;
      pk.mp4.style.transform =
        Math.abs(angle) < 0.01 && Math.abs(shift) < 0.05
          ? "none"
          : `perspective(${LENS}px) translate3d(${px(shift)}px, 0, 0) rotateY(${angle.toFixed(2)}deg)`;
    }

    const U = Math.min(uScroll, uFlip);
    const st = pk.sets[pk.at];
    const F = pk.frameBox;
    const fcx = F.x + F.w / 2;
    const fcy = F.y + F.h / 2;
    const spread = clamp(Math.abs(pk.pull) / W, 0, 0.5);
    const n = st.pieces.length;
    st.pieces.forEach((p, i) => {
      const R = p.rest;
      if (!R) return;
      const ui = out3(U * (1 + STAGGER * (n - 1)) - STAGGER * i);
      const rcx = R.x + R.w / 2;
      const rcy = R.y + R.h / 2;
      // packed: a deck of sheets behind the Short, each edge showing above and right of the one before
      const pcx = fcx + (i + 1) * 9;
      const pcy = fcy - (i + 1) * 7;
      const s0 = Math.min(1, (F.w * 0.94) / R.w, (F.h * 0.94) / R.h);
      // pulled apart: each piece moves away from the Short along the line between them, turned towards it
      let vx = rcx - fcx;
      let vy = rcy - fcy;
      const len = Math.hypot(vx, vy) || 1;
      vx /= len;
      vy /= len;
      const reach = spread * W * 0.3 * (0.7 + (0.3 * i) / Math.max(1, n - 1));
      const tx = (pcx - rcx) * (1 - ui) + vx * reach * ui;
      const ty = (pcy - rcy) * (1 - ui) + vy * reach * ui;
      const side = Math.sign(vx) || 1;
      const ry = side * (22 * (1 - ui) + 30 * spread * ui);
      const scale = mix(s0, 1, ui) * (1 - 0.08 * spread);
      // the sheet: there while it travels; packed it is out of sight, so no edge shows beside a turning Short
      const k = clamp(Math.max((1 - ui) * smooth(ui / 0.12), spread * 2.6), 0, 1);
      const t = smooth((ui - 0.3) / 0.5); // the words: only once it is out
      const rest = ui >= 0.999 && spread < 0.0005;
      const key = rest ? "rest" : `${px(tx)}:${px(ty)}:${ry.toFixed(1)}:${scale.toFixed(3)}:${k.toFixed(2)}:${t.toFixed(2)}`;
      if (p.key === key) return;
      p.key = key;
      p.el.style.transform = rest
        ? "none"
        : `perspective(${LENS}px) translate3d(${px(tx)}px, ${px(ty)}px, 0) rotateY(${ry.toFixed(1)}deg) scale(${scale.toFixed(3)})`;
      p.el.style.setProperty("--k", rest ? "0" : k.toFixed(2));
      p.el.style.setProperty("--t", rest ? "1" : t.toFixed(2));
      p.el.style.pointerEvents = ui > 0.95 ? "" : "none";
      // a folded piece is unseen, so its button is out of the tab order until it is out
      const focusable = ui > 0.95;
      if (p.btn && focusable !== p.focusable) {
        p.focusable = focusable;
        if (focusable) p.btn.removeAttribute("tabindex");
        else p.btn.tabIndex = -1;
      }
    });
  }

  // ---- five questions -------------------------------------------------------------------------------------------

  initFaq(el) {
    if (!el) return null;
    const items = [...el.querySelectorAll("[data-d-q]")].map((d) => ({
      el: d,
      sum: d.querySelector("summary"),
      a: d.querySelector("[data-d-a]"),
      inner: d.querySelector(".d-faq__in"),
      h: d.open ? 1 : 0,
      want: d.open,
      key: "",
      riseKey: "",
    }));
    for (const it of items) {
      // one open at a time is kept here rather than by the browser, so a closing answer can fold away
      it.el.removeAttribute("name");
      it.sum.addEventListener("click", (e) => {
        e.preventDefault();
        this.toggle(it);
      });
      // opened or closed by the browser itself (find in page opens the answer holding a match): follow it, at once
      it.el.addEventListener("toggle", () => {
        if (it.el.open && !it.want) {
          for (const o of items) o.want = o === it;
          it.h = 1;
          it.key = "";
        } else if (!it.el.open && it.want) {
          it.want = false;
          it.h = 0;
          it.key = "";
        }
      });
    }
    return { el, items };
  }

  toggle(it) {
    const open = !it.want;
    for (const o of this.faq.items) o.want = o === it ? open : false;
    if (open && !it.el.open) {
      it.a.style.height = "0px";
      it.el.open = true;
    }
    this.s.lastInput = performance.now();
  }

  tickFaq(now, y, dt) {
    const s = this.s;
    const sc = this.screen("faq");
    const instant = !s.filmMode || s.reduce;
    // the questions rise into place as the screen arrives, one after another
    const enter = sc && s.filmMode ? clamp((y - (sc.top - s.vh * 0.55)) / (s.vh * 0.55), 0, 1) : 1;
    this.faq.items.forEach((it, i) => {
      const e = smooth(enter * 1.5 - i * 0.1);
      const riseKey = e.toFixed(3);
      if (riseKey !== it.riseKey) {
        it.riseKey = riseKey;
        it.el.style.transform = e >= 1 ? "" : `translate3d(0, ${px((1 - e) * 28)}px, 0)`;
        it.el.style.opacity = e >= 1 ? "" : e.toFixed(3);
      }
      const target = it.want ? 1 : 0;
      it.h = instant ? target : it.h + (target - it.h) * (1 - Math.exp(-dt * 9));
      if (Math.abs(it.h - target) < 0.004) it.h = target;
      if (!it.want && it.h === 0 && it.el.open) it.el.open = false;
      it.el.classList.toggle("is-open", it.want);
      const key = it.h.toFixed(3);
      if (key === it.key) return;
      it.key = key;
      if (it.h >= 1 || !it.el.open) {
        it.a.style.height = "";
        it.inner.style.transform = "";
        it.inner.style.opacity = "";
        return;
      }
      it.a.style.height = `${px(it.h * it.inner.offsetHeight)}px`;
      it.inner.style.transform = `translate3d(0, ${px((1 - it.h) * 36)}%, 0)`;
      it.inner.style.opacity = it.h.toFixed(3);
    });
  }

  // ---- shared with scenes.js -------------------------------------------------------------------------------------

  measure() {
    for (const sc of this.screens) {
      const r = sc.el.getBoundingClientRect();
      sc.top = r.top + window.scrollY;
      sc.height = sc.el.offsetHeight;
    }
    const pk = this.pack;
    if (!pk || !pk.frame) return;
    // each piece's resting box, untransformed, in the package's own coordinates
    const els = [pk.mp4, ...pk.sets.flatMap((st) => st.pieces.map((p) => p.el))];
    const saved = els.map((el) => el.style.transform);
    els.forEach((el) => (el.style.transform = "none"));
    const base = pk.el.getBoundingClientRect();
    const rel = (el) => {
      const r = el.getBoundingClientRect();
      return { x: r.left - base.left, y: r.top - base.top, w: r.width, h: r.height };
    };
    pk.frameBox = rel(pk.frame);
    pk.width = base.width;
    for (const st of pk.sets) {
      for (const p of st.pieces) {
        p.rest = rel(p.el);
        p.key = "";
      }
    }
    els.forEach((el, i) => (el.style.transform = saved[i]));
    pk.mp4Key = "";
  }

  /** Where a stop may rest: the package unpacked, and the questions. */
  rests() {
    const vh = this.s.vh;
    const span = (sc, a, b) => [sc.top + a * (sc.height - vh), sc.top + b * (sc.height - vh)];
    const out = [];
    const pack = this.screen("pack");
    const faq = this.screen("faq");
    if (pack) out.push(span(pack, 0.42, 0.88));
    if (faq) out.push(span(faq, 0.08, 0.9));
    return out;
  }

  /** A hand is on the package, or it is turning: the page must not glide away under it. */
  holding() {
    return !!(this.pack && (this.pack.drag.on || this.pack.flip));
  }

  tick(now, y, dt) {
    const s = this.s;
    const vh = s.vh;
    if (s.filmMode) {
      // each screen comes up out of the dark and goes back into it before the next, as scenes 4-7 do
      for (const sc of this.screens) {
        const q = this.q(sc);
        if (sc.box) {
          const arrive = smooth((y - (sc.top - vh * 0.9)) / (vh * 0.8));
          const k = arrive * (1 - smooth((q - 0.92) / 0.08));
          const key = k.toFixed(3);
          if (sc.box.dataset.k !== key) {
            sc.box.dataset.k = key;
            sc.box.style.opacity = key;
            sc.box.style.visibility = k > 0.001 ? "visible" : "hidden";
          }
        }
        if (sc.line) {
          const enter = clamp((y - (sc.top - vh * 0.35)) / (vh * 0.35), 0, 1);
          s.mask(sc.line, smooth(enter), smooth((q - 0.9) / 0.1));
        }
      }
    }
    if (this.pack) this.tickPack(now, y, dt);
    if (this.faq) this.tickFaq(now, y, dt);
  }

  /** Reduced motion switched on mid-film: the same screens, calm. */
  calm() {
    const pk = this.pack;
    document.documentElement.classList.remove("d-dragging");
    if (pk) {
      pk.flip = null;
      pk.pull = 0;
      pk.drag.on = false;
      pk.mp4.style.transform = "";
      pk.mp4Key = "";
      for (const st of pk.sets) {
        for (const p of st.pieces) {
          p.el.style.transform = "";
          p.el.style.removeProperty("--k");
          p.el.style.removeProperty("--t");
          p.el.style.pointerEvents = "";
          p.key = "";
          if (p.btn) p.btn.removeAttribute("tabindex");
          p.focusable = true;
        }
      }
    }
    for (const sc of this.screens) {
      if (sc.box) {
        sc.box.style.opacity = "";
        sc.box.style.visibility = "";
        delete sc.box.dataset.k;
      }
      if (sc.line) {
        sc.line.style.transform = "";
        delete sc.line.dataset.y;
        sc.line.parentElement.classList.remove("is-on");
      }
    }
    if (this.faq) {
      for (const it of this.faq.items) {
        it.el.style.transform = "";
        it.el.style.opacity = "";
        it.riseKey = "";
        it.key = "";
      }
    }
    this.measure();
  }
}
