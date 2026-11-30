// The preview player.
//
// Preview: the clean excerpt the clip was cut from (GET /api/clips/{id}/edit/source), played through the edit's
// cut, with the captions (in the chosen look), hook, logo and memes drawn over it at the renderer's positions for
// the format on screen (frame.js). A cut jumps the excerpt forward; two decoders take turns, the next one parked on
// the next segment's first frame, so a join plays without a stall. The picture is framed as the renderer frames it:
// a wide source across a tall frame over a dimmed, blurred copy of itself.
//
// Version: a rendered file, as it is (its pixels already hold everything).
//
// Without an excerpt (a bundle that lost it) the preview falls back to the first render with the edits that differ
// drawn over it, as the editor always did.
//
// Times: every time the editor deals in is on the timeline of the current cut (cut time). A version may start later
// than that (a trimmed one), so `offset` is the cut time of its first frame.
import { ambient } from "../app-media.js";
import { CaptionLayer } from "./captions.js";
import { frameOf, logoBox, pct } from "./frame.js";
import { memeVisual } from "./media.js";
import { memeSpans, same } from "./state.js";
import { covers, toCut, toSource } from "./transcript.js";
import { clamp } from "./util.js";

const STEP = 1 / 30;
const HALF = STEP / 2;

export class Player {
  constructor(root, { onTime = () => {}, onPlayState = () => {} } = {}) {
    this.root = root;
    this.video = root.querySelector("[data-video]");
    this.srcs = [root.querySelector("[data-src-a]"), root.querySelector("[data-src-b]")].filter(Boolean);
    this.picture = root.querySelector("[data-picture]");
    this.broll = root.querySelector("[data-broll]");
    this.cutaways = []; // [{at, seconds, url}]: the clip's stock cutaways, anchored on excerpt moments
    this.backdrop = root.querySelector("[data-backdrop]");
    this.hookBox = root.querySelector("[data-ov-hook]");
    this.hookText = root.querySelector("[data-ov-hook-text]");
    this.logo = root.querySelector("[data-ov-logo]");
    this.memesBox = root.querySelector("[data-ov-memes]");
    this.capsBox = root.querySelector("[data-ov-caps]");
    this.note = root.querySelector("[data-ov-note]");
    this.modeTag = root.querySelector("[data-player-mode]");
    this.msg = root.querySelector("[data-player-msg]");
    this.skeleton = root.querySelector("[data-player-skeleton]");
    this.onTime = onTime;
    this.onPlayState = onPlayState;

    this.mode = "preview"; // "preview": your edits; "version": a rendered version as it is
    this.clean = false; // the preview plays the clean excerpt (else the fallback: the first render)
    this.offset = 0;
    this.state = null;
    this.burned = null; // what the playing video already shows (null: a clean picture, draw everything)
    this.ctx = null;
    this.model = null; // the cut (transcript.js cutModel): segments in excerpt seconds and the clip's speed
    this.words = []; // the cut's words in cut time, fixes applied, for the captions
    this.thumbs = new Map();
    this.logoUrl = "";
    this.selected = null;
    this.forceHook = false;
    this.frame = 0;
    this.memeKey = null;
    this.cutTime = 0;
    this.active = 0; // which decoder is on screen
    this.parked = -1; // the segment the other decoder waits on
    this.muted = false;
    this.aspect = "9:16";
    this.layout = "framed";
    this.burnedIn = false;
    this.geometry = frameOf("9:16");
    this.captions = this.capsBox ? new CaptionLayer(this.capsBox) : null;
    this.glow = this.backdrop ? ambient(this.backdrop) : null;

    for (const v of [this.video, ...this.srcs]) {
      v.addEventListener("play", () => {
        if (v === this.screen) {
          this.onPlayState(true);
          this.loop();
        }
      });
      v.addEventListener("pause", () => {
        if (v === this.screen && !this.swapping) {
          this.onPlayState(false);
          this.paint();
        }
      });
      v.addEventListener("seeked", () => {
        if (v === this.screen) this.paint();
      });
      v.addEventListener("timeupdate", () => {
        if (v === this.screen && v.paused) this.paint();
      });
      v.addEventListener("loadeddata", () => {
        if (v !== this.screen) return;
        this.skeleton.hidden = true;
        this.msg.hidden = true;
      });
      v.addEventListener("loadedmetadata", () => {
        if (v === this.srcs[0]) this.reframe();
      });
      v.addEventListener("error", () => {
        if (v !== this.screen || !v.getAttribute("src")) return;
        this.skeleton.hidden = true;
        this.message("This video didn’t load. Reload the page to try again; the download still works.");
      });
      v.addEventListener("click", () => this.toggle());
    }
  }

