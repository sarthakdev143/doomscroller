// The transcript: edit the clip by its words. Every word of the excerpt is a button in its sentence; the clip's
// words read as text, words it no longer plays are struck through, and the sentences before and after the clip wait
// dimmed at either end. Select words (click, drag, Shift+click, Shift+arrows; a tap on a phone takes the whole
// sentence), then Delete removes them and Delete again on removed words brings them back. Adding a sentence from
// either end extends the clip. Enter or F2 fixes a word's spelling without moving it. Each change is one undo step
// and the preview plays the new cut at once.
import { el } from "../api.js";
import { applyKeep, editedText, setEdit } from "./state.js";
import { context, cutModel, flat, sameKeep, sentenceOf, setRange, wholeSentences } from "./transcript.js";
import { secs, stamp, wordAt } from "./util.js";

const coarse = typeof window !== "undefined" && window.matchMedia && window.matchMedia("(pointer: coarse)").matches;

export class Script {
  constructor(root, { store, getCtx, onSeek, onPlay, getTime }) {
    this.root = root;
    this.store = store;
    this.getCtx = getCtx;
    this.onSeek = onSeek;
    this.onPlay = onPlay;
    this.getTime = getTime;
    this.box = root.querySelector("[data-script]");
    this.tools = root.querySelector("[data-script-tools]");
    this.selText = root.querySelector("[data-script-sel]");
    this.cutBtn = root.querySelector("[data-script-cut]");
    this.keepBtn = root.querySelector("[data-script-keep]");
    this.fixBtn = root.querySelector("[data-script-fix]");
    this.length = root.querySelector("[data-script-length]");
    this.delta = root.querySelector("[data-script-delta]");
    this.reset = root.querySelector("[data-script-reset]");
    this.live = root.querySelector("[data-script-live]");
    this.t = null;
    this.sel = null; // [anchor, head]: word numbers
    this.focusW = null;
    this.nowW = -1;
    this.key = "";
    this.drag = null;
    this.bind();
  }

  setup(t) {
    this.t = t;
    this.root.dataset.timed = String(t.timed);
    this.focusW = t.cut[0][0];
  }

  get state() {
    return this.store.state;
  }

  /* ---- drawing -------------------------------------------------------------------------------- */

  /** Rebuild the words when the cut or a fix changed; otherwise only mark what moved. */
  sync(state, model, force = false) {
    if (!this.t) return;
    const key = JSON.stringify([state.cut && state.cut.keep, state.captions.edits]);
    if (force || key !== this.key) {
      this.key = key;
      this.build(state, model);
    }
    this.marks();
    this.summary(model);
  }

  build(state, model) {
    const t = this.t;
    const keep = state.cut.keep;
    const kept = model.kept;
    const { before, after } = context(t, keep);
    const first = keep[0][0];
    const last = keep[keep.length - 1][1];
    const hadFocus = this.box.contains(document.activeElement);
    const startOf = new Map(model.words.map((w) => [w.w, w.start_s]));
    this.box.textContent = "";
    const sentence = ([a, b], where) => {
      const p = el("p", { class: "ed-sent", "data-where": where, "data-first": a });
      const firstKept = flat([[a, b]]).find((n) => kept.has(n));
      if (where === "clip" && firstKept !== undefined) {
        p.append(el("button", { class: "ed-sent__time", type: "button", tabindex: "-1", "data-seek": startOf.get(firstKept),
          "data-track": "editor-script-time", "aria-label": `Play from ${stamp(startOf.get(firstKept))}`,
          text: stamp(startOf.get(firstKept)) }));
      } else if (where !== "clip") {
        p.append(el("button", { class: "ed-sent__add", type: "button", tabindex: "-1", "data-add": `${a}:${b}`,
          "data-track": "editor-script-add", "aria-label": `Add the sentence ${where === "before" ? "before" : "after"} the clip`,
          text: "+" }));
      } else {
        p.append(el("span", { class: "ed-sent__time ed-sent__time--gone", "aria-hidden": "true", text: "" }));
      }
      const words = el("span", { class: "ed-sent__words", dir: "auto" });
      for (let n = a; n <= b; n += 1) {
        const w = t.words[n];
        const fixed = editedText(state, w);
        const out = n < first || n > last;
        const gone = !out && !kept.has(n);
        const label = fixed !== null ? fixed : w.text;
        const token = el("button", {
          class: "ed-tok", type: "button", "data-w": n, tabindex: n === this.focusW ? "0" : "-1", "aria-pressed": "false",
          "data-track": "editor-script-word", "data-out": out ? "true" : null, "data-gone": gone ? "true" : null,
          "data-fixed": fixed !== null ? "true" : null, title: fixed !== null ? `Was “${w.text}”` : null,
        }, label);
        if (gone || out) token.append(el("span", { class: "visually-hidden", text: out ? " (not in the clip)" : " (cut)" }));
        words.append(token, " ");
      }
      p.append(words);
      return p;
    };
    if (before.length) {
      const group = el("div", { class: "ed-script__ctx", "data-ctx": "before" });
      [...before].reverse().forEach((s) => group.append(sentence(s, "before")));
      this.box.append(group);
    }
    const clip = el("div", { class: "ed-script__clip" });
    t.sentences.filter(([a, b]) => b >= first && a <= last).forEach((s) => clip.append(sentence(s, "clip")));
    this.box.append(clip);
    if (after.length) {
      const group = el("div", { class: "ed-script__ctx", "data-ctx": "after" });
      after.forEach((s) => group.append(sentence(s, "after")));
      this.box.append(group);
    }
    this.nowW = -1;
    if (hadFocus) this.token(this.focusW)?.focus({ preventScroll: true });
  }

