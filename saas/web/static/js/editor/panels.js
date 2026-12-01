// The inspector: the words on screen (captions and their look, the hook), logo, memes and sound; the transcript has
// its own module (script.js). Each control writes to the store; sync() puts the state back into the controls (after
// undo, redo or a timeline drag) and leaves alone a control that has focus.
import { el } from "../api.js";
import { memeVisual } from "./media.js";
import { clearStart, fitMeme, memeSpans } from "./state.js";
import { clamp, stamp } from "./util.js";

const $ = (root, sel) => root.querySelector(sel);

export class Panels {
  constructor(root, { store, onSeek, onSelectMeme, getTime, player }) {
    this.root = root;
    this.store = store;
    this.onSeek = onSeek;
    this.onSelectMeme = onSelectMeme;
    this.getTime = getTime;
    this.player = player;
    this.ctx = null;
    this.labels = new Map();
    this.available = [];
    this.selected = null;
    this.atText = "";
    this.rows = [];

    this.captions = {
      enabled: $(root, "[data-captions-enabled]"),
      styles: $(root, "[data-caption-styles]"),
      styleName: $(root, "[data-caption-style-name]"),
      none: $(root, "[data-captions-none]"),
    };
    this.hook = {
      enabled: $(root, "[data-hook-enabled]"),
      text: $(root, "[data-hook-text]"),
      count: $(root, "[data-hook-count]"),
    };
    this.logo = {
      enabled: $(root, "[data-logo-enabled]"),
      missing: $(root, "[data-logo-missing]"),
      corners: $(root, "[data-logo-corners]"),
      scale: $(root, "[data-logo-scale]"),
      out: $(root, "[data-logo-scale-out]"),
    };
    this.memes = {
      at: $(root, "[data-meme-at]"),
      picker: $(root, "[data-meme-picker]"),
      none: $(root, "[data-memes-none]"),
      full: $(root, "[data-memes-full]"),
      locked: $(root, "[data-memes-locked]"),
      list: $(root, "[data-meme-list]"),
      empty: $(root, "[data-meme-list-empty]"),
      count: $(root, "[data-meme-count]"),
    };
    this.sound = {
      sfx: $(root, "[data-sfx-enabled]"),
      music: $(root, "[data-music-enabled]"),
      volume: $(root, "[data-music-volume]"),
      volumeOut: $(root, "[data-music-volume-out]"),
      volumeField: $(root, "[data-music-volume-field]"),
      broll: $(root, "[data-broll-enabled]"),
    };
    this.bind();
  }

  change(mutate, opts) {
    return this.store.change(mutate, opts);
  }

  /* ---- setup --------------------------------------------------------------------------------- */

  setup(ctx, available, labels) {
    this.ctx = ctx;
    this.available = available;
    this.labels = labels;
    const lim = ctx.limits;
    this.hook.text.maxLength = lim.hookChars;
    this.logo.scale.min = String(Math.round(lim.logoMin * 100));
    this.logo.scale.max = String(Math.round(lim.logoMax * 100));
    this.sound.volume.min = String(lim.dbMin);
    this.sound.volume.max = String(lim.dbMax);
    // A clip with no words timed one by one draws no word captions: there is no look to choose.
    const speaks = Boolean(ctx.transcript && ctx.transcript.timed) || ctx.words.length > 0;
    this.captions.none.hidden = speaks;
    this.captions.styles.hidden = !speaks;
    // Each look as libass draws it, in the clip's own script (the server says which stills show it).
    if (ctx.captionPreview === "hi") {
      this.captions.styles.querySelectorAll("img[data-capstyle-img]").forEach((img) => {
        img.src = img.src.replace("-en-still.webp", "-hi-still.webp");
      });
    }
    this.logo.missing.hidden = Boolean(ctx.logoAvailable);
    // The engine only places memes on clips cut from speech; say so here, not after a failed render.
    this.memes.locked.hidden = ctx.memesEditable;
    this.root.querySelector("[data-meme-tools]").hidden = !ctx.memesEditable;
    this.buildPicker();
  }