  /** The element on screen now. */
  get screen() {
    return this.clean && this.mode === "preview" ? this.srcs[this.active] : this.video;
  }

  get standby() {
    return this.srcs[1 - this.active];
  }

  /** Cut time now. */
  get time() {
    if (this.clean && this.mode === "preview") {
      if (!this.playing || !this.model) return this.cutTime;
      const t = toCut(this.model.segments, this.model.speed, this.screen.currentTime);
      return t === null ? this.model.seconds : t;
    }
    return (this.video.currentTime || 0) + this.offset;
  }

  get playing() {
    const v = this.screen;
    return Boolean(v) && !v.paused && !v.ended;
  }

  get videoEnd() {
    if (this.clean && this.mode === "preview") return this.model ? this.model.length : Infinity;
    const d = this.video.duration;
    return Number.isFinite(d) && d > 0 ? this.offset + d : Infinity;
  }

  message(text) {
    this.msg.textContent = text;
    this.msg.hidden = !text;
  }

  setMuted(muted) {
    this.muted = muted;
    this.video.muted = muted;
    this.srcs.forEach((v, n) => {
      v.muted = muted || n !== this.active;
    });
  }

  /** The clean excerpt to preview from (null: none, the preview falls back to the first render). */
  setSource(url) {
    this.clean = Boolean(url && this.srcs.length === 2);
    this.root.dataset.clean = String(this.clean);
    if (!this.clean) return;
    this.srcs.forEach((v) => {
      if (v.getAttribute("src") !== url) {
        v.src = url;
        v.load();
      }
    });
    this.glow?.follow(this.srcs[this.active]);
  }

  /** The format on screen: the frame, its picture and where everything sits on it. */
  setFormat(aspect, { layout = "framed", burnedIn = false } = {}) {
    this.aspect = aspect;
    this.layout = layout === "fill" ? "fill" : "framed";
    this.burnedIn = burnedIn;
    this.reframe();
  }

  reframe() {
    const src = this.srcs[0];
    const size = src && src.videoWidth ? { width: src.videoWidth, height: src.videoHeight } : {};
    const f = frameOf(this.aspect, { layout: this.layout, ...size });
    this.geometry = f;
    const r = this.root.style;
    r.setProperty("--frame-ratio", `${f.width} / ${f.height}`);
    r.setProperty("--frame-w", String(f.width / f.height));
    r.setProperty("--canvas-w", String(f.width));
    r.setProperty("--pic-x", pct(f, f.picture.x, "x"));
    r.setProperty("--pic-y", pct(f, f.picture.y, "y"));
    r.setProperty("--pic-w", pct(f, f.picture.w, "x"));
    r.setProperty("--pic-h", pct(f, f.picture.h, "y"));
    r.setProperty("--cap-y", pct(f, f.captionY, "y"));
    r.setProperty("--hook-y", pct(f, f.hookY, "y"));
    r.setProperty("--meme-w", pct(f, f.meme.width, "x"));
    r.setProperty("--meme-x", pct(f, 40, "x"));
    if ("bottom" in f.meme) {
      r.setProperty("--meme-bottom", pct(f, f.height - Math.max(f.meme.bottom, f.meme.minTop + 40), "y"));
      r.setProperty("--meme-top", "auto");
    } else {
      r.setProperty("--meme-top", pct(f, f.meme.top, "y"));
      r.setProperty("--meme-bottom", "auto");
    }
    this.root.dataset.aspect = f.aspect;
    this.root.dataset.fills = String(f.fills);
    this.root.dataset.hookTop = String(f.hookTop);
    this.memeKey = null;
    this.paint();
  }