  token(n) {
    return n === null || n === undefined ? null : this.box.querySelector(`.ed-tok[data-w="${n}"]`);
  }

  /** The selection as [first, last] (phrase-timed speech: whole sentences), or null. */
  range() {
    if (!this.sel) return null;
    const [a, b] = this.sel;
    const lo = Math.min(a, b);
    const hi = Math.max(a, b);
    return this.t.timed ? [lo, hi] : wholeSentences(this.t, lo, hi);
  }

  marks() {
    const r = this.range();
    this.box.querySelectorAll(".ed-tok").forEach((node) => {
      const n = Number(node.dataset.w);
      const on = Boolean(r && n >= r[0] && n <= r[1]);
      if ((node.dataset.sel === "true") !== on) {
        if (on) node.dataset.sel = "true";
        else delete node.dataset.sel;
        node.setAttribute("aria-pressed", String(on));
      }
    });
    this.toolbar(r);
  }

  toolbar(r) {
    const has = Boolean(r);
    this.tools.dataset.active = String(has);
    if (!has) {
      this.selText.textContent = this.t.timed ? "Select words to cut" : "Select sentences to cut";
      this.cutBtn.disabled = true;
      this.keepBtn.disabled = true;
      this.fixBtn.hidden = true;
      return;
    }
    const kept = cutModel(this.t, this.state.cut.keep).kept;
    const ids = flat([r]);
    const someKept = ids.some((n) => kept.has(n));
    const someOut = ids.some((n) => !kept.has(n));
    const words = ids.length;
    const seconds = ids.reduce((n, w) => n + (this.t.words[w].end_s - this.t.words[w].start_s), 0) / (this.t.speed || 1);
    this.selText.textContent = `${words === 1 ? "1 word" : `${words} words`} · ${secs(seconds)}`;
    this.cutBtn.disabled = !someKept;
    this.keepBtn.disabled = !someOut;
    const keep = this.state.cut.keep;
    const outside = ids[0] > keep[keep.length - 1][1] || ids[ids.length - 1] < keep[0][0];
    this.keepBtn.textContent = outside ? "Add to clip" : "Restore";
    this.fixBtn.hidden = !(this.t.timed && words === 1 && kept.has(ids[0]));
  }

  summary(model) {
    const first = cutModel(this.t, this.t.cut);
    this.length.textContent = stamp(model.length);
    const diff = model.length - first.length;
    this.delta.textContent = Math.abs(diff) < 0.05 ? "" : `${diff > 0 ? "+" : "−"}${secs(Math.abs(diff))}`;
    this.delta.dataset.sign = diff > 0 ? "up" : "down";
    this.reset.hidden = sameKeep(this.state.cut.keep, this.t.cut);
  }

  /** The playhead moved: mark the word being said. */
  setTime(t, model, playing) {
    if (!this.t || !model) return;
    const k = wordAt(model.words, t);
    const w = k >= 0 ? model.words[k].w : -1;
    if (w === this.nowW) return;
    this.token(this.nowW)?.removeAttribute("data-now");
    this.nowW = w;
    const node = this.token(w);
    if (!node) return;
    node.dataset.now = "true";
    if (playing && !this.box.contains(document.activeElement)) {
      const box = this.box.getBoundingClientRect();
      const at = node.getBoundingClientRect();
      if (at.top < box.top + 24 || at.bottom > box.bottom - 24) this.box.scrollTop += at.top - box.top - box.height / 3;
    }
  }

