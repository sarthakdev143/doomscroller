// The page's side of the film. It hands the canvas to a worker (film-worker.js) when the browser can draw WebGL 2 on
// an OffscreenCanvas there, and otherwise runs the same renderer (film.js) here. Either way the page talks to it the
// same way: post the playhead and the light once per frame (only when they changed), read back acks.
//
// It also owns the cover fit on this side (where a point of the film lands on screen and back), measured only when
// the stage is resized, never per frame.

import { FilmEngine, coverScale } from "./film.js?v=443e2f01f9";

const WORKER_URL = new URL("./film-worker.js?v=05639469d5", import.meta.url);

export class Stage {
  /**
   * @param {HTMLCanvasElement} canvas
   * @param {{manifest: object, base: string, cam: string, hover: boolean, local?: boolean}} opts
   */
  constructor(canvas, { manifest, base, cam, hover, local = false, immediate = false }) {
    this.canvas = canvas;
    this.m = manifest;
    this.base = base;
    this.camName = cam;
    this.cam = manifest.cams[cam];
    this.hover = hover;
    this.size = { w: this.cam.w, h: this.cam.h };
    this.view = { cw: 1, ch: 1, top: 0, left: 0 };
    this.scale = [1, 1];
    this.seq = 0;
    this.sentKey = "";
    this.ack = { seq: -1, exact: false, pending: 1, head: 1 };
    this.waiters = [];
    this.reports = new Map();
    this.marks = {};
    this.error = null;
    this.bytes = { critical: 0, total: this.cam.packs[0].bytes };
    this.onProgress = null;
    this.onMark = null;
    this.state = { head: 1, dir: 1, pointer: [0.5, 0.5, 0], dim: 1, quality: 0, light: hover };
    this.mode = null; // "worker" | "local"
    this.critical = new Promise((resolve, reject) => {
      this.criticalDone = resolve;
      this.criticalFail = reject;
    });
    this.first = new Promise((resolve) => {
      this.firstDone = resolve;
    });
    this.wantLocal = local;
    this.immediate = immediate;
  }

  /** Measure the stage (on resize only): its box on screen and the cover fit. */
  measure(el) {
    const r = el.getBoundingClientRect();
    this.view = { cw: Math.max(1, r.width), ch: Math.max(1, r.height), top: r.top, left: r.left };
    this.scale = coverScale(this.size.w, this.size.h, this.view.cw, this.view.ch);
    const dpr = window.devicePixelRatio || 1;
    if (this.mode === "worker") this.worker.postMessage({ t: "resize", cw: this.view.cw, ch: this.view.ch, dpr });
    else if (this.engine) this.engine.resize(this.view.cw, this.view.ch, dpr);
  }

  start(el) {
    const r = el.getBoundingClientRect();
    this.view = { cw: Math.max(1, r.width), ch: Math.max(1, r.height), top: r.top, left: r.left };
    this.scale = coverScale(this.size.w, this.size.h, this.view.cw, this.view.ch);
    const canWorker = !this.wantLocal && typeof OffscreenCanvas !== "undefined" &&
      typeof this.canvas.transferControlToOffscreen === "function" && typeof Worker !== "undefined";
    if (canWorker) {
      try {
        this.startWorker();
        return;
      } catch (_) {
        /* fall through to the main thread */
      }
    }
    this.startLocal();
  }

  startWorker() {
    const dpr = window.devicePixelRatio || 1;
    const off = this.canvas.transferControlToOffscreen();
    const w = new Worker(WORKER_URL, { type: "module" });
    this.worker = w;
    this.mode = "worker";
    w.onmessage = (e) => this.onMsg(e.data);
    w.onerror = (e) => {
      e.preventDefault?.();
      this.fallback("worker failed to start");
    };
    w.postMessage({ t: "init", canvas: off, cw: this.view.cw, ch: this.view.ch, dpr, base: this.base, cam: this.cam,
      hover: this.hover, immediate: this.immediate }, [off]);
  }

  /** The worker could not draw here: a fresh canvas (the old one belongs to the worker now), on the main thread. */
  fallback(why) {
    if (this.mode === "local") return;
    this.marks.fallback = why;
    try {
      this.worker?.terminate();
    } catch (_) {
      /* already gone */
    }
    this.worker = null;
    const fresh = document.createElement("canvas");
    fresh.className = this.canvas.className;
    for (const [k, v] of Object.entries(this.canvas.dataset)) fresh.dataset[k] = v;
    this.canvas.replaceWith(fresh);
    this.canvas = fresh;
    this.startLocal();
  }

  startLocal() {
    this.mode = "local";
    try {
      this.engine = new FilmEngine(this.canvas, (m) => this.onMsg(m));
    } catch (err) {
      this.error = String(err && err.message ? err.message : err);
      this.criticalFail(new Error(this.error));
      return;
    }
    // a frame that lands draws on the next display frame, even before the page's own loop runs (the loader's first
    // frame waits on it)
    this.engine.wake = () => {
      if (this.raf) return;
      this.raf = requestAnimationFrame(() => {
        this.raf = 0;
        this.tick();
      });
    };
    this.engine.resize(this.view.cw, this.view.ch, window.devicePixelRatio || 1);
    this.engine.load({ base: this.base, cam: this.cam, hover: this.hover }).catch((err) => {
      this.error = String(err && err.message ? err.message : err);
      this.criticalFail(err);
    });
  }