  /** Load a version (or, without an excerpt, the fallback preview). `at` (cut time) is where to land. */
  load({ url, offset = 0, mode = "preview", label = "Preview", burned = null, poster = "", at = null }) {
    const land = at === null ? this.time : at;
    this.pause();
    this.mode = mode;
    this.burned = burned;
    this.modeTag.textContent = label;
    this.root.dataset.mode = mode;
    if (this.clean && mode === "preview") {
      this.skeleton.hidden = this.srcs[this.active].readyState >= 2;
      this.seek(land);
      this.paint();
      return Promise.resolve();
    }
    const v = this.video;
    if (v.getAttribute("src") === url) {
      this.offset = offset;
      this.seek(land);
      this.paint();
      return Promise.resolve();
    }
    this.offset = offset;
    this.skeleton.hidden = false;
    this.message("");
    return new Promise((resolve) => {
      const done = () => {
        v.removeEventListener("loadedmetadata", done);
        v.removeEventListener("error", done);
        this.seek(land);
        this.paint();
        resolve();
      };
      v.addEventListener("loadedmetadata", done);
      v.addEventListener("error", done);
      if (poster) v.poster = poster;
      v.src = url;
      v.load();
    });
  }

  /** The edit to preview: its state, the cut's model and the cut's words (cut time, fixes applied). */
  setState(state, ctx, model = null, words = null) {
    const cutChanged = model !== this.model;
    this.state = state;
    this.ctx = ctx;
    this.model = model;
    if (words) this.words = words;
    if (this.captions) {
      const on = Boolean(this.clean && model && state.captions.enabled && ctx.timed !== false && !this.burnedIn);
      this.captions.set(this.words, state.captions.style, { on });
    }
    if (cutChanged && this.clean && this.mode === "preview" && model) {
      // The same moment of the clip, wherever the new cut puts it.
      const keep = this.playing;
      this.cutTime = clamp(this.cutTime, 0, model.length);
      this.parked = -1;
      if (!keep) this.seek(this.cutTime);
    }
    this.paint();
  }

  /** The clip's stock cutaways ({at, seconds, url}), shown over the picture where the cut still plays them. */
  setCutaways(list) {
    this.cutaways = Array.isArray(list) ? list.filter((c) => c && c.url && Number.isFinite(c.at)) : [];
  }

  /** The cutaway playing at cut time `t` ({url, from}: seconds into its window), or null. */
  cutawayAt(t) {
    const s = this.state;
    if (!this.model || !s || !s.broll.enabled) return null;
    for (const c of this.cutaways) {
      // The engine keeps a cutaway only while the cut still plays the moment it is anchored on (editor._covered).
      if (!covers(this.model.segments, c.at)) continue;
      const start = toCut(this.model.segments, this.model.speed, c.at);
      if (start !== null && t >= start && t < start + c.seconds) return { url: c.url, from: t - start };
    }
    return null;
  }

  /** Show the cutaway for `t` over the picture, in step with the clip. */
  showCutaway(t) {
    const v = this.broll;
    if (!v) return;
    const hit = this.clean && this.mode === "preview" ? this.cutawayAt(t) : null;
    v.hidden = !hit;
    if (!hit) {
      if (!v.paused) v.pause();
      return;
    }
    if (v.getAttribute("src") !== hit.url) {
      v.src = hit.url;
      v.load();
    }
    const want = hit.from;
    if (Math.abs((v.currentTime || 0) - want) > 0.25 || !this.playing) {
      try {
        v.currentTime = want;
      } catch (_) {
        /* not seekable yet */
      }
    }
    if (this.playing && v.paused) {
      const p = v.play();
      if (p && p.catch) p.catch(() => {});
    } else if (!this.playing && !v.paused) v.pause();
  }

  /** `memes`: [{id, url, label}] from the editor's list of memes it can use. */
  setThumbs(memes) {
    this.thumbs = new Map((memes || []).map((m) => [m.id, { url: m.url || "", label: m.label || "Meme", mediaType: m.mediaType || "" }]));
    this.memeKey = null;
  }

  setLogoUrl(url) {
    this.logoUrl = url || "";
  }

  select(k) {
    this.selected = k;
    this.memeKey = null;
    this.paint();
  }

  /* ---- the clean preview: the excerpt through the cut ------------------------------------------ */

  /** The segment (index) holding excerpt moment `x`, else the first one after it, else -1. */
  segmentAt(x) {
    const segs = this.model ? this.model.segments : [];
    for (let k = 0; k < segs.length; k += 1) if (x < segs[k][1] - HALF) return k;
    return -1;
  }