  /* ---- changing the cut ---------------------------------------------------------------------- */

  say(text) {
    this.live.textContent = "";
    window.setTimeout(() => {
      this.live.textContent = text;
    }, 30);
  }

  quote(r) {
    const text = flat([r]).map((n) => editedText(this.state, this.t.words[n]) ?? this.t.words[n].text).join(" ");
    return text.length > 60 ? `${text.slice(0, 57)}…` : text;
  }

  /** Keep (`on`) or cut the selection, if the clip stays within its limits. */
  apply(on) {
    const r = this.range();
    if (!r) return;
    const ctx = this.getCtx();
    const keep = setRange(this.state.cut.keep, r[0], r[1], on);
    if (!keep.length) {
      this.say("A clip keeps at least one sentence.");
      return;
    }
    const model = cutModel(this.t, keep);
    if (model.seconds < ctx.limits.minClip) {
      this.say(`A clip keeps at least ${ctx.limits.minClip} seconds.`);
      this.flash("short");
      return;
    }
    if (model.seconds > this.t.max + ctx.limits.cutTolerance) {
      this.say(`This clip can run up to ${stamp(this.t.max)}.`);
      this.flash("long");
      return;
    }
    if (sameKeep(keep, this.state.cut.keep)) return;
    this.store.change((s) => applyKeep(s, keep, ctx), { reason: "cut" });
    this.say(`${on ? "Kept" : "Cut"} “${this.quote(r)}”. The clip is now ${stamp(model.length)}.`);
  }

  /** Back to the words the clip was made with. */
  restoreAll() {
    if (sameKeep(this.state.cut.keep, this.t.cut)) return;
    const ctx = this.getCtx();
    this.store.change((s) => applyKeep(s, this.t.cut, ctx), { reason: "cut" });
    this.sel = null;
    this.say(`Back to the clip’s own words. It is ${stamp(cutModel(this.t, this.t.cut).length)}.`);
  }

  flash(why) {
    this.root.dataset.refused = why;
    window.clearTimeout(this.flashTimer);
    this.flashTimer = window.setTimeout(() => delete this.root.dataset.refused, 1400);
  }

  /** Add a whole sentence from either side of the clip. */
  add(a, b) {
    this.sel = [a, b];
    this.apply(true);
    this.sel = [a, a];
    this.focusW = a;
    this.marks();
  }

  /* ---- selecting --------------------------------------------------------------------------------- */

  select(a, b = a, { seek = true } = {}) {
    this.sel = [a, b];
    this.rove(b);
    this.marks();
    if (seek) this.seekTo(b);
  }

  seekTo(n) {
    const model = cutModel(this.t, this.state.cut.keep);
    const hit = model.words.find((w) => w.w === n);
    if (hit) this.onSeek(hit.start_s + 0.01);
  }

  rove(n) {
    if (this.focusW === n) return;
    this.token(this.focusW)?.setAttribute("tabindex", "-1");
    this.focusW = n;
    this.token(n)?.setAttribute("tabindex", "0");
  }

  focusWord(n) {
    this.rove(n);
    this.token(n)?.focus();
  }

  wordFrom(target) {
    const node = target instanceof Element ? target.closest(".ed-tok") : null;
    return node ? Number(node.dataset.w) : null;
  }