  onMsg(m) {
    switch (m.t) {
      case "progress":
        this.bytes.critical = m.bytes;
        this.onProgress?.(m.bytes, m.total);
        break;
      case "pack":
        if (m.i === 0) this.criticalDone();
        this.onMark?.(`pack-${m.i}`);
        break;
      case "first":
        this.firstDone();
        break;
      case "drawn":
        this.ack = m;
        if (this.waiters.length) {
          this.waiters = this.waiters.filter((w) => {
            if (m.seq >= w.seq && (!m.pending || w.loose)) {
              w.resolve(m);
              return false;
            }
            return true;
          });
        }
        break;
      case "film-loaded":
        this.bytes.all = m.bytes;
        this.onMark?.("film-loaded");
        break;
      case "light-loaded":
        this.bytes.light = m.bytes;
        this.onMark?.("light-loaded");
        break;
      case "report": {
        const r = this.reports.get(m.id);
        if (r) {
          this.reports.delete(m.id);
          r(m.report);
        }
        break;
      }
      case "fail":
        this.fallback(m.msg);
        break;
      case "error":
        this.error = m.msg;
        if (m.fatal) this.criticalFail(new Error(m.msg));
        break;
      default:
        break;
    }
  }

  /** The page's state for this frame. Posted only when it changed; returns true if it was. */
  post(st) {
    Object.assign(this.state, st);
    const s = this.state;
    const key = `${s.head.toFixed(4)}:${s.dir}:${s.pointer[0].toFixed(4)}:${s.pointer[1].toFixed(4)}:` +
      `${s.pointer[2].toFixed(3)}:${s.dim.toFixed(3)}:${s.quality}:${s.light ? 1 : 0}`;
    if (key === this.sentKey) return false;
    this.sentKey = key;
    this.seq++;
    const msg = { ...s, seq: this.seq, pointer: s.pointer.slice() };
    if (this.mode === "worker") this.worker.postMessage({ t: "state", st: msg });
    else if (this.engine) {
      this.engine.set(msg);
      this.engine.wake();
    }
    return true;
  }

  /** On the main thread the renderer draws on the page's own frame. */
  tick() {
    if (this.mode !== "local" || !this.engine) return;
    const res = this.engine.draw();
    if (res) this.onMsg({ t: "drawn", ...res, pending: this.engine.pending() });
  }

  /** Draw the current state now; resolves once it is on screen (the recordings: they wait for pending() first, and
   *  their clock is fake, so no timer here). */
  drawNow() {
    const seq = this.seq;
    const msg = { ...this.state, seq, pointer: this.state.pointer.slice() };
    return new Promise((resolve) => {
      this.waiters.push({ seq, loose: true, resolve });
      if (this.mode === "worker") this.worker.postMessage({ t: "draw", st: msg });
      else if (this.engine) {
        this.engine.set(msg);
        const res = this.engine.draw(true);
        if (res) this.onMsg({ t: "drawn", ...res, pending: this.engine.pending() });
      }
    });
  }

  /** Busy: the last state posted is not on screen yet, or its frames are still decoding. */
  pending() {
    return this.ack.seq < this.seq || this.ack.pending ? 1 : 0;
  }

  report() {
    if (this.mode === "local") return Promise.resolve(this.engine ? this.engine.report() : null);
    if (!this.worker) return Promise.resolve(null);
    const id = Math.random().toString(36).slice(2);
    return new Promise((resolve) => {
      this.reports.set(id, resolve);
      this.worker.postMessage({ t: "report", id });
      setTimeout(() => {
        if (this.reports.delete(id)) resolve(null);
      }, 1500);
    });
  }

  /** The other camera's frames (a phone turned, a window resized across portrait), without a second loader. */
  swap(name) {
    if (name === this.camName || !this.m.cams[name]) return;
    this.camName = name;
    this.cam = this.m.cams[name];
    this.size = { w: this.cam.w, h: this.cam.h };
    this.scale = coverScale(this.size.w, this.size.h, this.view.cw, this.view.ch);
    this.sentKey = "";
    if (this.mode === "worker") this.worker.postMessage({ t: "cam", base: this.base, cam: this.cam, hover: this.hover });
    else if (this.engine) this.engine.load({ base: this.base, cam: this.cam, hover: this.hover }).catch(() => {});
  }

  /** Client pixel -> frame uv (y up), through the same cover fit as the shader. */
  toFrame(x, y) {
    const vx = (x - this.view.left) / this.view.cw;
    const vy = 1 - (y - this.view.top) / this.view.ch;
    return [(vx - 0.5) * this.scale[0] + 0.5, (vy - 0.5) * this.scale[1] + 0.5];
  }

  /** Frame uv (y up) -> client pixel: where a point of the film lands on screen. */
  fromFrame(u, v) {
    const vx = (u - 0.5) / this.scale[0] + 0.5;
    const vy = (v - 0.5) / this.scale[1] + 0.5;
    return [this.view.left + vx * this.view.cw, this.view.top + (1 - vy) * this.view.ch];
  }
}