  /** Put the decoder off screen on segment `k`'s first frame, so the cut to it needs no seek. */
  park(k) {
    const segs = this.model ? this.model.segments : [];
    const v = this.standby;
    if (!v || k < 0 || k >= segs.length || this.parked === k) return;
    this.parked = k;
    v.pause();
    v.muted = true;
    v.playbackRate = this.model.speed;
    try {
      v.currentTime = segs[k][0];
    } catch (_) {
      this.parked = -1;
    }
  }

  /** Cut to segment `k`: the parked decoder takes over when it is ready, else the one on screen seeks. */
  jump(k) {
    const segs = this.model.segments;
    const v = this.standby;
    const ready = this.parked === k && v.readyState >= 2 && Math.abs(v.currentTime - segs[k][0]) < 0.06;
    if (ready) {
      const old = this.screen;
      this.swapping = true;
      this.active = 1 - this.active;
      v.muted = this.muted;
      v.playbackRate = this.model.speed;
      const p = v.play();
      if (p && p.catch) p.catch(() => {});
      this.root.dataset.screen = String(this.active);
      old.pause();
      old.muted = true;
      this.swapping = false;
      this.glow?.follow(v);
      this.parked = -1;
    } else {
      this.screen.currentTime = segs[k][0];
    }
    this.park(k + 1);
  }

  seek(t) {
    if (this.clean && this.mode === "preview") {
      if (!this.model) return;
      this.cutTime = clamp(t, 0, this.model.length);
      const x = toSource(this.model.segments, this.model.speed, Math.min(this.cutTime, this.model.seconds - HALF));
      const v = this.screen;
      try {
        v.currentTime = x;
      } catch (_) {
        /* not seekable yet: the next seek lands */
      }
      this.parked = -1;
      this.park(this.segmentAt(x) + 1);
      this.paint();
      return;
    }
    const v = this.video;
    const d = Number.isFinite(v.duration) && v.duration > 0 ? v.duration : null;
    const local = Math.max(0, t - this.offset);
    try {
      v.currentTime = d === null ? local : clamp(local, 0, Math.max(0, d - STEP));
    } catch (_) {
      /* not seekable yet: load() seeks again once metadata arrives */
    }
    this.paint();
  }

  nudge(seconds) {
    this.seek(this.time + seconds);
  }

  async play() {
    const v = this.screen;
    if (this.mode === "preview" && this.state) {
      const { start_s: start, end_s: end } = this.state.trim;
      const t = this.time;
      if (t < start - 0.05 || t >= end - 0.05) this.seek(start);
    } else if (v.ended || v.currentTime >= (v.duration || 0) - STEP) {
      v.currentTime = 0;
    }
    if (this.clean && this.mode === "preview" && this.model) {
      v.playbackRate = this.model.speed;
      v.muted = this.muted;
    }
    try {
      await v.play();
    } catch (_) {
      /* autoplay policy or a missing video: the error handler explains the second case */
    }
  }

  pause() {
    if (this.clean && this.mode === "preview") this.cutTime = this.time;
    [this.video, ...this.srcs].forEach((v) => {
      if (!v.paused) v.pause();
    });
  }

  toggle() {
    if (this.playing) this.pause();
    else this.play();
  }

  loop() {
    cancelAnimationFrame(this.frame);
    const tick = () => {
      if (!this.playing) return;
      if (this.mode === "preview" && this.state) {
        if (this.clean && this.model) this.follow();
        if (!this.playing) return;
        const { start_s: start, end_s: end } = this.state.trim;
        const t = this.time;
        if (t >= end - HALF) {
          // Stop on the trim's last frame; the next Play starts again at the first.
          this.pause();
          this.seek(end - STEP);
          return;
        }
        if (t < start - 0.1) this.seek(start);
      }
      this.paint();
      this.frame = requestAnimationFrame(tick);
    };
    this.frame = requestAnimationFrame(tick);
  }