  buildPicker() {
    const { picker, none } = this.memes;
    picker.textContent = "";
    none.hidden = this.available.length > 0 || !this.ctx.memesEditable;
    this.available.forEach((m) => {
      const label = this.labels.get(m.id) || "Meme";
      const tile = el("button", { class: "ed-pick", type: "button", "data-id": m.id, "data-track": "editor-meme-add" },
        el("span", { class: "ed-pick__media" }, memeVisual(m.url, label, "ed-pick__img", m.mediaType)),
        el("span", { class: "ed-pick__label", text: label }),
        el("span", { class: "ed-pick__tag", text: m.custom ? "Your brand kit" : "From this clip" }));
      picker.append(tile);
    });
  }

  /* ---- events -------------------------------------------------------------------------------- */

  bind() {
    const c = this.captions;
    c.enabled.addEventListener("change", () => this.change((s) => {
      s.captions.enabled = c.enabled.checked;
    }));
    c.styles.addEventListener("change", (e) => {
      if (e.target.name !== "ed-caption-style") return;
      this.change((s) => {
        s.captions.style = e.target.value;
        s.captions.enabled = true; // choosing a look means showing it
      }, { reason: "style" });
    });

    const h = this.hook;
    h.enabled.addEventListener("change", () => this.change((s) => {
      s.hook.enabled = h.enabled.checked;
    }));
    h.text.addEventListener("input", () => {
      const text = h.text.value.replace(/[\u0000-\u001f\u007f]/g, " ");
      this.change((s) => {
        if (!s.hook.text.trim() && text.trim()) s.hook.enabled = true; // typing a hook means showing it
        s.hook.text = text;
      }, { key: "hook-text" });
      this.counter();
    });
    h.text.addEventListener("focus", () => this.showHook(true));
    h.text.addEventListener("blur", () => this.showHook(false));

    const l = this.logo;
    l.enabled.addEventListener("change", () => this.change((s) => {
      s.logo.enabled = l.enabled.checked;
    }));
    l.corners.addEventListener("change", (e) => {
      if (e.target.name !== "ed-logo-position") return;
      this.change((s) => {
        s.logo.position = e.target.value || null;
        s.logo.enabled = true;
      });
    });
    l.scale.addEventListener("input", () => {
      this.change((s) => {
        s.logo.scale = clamp(Number(l.scale.value) / 100, this.ctx.limits.logoMin, this.ctx.limits.logoMax);
      }, { key: "logo-scale" });
    });

    const m = this.memes;
    m.picker.addEventListener("click", (e) => {
      const tile = e.target.closest(".ed-pick");
      if (tile && !tile.disabled) this.addMeme(tile.dataset.id);
    });
    m.list.addEventListener("change", (e) => {
      const row = e.target.closest("[data-k]");
      if (!row) return;
      const k = Number(row.dataset.k);
      if (e.target.matches("[data-meme-sound]")) {
        this.change((s) => {
          s.memes[k].sound = e.target.checked;
        });
      } else if (e.target.matches("[data-meme-start], [data-meme-length]")) {
        const value = Number(e.target.value);
        if (!Number.isFinite(value)) {
          this.sync(this.store.state, true);
          return;
        }
        const field = e.target.matches("[data-meme-start]") ? "start_s" : "duration_s";
        const changed = this.change((s) => {
          s.memes[k] = fitMeme({ ...s.memes[k], [field]: value }, this.ctx);
        });
        if (!changed) this.sync(this.store.state, true); // put back a clamped value
        if (field === "start_s") this.onSeek(this.store.state.memes[k].start_s + 0.01);
      }
    });
    m.list.addEventListener("click", (e) => {
      const row = e.target.closest("[data-k]");
      if (!row) return;
      const k = Number(row.dataset.k);
      if (e.target.closest("[data-meme-remove]")) {
        this.change((s) => {
          s.memes.splice(k, 1);
        });
        this.onSelectMeme(null);
        const rows = m.list.querySelectorAll("[data-meme-remove]");
        (rows[Math.min(k, rows.length - 1)] || m.picker.querySelector(".ed-pick") || this.root).focus();
      } else if (e.target.closest("[data-meme-select]")) {
        this.onSelectMeme(k);
        const meme = this.store.state.memes[k];
        if (meme) this.onSeek(meme.start_s + 0.01);
      }
    });
    m.list.addEventListener("keydown", (e) => {
      // Enter in a number field commits it, like leaving the field.
      if (e.key === "Enter" && e.target.matches("input[type=number]")) e.target.blur();
    });

    const so = this.sound;
    so.sfx.addEventListener("change", () => this.change((s) => {
      s.sfx.enabled = so.sfx.checked;
    }));
    so.music.addEventListener("change", () => this.change((s) => {
      s.music.enabled = so.music.checked;
    }));
    so.volume.addEventListener("input", () => this.change((s) => {
      s.music.volume_db = Math.round(Number(so.volume.value));
    }, { key: "music-volume" }));
    so.broll.addEventListener("change", () => this.change((s) => {
      s.broll.enabled = so.broll.checked;
    }));
  }