  bind() {
    this.box.addEventListener("pointerdown", (e) => {
      const n = this.wordFrom(e.target);
      if (n === null || e.button > 0) return;
      if (e.pointerType === "touch" || coarse) {
        // A tap takes the whole sentence; a tap inside a sentence already taken narrows to that word.
        const [a, b] = sentenceOf(this.t, n);
        const r = this.range();
        const whole = r && r[0] === a && r[1] === b;
        if (whole && this.t.timed) this.select(n, n);
        else this.select(a, b, { seek: false });
        if (!whole) this.seekTo(a);
        e.preventDefault();
        this.token(n)?.focus({ preventScroll: true });
        return;
      }
      e.preventDefault();
      this.token(n)?.focus({ preventScroll: true });
      if (e.shiftKey && this.sel) this.select(this.sel[0], n, { seek: false });
      else this.select(n, n);
      this.drag = { from: this.sel[0], id: e.pointerId };
      try {
        this.box.setPointerCapture(e.pointerId);
      } catch (_) {
        /* a pointer the browser no longer tracks: the drag just ends at the box's edge */
      }
    });
    this.box.addEventListener("pointermove", (e) => {
      if (!this.drag || e.pointerId !== this.drag.id) return;
      const hit = document.elementFromPoint(e.clientX, e.clientY);
      const n = this.wordFrom(hit);
      if (n !== null && this.sel && n !== this.sel[1]) this.select(this.drag.from, n, { seek: false });
    });
    const stop = () => {
      this.drag = null;
    };
    this.box.addEventListener("pointerup", stop);
    this.box.addEventListener("pointercancel", stop);
    this.box.addEventListener("click", (e) => {
      const seek = e.target.closest("[data-seek]");
      if (seek) this.onSeek(Number(seek.dataset.seek) + 0.01);
      const add = e.target.closest("[data-add]");
      if (add) {
        const [a, b] = add.dataset.add.split(":").map(Number);
        this.add(a, b);
      }
      // Enter on a focused word (a click with no pointer) selects it.
      const n = this.wordFrom(e.target);
      if (n !== null && e.detail === 0) this.select(n, n);
    });
    this.box.addEventListener("dblclick", (e) => {
      const n = this.wordFrom(e.target);
      if (n !== null && this.t.timed) this.fix(n);
    });
    this.box.addEventListener("keydown", (e) => this.keys(e));
    this.box.addEventListener("focusin", (e) => {
      const n = this.wordFrom(e.target);
      if (n !== null) this.rove(n);
    });
    this.cutBtn.addEventListener("click", () => this.apply(false));
    this.keepBtn.addEventListener("click", () => this.apply(true));
    this.fixBtn.addEventListener("click", () => {
      const r = this.range();
      if (r) this.fix(r[0]);
    });
    this.reset.addEventListener("click", () => this.restoreAll());
  }

  keys(e) {
    const n = this.wordFrom(e.target);
    if (n === null || e.target.matches("input")) return;
    const t = this.t;
    let next = null;
    if (e.key === "ArrowRight") next = Math.min(t.words.length - 1, n + 1);
    else if (e.key === "ArrowLeft") next = Math.max(0, n - 1);
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      const [a, b] = sentenceOf(t, n);
      const other = e.key === "ArrowDown" ? sentenceOf(t, b + 1) : sentenceOf(t, a - 1);
      next = e.key === "ArrowDown" ? (b + 1 < t.words.length ? other[0] : n) : (a > 0 ? other[0] : n);
    } else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = t.words.length - 1;
    else if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      if (!this.sel) this.select(n, n, { seek: false });
      const kept = cutModel(t, this.state.cut.keep).kept;
      this.apply(!flat([this.range()]).some((w) => kept.has(w)));
      this.token(this.focusW)?.focus();
      return;
    } else if (e.key === "Enter" || e.key === "F2") {
      if (e.key === "F2" || (this.sel && this.sel[0] === n && this.sel[1] === n)) {
        e.preventDefault();
        if (t.timed) this.fix(n);
      }
      return;
    } else if (e.key === "Escape") {
      this.sel = null;
      this.marks();
      return;
    } else if (e.key === " " || e.key === "k") {
      e.preventDefault();
      this.onPlay();
      return;
    }
    if (next === null) return;
    e.preventDefault();
    if (e.shiftKey) this.select(this.sel ? this.sel[0] : n, next, { seek: false });
    else this.select(next, next);
    this.focusWord(next);
  }

  /** Fix one word's spelling in place: Enter saves, Escape cancels. Its timing never changes. */
  fix(n) {
    const word = this.t.words[n];
    const button = this.token(n);
    if (!word || !button) return;
    const ctx = this.getCtx();
    this.select(n, n);
    const current = editedText(this.state, word) ?? word.text;
    const input = el("input", {
      class: "ed-word-input", type: "text", value: current, maxlength: ctx.limits.captionChars,
      size: Math.max(3, current.length + 1), spellcheck: "true", autocomplete: "off", dir: "auto",
      "aria-label": `Fix the word “${word.text}”. Enter saves, Escape cancels.`,
    });
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true;
      const text = input.value;
      input.replaceWith(button);
      if (save && text.trim()) {
        const changed = this.store.change((s) => setEdit(s, word, text, ctx.limits.captionChars), { reason: "caption" });
        if (changed) this.say(`“${word.text}” now reads “${text.trim()}”.`);
      }
      this.token(n)?.focus();
    };
    input.addEventListener("keydown", (ev) => {
      ev.stopPropagation();
      if (ev.key === "Enter") {
        ev.preventDefault();
        finish(true);
      } else if (ev.key === "Escape") {
        ev.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("input", () => {
      input.size = Math.max(3, input.value.length + 1);
    });
    input.addEventListener("blur", () => finish(true));
    button.replaceWith(input);
    input.focus();
    input.select();
  }
}