  /** While the excerpt plays: at the end of a segment, cut to the next one. */
  follow() {
    const segs = this.model.segments;
    const x = this.screen.currentTime;
    const k = this.segmentAt(x);
    if (k < 0) {
      this.pause();
      this.seek(this.model.length);
      return;
    }
    if (x < segs[k][0] - HALF) this.jump(k); // in a gap the cut removed
    else if (x >= segs[k][1] - HALF) {
      if (k + 1 < segs.length) this.jump(k + 1);
      else {
        this.pause();
        this.seek(this.model.length);
      }
    } else if (this.parked !== k + 1) this.park(k + 1);
    this.cutTime = this.time;
  }

  /* ---- the overlay ------------------------------------------------------------------------------ */

  /** Draw the overlay for the current time. Cheap enough to run every frame. */
  paint() {
    const t = this.time;
    this.onTime(t);
    const s = this.state;
    const preview = this.mode === "preview" && s;
    const burned = this.clean ? null : this.burned;
    const lim = this.ctx ? this.ctx.limits : null;
    const f = this.geometry;

    if (this.captions) {
      if (preview && this.clean) this.captions.paint(t);
      else this.captions.paint(-1);
    }
    this.showCutaway(t);

    // Hook: the yellow box over the opening seconds of the (trimmed) clip.
    const hookOn = Boolean(preview && s.hook.enabled && s.hook.text &&
      !(burned && burned.hook.enabled && burned.hook.text === s.hook.text) &&
      (this.forceHook || (t >= s.trim.start_s - 0.01 && t < s.trim.start_s + (lim ? lim.hookSeconds : 2.5))));
    this.hookBox.hidden = !hookOn;
    if (hookOn && this.hookText.textContent !== s.hook.text) this.hookText.textContent = s.hook.text;

    // Logo: only when it differs from what the video already shows.
    const logoOn = Boolean(preview && this.logoUrl && this.ctx && this.ctx.logoAvailable && s.logo.enabled &&
      !(burned && same(burned.logo, s.logo)));
    this.logo.hidden = !logoOn;
    if (logoOn) {
      if (this.logo.getAttribute("src") !== this.logoUrl) this.logo.src = this.logoUrl;
      const box = logoBox(f, s.logo.position, s.logo.scale);
      const st = this.logo.style;
      st.left = pct(f, box.x, "x");
      st.top = pct(f, box.y, "y");
      st.width = pct(f, box.w, "x");
      st.height = pct(f, box.h, "y");
      this.logo.dataset.anchor = box.anchor;
    }
    // A logo in the top-right corner owns that slot, so memes slide in on the left (render.py).
    this.root.dataset.memesLeft = String(Boolean(logoOn && s.logo.position === "top-right"));

    // Memes the video doesn't already have, while they are on screen.
    const shown = [];
    if (preview) {
      const spans = memeSpans(s.memes, lim ? lim.memeMin : 0.5); // when each really shows (one corner, no overlap)
      s.memes.forEach((m, k) => {
        if (m.gone) return;
        const inBurned = burned && burned.memes.some((b) => b.id === m.id && Math.abs(b.start_s - m.start_s) < 0.05 &&
          Math.abs(b.duration_s - m.duration_s) < 0.05);
        if ((!inBurned || k === this.selected) && t >= spans[k].start && t < spans[k].end) shown.push(k);
      });
    }
    // Rebuilt only when the set on screen changes (at a meme's edges), never every frame.
    const key = shown.map((k) => `${k}:${s.memes[k].id}:${k === this.selected}`).join("|");
    if (key !== this.memeKey) {
      this.memeKey = key;
      this.memesBox.textContent = "";
      shown.forEach((k) => {
        const meme = this.thumbs.get(s.memes[k].id) || { url: "", label: "Meme" };
        const node = memeVisual(meme.url, meme.label, "ed-ov__meme", meme.mediaType);
        node.dataset.selected = String(k === this.selected);
        this.memesBox.append(node);
      });
    }

    // Where the picture can't show the edit.
    let note = "";
    if (preview) {
      if (!this.clean && (t < this.offset - 0.05 || t > this.videoEnd + 0.05)) {
        note = "This part isn’t in the video you’re previewing. Render to see it.";
      } else if (!this.playing && (t < s.trim.start_s - 0.01 || t > s.trim.end_s + 0.01)) note = "Cut by the trim";
    }
    this.note.hidden = !note;
    if (note && this.note.textContent !== note) this.note.textContent = note;
  }
}