  showHook(on) {
    if (!this.player) return;
    this.player.forceHook = on;
    this.player.paint();
  }

  counter() {
    const n = this.hook.text.value.length;
    const max = this.ctx ? this.ctx.limits.hookChars : 80;
    this.hook.count.textContent = `${n}/${max}`;
    this.hook.count.dataset.over = String(n > max);
  }

  addMeme(id) {
    const s = this.store.state;
    const lim = this.ctx.limits;
    if (s.memes.length >= lim.maxMemes) return;
    const length = lim.memeDefault;
    const t = clamp(this.getTime(), s.trim.start_s, Math.max(s.trim.start_s, s.trim.end_s - length));
    // Memes share one corner: a new one starts clear of the others (the engine refuses two within 0.5 s).
    const meme = fitMeme({ id, start_s: clearStart(s.memes, t, lim.memeMin), duration_s: length, sound: true }, this.ctx);
    this.change((x) => {
      x.memes.push(meme);
    });
    const k = this.store.state.memes.length - 1;
    this.onSelectMeme(k);
    this.onSeek(meme.start_s + 0.01);
  }

  /* ---- memes on the clip --------------------------------------------------------------------- */

  drawMemeList(state) {
    const { list, empty, count, picker, full } = this.memes;
    const memes = state.memes;
    const lim = this.ctx.limits;
    while (this.rows.length > memes.length) this.rows.pop().row.remove();
    while (this.rows.length < memes.length) {
      const k = this.rows.length;
      const thumb = el("span", { class: "ed-mrow__thumb", "aria-hidden": "true" });
      const name = el("button", { class: "link-btn ed-mrow__name", type: "button", "data-meme-select": "", "data-track": "editor-meme-select" });
      const start = el("input", { class: "input ed-num mono", type: "number", step: "0.1", min: "0", inputmode: "decimal", "data-meme-start": "" });
      const length = el("input", { class: "input ed-num mono", type: "number", step: "0.1", min: String(lim.memeMin), max: String(lim.memeMax), inputmode: "decimal", "data-meme-length": "" });
      const sound = el("input", { type: "checkbox", "data-meme-sound": "" });
      const remove = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-meme-remove": "", "data-track": "editor-meme-remove", text: "Remove" });
      const note = el("p", { class: "ed-mrow__note small", hidden: true });
      const row = el("li", { class: "ed-mrow", "data-k": k },
        thumb,
        el("div", { class: "ed-mrow__main" }, name,
          el("div", { class: "ed-mrow__fields" },
            el("label", { class: "ed-mini" }, el("span", { text: "Starts at (s)" }), start),
            el("label", { class: "ed-mini" }, el("span", { text: "Shows for (s)" }), length),
            el("label", { class: "ed-mini ed-mini--check" }, sound, el("span", { text: "Sound" }))), note),
        remove);
      list.append(row);
      this.rows.push({ row, thumb, name, start, length, sound, remove, note });
    }
    const spans = memeSpans(memes, lim.memeMin);
    memes.forEach((m, k) => {
      const r = this.rows[k];
      const why = m.gone ? "Its words are cut from the clip. It comes back with them."
        : spans[k].clash ? "Starts too close to another meme: keep them at least half a second apart."
        : spans[k].cut ? `Shows until ${stamp(spans[k].end)}, where the next meme starts.` : "";
      r.note.hidden = !why;
      if (r.note.textContent !== why) r.note.textContent = why;
      r.row.dataset.clash = String(spans[k].clash);
      r.row.dataset.gone = String(Boolean(m.gone));
      const label = this.labels.get(m.id) || "Meme";
      if (r.thumb.dataset.id !== m.id) {
        r.thumb.dataset.id = m.id;
        r.thumb.textContent = "";
        const found = this.available.find((a) => a.id === m.id) || {};
        r.thumb.append(memeVisual(found.url || "", label, "ed-mrow__img", found.mediaType));
      }
      if (r.name.textContent !== label) r.name.textContent = label;
      r.name.setAttribute("aria-label", `${label}: select it and jump to ${stamp(m.start_s)}`);
      r.remove.setAttribute("aria-label", `Remove ${label} at ${stamp(m.start_s)}`);
      r.start.max = String(Math.max(0, this.ctx.duration - m.duration_s).toFixed(1));
      r.start.setAttribute("aria-label", `${label} starts at, in seconds`);
      r.length.setAttribute("aria-label", `${label} shows for, in seconds`);
      if (document.activeElement !== r.start) r.start.value = m.start_s.toFixed(1);
      if (document.activeElement !== r.length) r.length.value = m.duration_s.toFixed(1);
      r.sound.checked = m.sound;
      r.row.dataset.selected = String(k === this.selected);
    });
    empty.hidden = memes.length > 0;
    count.textContent = memes.length ? `${memes.length} of ${lim.maxMemes}` : "";
    const isFull = memes.length >= lim.maxMemes;
    picker.querySelectorAll(".ed-pick").forEach((tile) => {
      tile.disabled = isFull;
    });
    full.hidden = !isFull;
    full.textContent = isFull ? `A clip can have up to ${lim.maxMemes} memes. Remove one to add another.` : "";
  }

  select(k) {
    this.selected = k;
    this.rows.forEach((r, n) => {
      r.row.dataset.selected = String(n === k);
    });
  }

  /* ---- state into controls ------------------------------------------------------------------- */

  sync(state, force = false) {
    const lim = this.ctx.limits;
    const c = this.captions;
    c.enabled.checked = state.captions.enabled;
    c.styles.dataset.off = String(!state.captions.enabled);
    c.styles.querySelectorAll("input[name=ed-caption-style]").forEach((radio) => {
      radio.checked = radio.value === state.captions.style;
    });
    const picked = c.styles.querySelector("input[name=ed-caption-style]:checked");
    c.styleName.textContent = picked ? picked.dataset.blurb || "" : "";

    const h = this.hook;
    h.enabled.checked = state.hook.enabled;
    if (document.activeElement !== h.text && h.text.value !== state.hook.text) h.text.value = state.hook.text;
    this.counter();

    const l = this.logo;
    const avail = Boolean(this.ctx.logoAvailable);
    l.enabled.disabled = !avail;
    l.enabled.checked = avail && state.logo.enabled;
    const logoOn = avail && state.logo.enabled;
    l.corners.disabled = !logoOn;
    l.scale.disabled = !logoOn;
    l.corners.querySelectorAll("input[name=ed-logo-position]").forEach((radio) => {
      radio.checked = (radio.value || null) === state.logo.position;
    });
    const scale = state.logo.scale === null ? lim.logoDefault : state.logo.scale;
    if (document.activeElement !== l.scale) l.scale.value = String(Math.round(scale * 100));
    l.out.textContent = state.logo.scale === null ? "Default size" : `${Math.round(scale * 100)}% of the width`;

    const so = this.sound;
    so.sfx.checked = state.sfx.enabled;
    so.music.checked = state.music.enabled;
    so.volume.disabled = !state.music.enabled;
    so.volumeField.dataset.off = String(!state.music.enabled);
    const db = state.music.volume_db === null ? lim.dbDefault : state.music.volume_db;
    if (document.activeElement !== so.volume) so.volume.value = String(db);
    so.volumeOut.textContent = state.music.volume_db === null ? "The clip’s level" : `${db} dB`;
    so.broll.checked = state.broll.enabled;

    this.drawMemeList(state);
  }

  /** The playhead moved: where a new meme would go. */
  setTime(t) {
    if (!this.ctx) return;
    const at = `New memes go in at ${stamp(t)}`;
    if (at !== this.atText) {
      this.atText = at;
      this.memes.at.textContent = at;
      this.memes.picker.querySelectorAll(".ed-pick").forEach((tile) => {
        tile.setAttribute("aria-label", `Add ${this.labels.get(tile.dataset.id) || "meme"} at ${stamp(t)}`);
      });
    }
  }
}
