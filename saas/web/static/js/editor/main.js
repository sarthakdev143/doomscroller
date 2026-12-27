// /app/clips/{id}/edit: the clip editor.
//
// Captions are burned into the MP4 by libass, so the browser never exports video. The customer changes an
// edit spec, sees it previewed over the clean source the clip was cut from (the cut, the captions in their look,
// the hook, logo and memes), and "Render" asks the server to render every format of the clip again from the
// clip's saved source excerpt (app/clipper/editor.py). The new versions then replace the preview.
//
// API (docs/saas/CONTRACT.md, saas/jobs/editor.py):
//   GET  /api/clips/{id}/edit      {version, duration_s, spec, options, words, memes: {in_clip, available,
//                                   editable}, hook, logo: {available, url, in_clip, showing}, active_job_id,
//                                   limits, transcript, aspect, formats, caption_style, preview: {url, burned_in}}
//   POST /api/clips/{id}/render    {spec, formats?} -> 202 the re-render job, with `formats` (one job per format);
//                                   poll GET /api/jobs/{job_id} for each until final
//   GET  /api/clips/{id}/versions  {current, versions: [{version, current, created_at, spec, video_url}]}
//   GET  /api/clips/{id}           the clip (download_url is the newest version)
// Spec times are on the timeline of the spec's cut (the clip's own until the transcript is edited), whatever the
// trim. A stored spec lists only what differs from the first render ({} = as first made).
import { STATUS_LABEL, ago, api, busy, el, plural } from "../api.js";
import "../app-shell.js";
import { ambient } from "../app-media.js";
import { toast } from "../site.js";
import { FORMAT_LABEL } from "./frame.js";
import { Panels } from "./panels.js";
import { Player } from "./player.js";
import { Script } from "./script.js";
import { activeJob, failureText, followJob } from "./session.js";
import { KEYS, Store, clone, editedText, effective, memeSpans, modelOf, readLimits, same, toSpec } from "./state.js";
import { Timeline } from "./timeline.js";
import { readTranscript, toCut } from "./transcript.js";
import { finite, stamp } from "./util.js";

const root = document.querySelector("[data-editor]");
const clipId = root.dataset.clip;
const enc = encodeURIComponent(clipId);
const $ = (sel) => root.querySelector(sel);
const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

const ui = {
  undo: $("[data-undo]"),
  redo: $("[data-redo]"),
  render: $("[data-render]"),
  renderLabel: $("[data-render-label]"),
  download: $("[data-download]"),
  state: $("[data-edit-state]"),
  quota: $("[data-rerenders]"),
  progress: $("[data-render-progress]"),
  stage: $("[data-render-stage]"),
  pct: $("[data-render-pct]"),
  meter: $("[data-render-meter]"),
  bar: $("[data-render-bar]"),
  error: $("[data-ed-error]"),
  unavailable: $("[data-ed-unavailable]"),
  unavailableTitle: $("[data-ed-unavailable-title]"),
  unavailableText: $("[data-ed-unavailable-text]"),
  retry: $("[data-ed-retry]"),
  sourceNote: $("[data-ed-source-note]"),
  body: $("[data-ed-body]"),
  version: $("[data-version]"),
  compare: $("[data-compare]"),
  formats: $("[data-formats]"),
  languages: $("[data-languages]"),
  languageHint: $("[data-language-hint]"),
  play: $("[data-play]"),
  playLabel: $("[data-play-label]"),
  iconPlay: $("[data-icon-play]"),
  iconPause: $("[data-icon-pause]"),
  mute: $("[data-mute]"),
  iconSound: $("[data-icon-sound]"),
  iconMuted: $("[data-icon-muted]"),
  time: $("[data-time]"),
  length: $("[data-length]"),
  tabScript: $("#ed-tab-script"),
};

let ctx = null; // {duration, words, limits, logoAvailable, memesEditable, defaults, memes, transcript, style, model}
let base = null; // the state of the first render ({} spec)
let rendered = null; // the state the newest version was rendered with
let serverKeys = new Set();
let store = null;
let clip = null;
let edit = null; // readEdit() of GET /edit
let versions = [];
let view = "preview";
let rendering = false;
let selected = null;
let labels = new Map();
let formats = []; // every format of the clip: [{aspect, clip_id, version, in_step, last_failed, cost, ...}]
let aspect = "9:16"; // the format on screen
let lang = ""; // the caption language on screen: the speech's (formats[0]) or a translated version's
let model = null; // the cut on screen (transcript.js cutModel), null without a transcript
let modelKey = null;
let capKey = "";
let capWords = [];
let firstLength = 0;

const player = new Player($("[data-player]"), { onTime, onPlayState });
// the clip's own colours on the monitor behind it, as on the dashboard (app-media.js)
const glow = $("[data-ed-glow]") ? ambient($("[data-ed-glow]")) : null;
glow?.follow(player.video);
let timeline = null;
let panels = null;
let script = null;

/* ---- reading the server ----------------------------------------------------------------------- */

function readWords(raw) {
  // The manifest's caption words; `start`/`end` and `start_s`/`end_s` both occur.
  return (Array.isArray(raw) ? raw : [])
    .filter(isObj)
    .map((w) => ({ i: w.i, text: w.text, start_s: Number(w.start_s ?? w.start), end_s: Number(w.end_s ?? w.end) }))
    .filter((w) => Number.isInteger(w.i) && typeof w.text === "string" && w.text && Number.isFinite(w.start_s) &&
      Number.isFinite(w.end_s))
    .map((w) => ({ ...w, end_s: Math.max(w.start_s, w.end_s) }))
    .sort((a, b) => a.start_s - b.start_s);
}

const memeLabel = (m) => String(m.label || m.title || "Meme").replace(/\.(gif|png|jpe?g|webp|mp4|mov|webm)$/i, "")
  .replace(/[-_]+/g, " ").trim().slice(0, 40) || "Meme";

function readFormats(raw, opened) {
  const list = (Array.isArray(raw) ? raw : []).filter((f) => isObj(f) && typeof f.clip_id === "string" && f.clip_id)
    .map((f) => ({
      aspect: typeof f.aspect === "string" ? f.aspect : "9:16",
      language: typeof f.language === "string" ? f.language : "",
      languageName: typeof f.language_name === "string" ? f.language_name : "",
      clip_id: f.clip_id,
      version: finite(f.version, 1),
      video_url: f.video_url || `/api/clips/${encodeURIComponent(f.clip_id)}/video`,
      download_url: f.download_url || `/api/clips/${encodeURIComponent(f.clip_id)}/download`,
      active: typeof f.active_job_id === "string" && f.active_job_id ? f.active_job_id : null,
      inStep: f.in_step !== false,
      failed: Boolean(f.last_failed),
      cost: finite(f.cost, 0),
    }));
  return list.length ? list : [{ aspect: opened, language: "", languageName: "", clip_id: clipId, version: 1,
    video_url: "", download_url: "", active: null, inStep: true, failed: false, cost: 0 }];
}

/** GET /edit in one shape, whichever fields the server sends. */
function readEdit(raw) {
  const memes = isObj(raw.memes) ? raw.memes : {};
  const available = (Array.isArray(memes.available) ? memes.available : Array.isArray(raw.memes_available) ? raw.memes_available : [])
    .filter((m) => isObj(m) && typeof m.id === "string" && m.id)
    .map((m) => ({ id: m.id, label: memeLabel(m), url: m.thumb_url || m.url || "", mediaType: m.media_type || "",
      custom: m.provider === "custom" || m.kind === "custom" }));
  const inClip = Array.isArray(memes.in_clip) ? memes.in_clip : Array.isArray(raw.memes) ? raw.memes : null;
  const logo = isObj(raw.logo) ? raw.logo : {};
  const logoAvailable = typeof logo.available === "boolean" ? logo.available : Boolean(raw.logo_available);
  // What the first render had: its hook, its options (captions, sfx, music, broll) and whether it had a logo.
  const defaults = { ...(isObj(raw.defaults) ? raw.defaults : {}) };
  if (typeof raw.hook === "string" && !defaults.hook) defaults.hook = { enabled: Boolean(raw.hook.trim()), text: raw.hook };
  const options = isObj(raw.options) ? raw.options : {};
  for (const key of ["captions", "sfx", "music", "broll"]) {
    if (typeof options[key] === "boolean" && !defaults[key]) defaults[key] = { enabled: options[key] };
  }
  if (typeof logo.in_clip === "boolean" && !defaults.logo) defaults.logo = { enabled: logo.in_clip };
  const words = readWords(raw.words);
  // The engine only places memes on clips cut from speech (they have an edit plan): `memes.editable`. Should
  // a server not say, a clip is locked only when it surely has no speech: captions were on, yet it has no
  // caption words and no memes.
  const flag = typeof memes.editable === "boolean" ? memes.editable
    : typeof raw.memes_editable === "boolean" ? raw.memes_editable : null;
  const memesEditable = flag ?? (words.length > 0 || (inClip || []).length > 0 || options.captions === false);
  const opened = typeof raw.aspect === "string" ? raw.aspect : "9:16";
  const preview = isObj(raw.preview) ? raw.preview : {};
  return {
    spec: isObj(raw.spec) ? raw.spec : {},
    words,
    memesEditable,
    available,
    inClip,
    defaults,
    logoAvailable,
    logoInClip: typeof logo.in_clip === "boolean" ? logo.in_clip : null,
    logoShowing: typeof logo.showing === "boolean" ? logo.showing : null,
    activeJobId: activeJob(raw),
    logoUrl: "url" in logo ? logo.url || "" : raw.logo_url || (logoAvailable ? "/api/brand/logo/file" : ""),
    duration: finite(raw.duration_s, null),
    limits: raw.limits,
    transcript: readTranscript(raw.transcript),
    aspect: opened,
    formats: readFormats(raw.formats, opened),
    captionStyle: typeof raw.caption_style === "string" ? raw.caption_style : options.caption_style || "bold",
    language: String(raw.language || ""),
    captionPreview: raw.caption_preview === "hi" ? "hi" : "en",
    layout: raw.layout === "fill" ? "fill" : "framed",
    sourceUrl: preview.url === null ? "" : typeof preview.url === "string" ? preview.url : raw.preview_url || "",
    cutaways: Array.isArray(preview.broll) ? preview.broll.filter(isObj)
      .map((c) => ({ at: finite(c.at, NaN), seconds: finite(c.seconds, 0), url: typeof c.url === "string" ? c.url : "" })) : [],
    burnedIn: Boolean(preview.burned_in),
  };
}

function adoptServer(data) {
  edit = data;
  ctx.limits = readLimits(data.limits);
  serverKeys = new Set(Object.keys(data.spec).filter((k) => KEYS.includes(k)));
  rendered = effective(data.spec, ctx);
  // The server says outright whether the newest version shows a logo; trust it over our reading of the spec.
  if (typeof data.logoShowing === "boolean") rendered.logo.enabled = data.logoShowing && ctx.logoAvailable;
  formats = data.formats;
}

/* ---- the spec --------------------------------------------------------------------------------- */

// A key the customer has changed is always sent, even when it lands back on the first render's value, so
// "as first made" can never swallow a choice they made.
let touched = new Set();
let lastState = null;
const specOf = (state) => toSpec(state, { base, serverKeys: new Set([...serverKeys, ...touched]), ctx });
const isDirty = () => Boolean(store) && !same(specOf(store.state), specOf(rendered));

/** The cut runs past what the clip may (its own limit) or under the shortest a clip may be. */
function outOfBounds() {
  if (!model || !ctx.transcript) return "";
  if (model.seconds < ctx.limits.minClip) return "short";
  if (model.seconds > ctx.transcript.max + ctx.limits.cutTolerance) return "long";
  return "";
}

/* ---- the cut ---------------------------------------------------------------------------------- */

/** The cut changed (or the page loaded): lay the timeline, length and transcript out for it. */
function adoptCut(state) {
  const key = state.cut ? JSON.stringify(state.cut.keep) : "";
  if (key === modelKey) return false;
  modelKey = key;
  model = modelOf(state, ctx);
  ctx.model = model;
  ctx.duration = model ? model.length : firstLength;
  ctx.words = model ? model.words : edit.words;
  timeline.setup(ctx, joins());
  ui.length.textContent = stamp(ctx.duration);
  return true;
}

/** Where the cut joins what is left after words were cut from between them (cut time). */
function joins() {
  if (!model) return [];
  const keep = model.keep;
  const out = [];
  for (let k = 1; k < keep.length; k += 1) {
    const w = model.words.find((x) => x.w === keep[k][0]);
    if (w) out.push(w.start_s);
  }
  return out;
}

/** The cut's words with the customer's spelling fixes: what the preview captions show. */
function captionWords(state) {
  if (!model) return [];
  const key = `${modelKey}|${JSON.stringify(state.captions.edits)}`;
  if (key !== capKey) {
    capKey = key;
    capWords = model.words.map((w) => ({ ...w, text: editedText(state, w) ?? w.text }));
  }
  return capWords;
}

/* ---- formats ---------------------------------------------------------------------------------- */

/** The formats in the caption language on screen; the clip's own language is the first format's. */
const inLanguage = () => formats.filter((f) => f.language === lang);
const formatOf = (a = aspect) => inLanguage().find((f) => f.aspect === a) || inLanguage()[0] || formats[0];
const translated = (f) => f.language !== formats[0].language;
/** A format as the page names it: "1:1", or "Spanish 1:1" for a translated version. */
const formatName = (f) => (translated(f) ? `${f.languageName || f.language} ${f.aspect}` : f.aspect);

function drawLanguages() {
  const box = ui.languages;
  const names = new Map(formats.map((f) => [f.language, f.languageName || f.language || "Original"]));
  box.hidden = names.size < 2;
  if (box.hidden) return;
  if (!box.querySelector("input")) {
    names.forEach((name, code) => {
      const input = el("input", { type: "radio", name: "ed-language", value: code });
      box.append(el("label", { class: "ed-format", lang: code || null, "data-track": "editor-language" }, input,
        el("span", { text: name })));
    });
  }
  box.querySelectorAll("input").forEach((input) => { input.checked = input.value === lang; });
  const hint = ui.languageHint;
  hint.hidden = !translated(formatOf());
  // The live preview draws the speech's own captions; a translated version's lines render with the edit.
  if (!hint.hidden) hint.textContent = `The preview shows the ${formats[0].languageName || "original"} captions; the ${formatOf().languageName} lines are drawn when the edit renders.`;
}

async function showLanguage(next) {
  if (!formats.some((f) => f.language === next)) return;
  lang = next;
  if (!inLanguage().some((f) => f.aspect === aspect)) {
    aspect = inLanguage()[0].aspect;
    root.dataset.aspect = aspect;
    player.setFormat(aspect, { layout: edit.layout, burnedIn: edit.burnedIn });
  }
  drawLanguages();
  drawFormats();
  versions = await loadVersions(formatOf().clip_id);
  fillVersions();
  await showView(translated(formatOf()) || view !== "preview" ? latest().n : "preview");
}

function drawFormats() {
  const box = ui.formats;
  box.hidden = inLanguage().length < 2;
  if (box.hidden) return;
  const have = new Set(inLanguage().map((f) => f.aspect));
  box.querySelectorAll("[data-format]").forEach((label) => {
    const input = label.querySelector("input");
    label.hidden = !have.has(input.value);
    input.checked = input.value === aspect;
    const f = formatOf(input.value);
    label.dataset.behind = String(Boolean(f && f.aspect === input.value && !f.inStep));
  });
}

async function showFormat(next) {
  if (!inLanguage().some((f) => f.aspect === next)) return;
  aspect = next;
  root.dataset.aspect = next;
  player.setFormat(next, { layout: edit.layout, burnedIn: edit.burnedIn });
  drawFormats();
  versions = await loadVersions(formatOf().clip_id);
  fillVersions();
  await showView(view === "preview" ? "preview" : latest().n);
}

/* ---- versions --------------------------------------------------------------------------------- */

function readVersions(raw, id) {
  const list = Array.isArray(raw) ? raw : isObj(raw) && Array.isArray(raw.versions) ? raw.versions : [];
  return list
    .map((v) => {
      if (!isObj(v)) return null;
      const n = finite(v.version ?? v.n, null);
      if (!Number.isInteger(n) || n < 1) return null;
      return {
        n,
        video_url: v.video_url || `/api/clips/${encodeURIComponent(id)}/versions/${n}/video`,
        download_url: v.download_url || "",
        spec: isObj(v.spec) ? v.spec : null,
        created_at: v.created_at || null,
        current: Boolean(v.current),
      };
    })
    .filter(Boolean)
    .sort((a, b) => a.n - b.n);
}

async function loadVersions(id = clipId) {
  try {
    const list = readVersions(await api(`/api/clips/${encodeURIComponent(id)}/versions`), id);
    if (list.length) return list;
  } catch (_) {
    /* no list: the clip itself is the one version we know of */
  }
  const f = formatOf();
  const n = f && Number.isInteger(f.version) && f.version > 0 ? f.version : 1;
  return [{ n, video_url: f && f.video_url ? f.video_url : clip.video_url, download_url: "", spec: null,
    created_at: clip.created_at, current: true }];
}

const latest = () => versions.find((v) => v.current) || versions[versions.length - 1];

function versionOffset(v) {
  if (v.spec) return effective(v.spec, ctx).trim.start_s;
  return v === latest() ? rendered.trim.start_s : 0;
}

/** A download link for a version. The newest goes through the clip's download (an attachment, named);
 *  ?v= keeps a browser from handing back the file it cached before the last render. */
function downloadUrl(v) {
  if (v.download_url) return v.download_url;
  const f = formatOf();
  return v === latest() ? `${f.download_url || clip.download_url}?v=${v.n}` : v.video_url;
}

/**
 * What the preview plays without the clean excerpt (a bundle that lost it): the first render, which covers the
 * whole timeline and shows the clip as first made, else the newest version, which may be trimmed.
 */
function fallbackSource() {
  const first = versions.find((v) => v.n === 1);
  // The first render's pixels have a logo only when the server says so (`logo.in_clip`).
  const firstBurned = edit.logoInClip === true ? base : { ...base, logo: { enabled: false, position: null, scale: null } };
  if (first) return { url: first.video_url, offset: 0, burned: firstBurned };
  const top = latest();
  return { url: top.video_url || clip.video_url, offset: rendered.trim.start_s, burned: rendered };
}

function fillVersions() {
  const select = ui.version;
  select.textContent = "";
  select.append(new Option("Preview of your edits", "preview"));
  const top = latest();
  [...versions].reverse().forEach((v) => {
    const tags = [v === top ? "latest" : "", v.n === 1 ? "original" : ""].filter(Boolean).join(", ");
    const when = v.created_at ? ` · ${ago(v.created_at)}` : "";
    select.append(new Option(`Version ${v.n}${tags ? ` (${tags})` : ""}${when}`, String(v.n)));
  });
  select.disabled = false;
  select.value = String(view);
}

async function showView(next, { at = null } = {}) {
  view = next;
  ui.version.value = String(next);
  if (next === "preview") {
    const src = player.clean ? { url: "", offset: 0, burned: null } : fallbackSource();
    await player.load({ ...src, mode: "preview", label: "Preview", poster: clip.thumbnail_url || "", at });
  } else {
    const v = versions.find((x) => x.n === next) || latest();
    await player.load({ url: v.video_url, offset: versionOffset(v), mode: "version", label: `Version ${v.n}`, at });
  }
  chrome();
}

/* ---- the page chrome -------------------------------------------------------------------------- */

const behind = () => formats.filter((f) => !f.inStep);

function quotaText() {
  const { freeRerendersLeft: left, creditCost, saveCost } = ctx.limits;
  if (saveCost !== null && saveCost > 0) return `This render uses ${saveCost} min of your balance`;
  if (left === null) return "";
  if (left > 0) return `${plural(left, "free re-render", "free re-renders")} left`;
  return creditCost > 0 ? `Each render now uses ${creditCost} min of your balance` : "No free re-renders left";
}

function renderLabel(dirty) {
  if (rendering) return "Rendering…";
  if (!dirty && behind().length) {
    return `Render ${behind().map(formatName).join(", ")}${behind().some((f) => f.failed) ? " again" : ""}`;
  }
  return formats.length > 1 ? `Render ${formats.length} formats` : "Render changes";
}

function chrome() {
  if (!store) return;
  const dirty = isDirty();
  const clash = memeSpans(store.state.memes, ctx.limits.memeMin).some((s) => s.clash);
  const bounds = outOfBounds();
  ui.undo.disabled = !store.canUndo;
  ui.redo.disabled = !store.canRedo;
  ui.render.disabled = rendering || (!dirty && !behind().length) || clash || Boolean(bounds);
  ui.renderLabel.textContent = renderLabel(dirty);
  root.dataset.dirty = String(dirty);
  ui.state.textContent = rendering
    ? "Rendering your changes"
    : clash
      ? "Two memes start too close together: move one to render"
      : bounds === "short"
        ? `A clip keeps at least ${ctx.limits.minClip} seconds`
        : bounds === "long"
          ? `This clip can run up to ${stamp(ctx.transcript.max)}`
          : dirty
            ? "Unsaved changes: render to apply them"
            : behind().length
              ? behind().some((f) => f.failed)
                ? `${behind().map(formatName).join(", ")} didn’t render`
                : `${behind().map(formatName).join(", ")} ${behind().length > 1 ? "are" : "is"} from an earlier edit`
              : versions.length > 1 ? "All changes rendered" : "No changes yet";
  ui.quota.textContent = quotaText();

  const top = latest();
  const shown = view === "preview" ? top : versions.find((v) => v.n === view) || top;
  ui.download.href = downloadUrl(shown);
  const tag = formats.length > 1 ? `-${aspect.replace(":", "x")}${translated(formatOf()) ? `-${lang}` : ""}` : "";
  ui.download.setAttribute("download", `clip-${clipId}${tag}-v${shown.n}.mp4`);
  ui.download.textContent = versions.length > 1 ? `Download v${shown.n}` : "Download";

  const older = versions.filter((v) => v.n < top.n);
  ui.compare.hidden = older.length === 0;
  if (older.length) {
    const onOld = view !== "preview" && view !== top.n;
    ui.compare.textContent = onOld ? "Latest version" : "Previous version";
    ui.compare.dataset.target = String(onOld ? top.n : older[older.length - 1].n);
  }
  drawFormats();
}

function onTime(t) {
  const text = stamp(t);
  if (ui.time.textContent !== text) ui.time.textContent = text;
  timeline?.setTime(t, player.playing);
  panels?.setTime(t);
  if (view === "preview") script?.setTime(t, model, player.playing);
}

function onPlayState(playing) {
  ui.iconPlay.hidden = playing;
  ui.iconPause.hidden = !playing;
  ui.playLabel.textContent = playing ? "Pause" : "Play";
}

function selectMeme(k) {
  selected = k;
  timeline.select(k);
  panels.select(k);
  player.select(k);
}

function onChange(state, reason) {
  if (lastState && reason !== "load") KEYS.forEach((k) => { if (!same(lastState[k], state[k])) touched.add(k); });
  lastState = clone(state);
  if (selected !== null && selected >= state.memes.length) selectMeme(null);
  adoptCut(state);
  timeline.update(state, labels);
  panels.sync(state);
  script?.sync(state, model);
  player.setState(state, ctx, model, captionWords(state));
  if (view !== "preview" && reason !== "load") showView("preview");
  chrome();
}

function showError(message) {
  ui.error.textContent = message;
  ui.error.hidden = !message;
}

function unavailable(err) {
  ui.body.hidden = true;
  ui.render.disabled = true;
  ui.download.hidden = err.status === 404;
  ui.sourceNote.hidden = true;
  ui.state.textContent = "";
  ui.retry.hidden = err.status === 404 || err.status === 409; // nothing a retry can fix
  ui.unavailable.hidden = false;
  ui.unavailableTitle.textContent = err.status === 404 ? "This clip isn’t here." : "This clip can’t be edited.";
  ui.unavailableText.textContent = err.status === 404
    ? "It may have been deleted, or it belongs to another account."
    : err.message || "Try again in a minute.";
  ui.unavailableTitle.focus();
}

/* ---- loading ---------------------------------------------------------------------------------- */

async function load() {
  const retrying = !ui.unavailable.hidden;
  ui.state.textContent = "Loading the clip…";
  let raw;
  try {
    [raw, clip] = await Promise.all([api(`/api/clips/${enc}/edit`), api(`/api/clips/${enc}`)]);
  } catch (err) {
    unavailable(err);
    return;
  }
  edit = readEdit(raw);
  const duration = edit.duration ?? finite(clip.duration_s, 0);
  if (!(duration > 0)) {
    unavailable({ status: 409, message: "This clip has no length to edit." });
    return;
  }
  ui.unavailable.hidden = true;
  ui.body.hidden = false;
  ui.sourceNote.hidden = Boolean(edit.sourceUrl);
  firstLength = duration;
  ctx = {
    duration,
    words: edit.words,
    limits: readLimits(edit.limits),
    logoAvailable: edit.logoAvailable,
    memesEditable: edit.memesEditable,
    defaults: edit.defaults,
    memes: edit.inClip,
    transcript: edit.transcript,
    style: edit.captionStyle,
    language: edit.language,
    timed: edit.transcript ? edit.transcript.timed : edit.words.length > 0,
    model: null,
  };
  base = effective({}, ctx);
  adoptServer(edit);
  store = new Store(rendered);
  aspect = edit.aspect;
  lang = (formats.find((f) => f.clip_id === clipId) || formats[0]).language;
  root.dataset.aspect = aspect;
  root.dataset.transcript = String(Boolean(edit.transcript));
  versions = await loadVersions(formatOf().clip_id);
  drawLanguages();

  labels = new Map(edit.available.map((m) => [m.id, m.label]));
  player.setThumbs(edit.available);
  player.setLogoUrl(edit.logoUrl);
  player.setSource(edit.sourceUrl);
  player.setCutaways(edit.cutaways);
  player.setFormat(aspect, { layout: edit.layout, burnedIn: edit.burnedIn });
  if (player.clean) glow?.follow(player.srcs[0]);

  timeline = new Timeline($("[data-timeline]"), {
    store,
    onSeek: (t) => player.seek(t),
    onSelectMeme: selectMeme,
    onSelectWord: (w) => {
      if (script) script.focusWord(w);
    },
  });
  panels = new Panels(root.querySelector(".ed-inspector"), {
    store,
    player,
    onSeek: (t) => player.seek(t),
    onSelectMeme: selectMeme,
    getTime: () => player.time,
  });
  if (edit.transcript) {
    script = new Script($("[data-script-panel]"), {
      store,
      getCtx: () => ctx,
      onSeek: (t) => player.seek(t),
      onPlay: () => player.toggle(),
      getTime: () => player.time,
    });
    script.setup(edit.transcript);
  } else {
    // Nothing to edit by text (a clip cut on movement): the transcript tab goes, the words on screen open first.
    selectTab("text");
    ui.tabScript.remove();
    $("#ed-panel-script")?.remove();
  }
  adoptCut(store.state);
  panels.setup(ctx, edit.available, labels);
  store.subscribe(onChange);
  onChange(store.state, "load");
  fillVersions();
  ui.play.disabled = false;
  if (retrying) ui.play.focus(); // the Retry button just disappeared; land focus in the editor
  await showView("preview", { at: rendered.trim.start_s });
  // Renders started before this page loaded (another tab, or before a reload): follow them here.
  const running = formats.filter((f) => f.active).map((f) => f.active);
  if (running.length) watchRender(Promise.resolve({ formats: running.map((id) => ({ job_id: id })) }), null);
  else if (edit.activeJobId) watchRender(Promise.resolve({ id: edit.activeJobId }), null);
}

function selectTab(name) {
  const tab = $(`#ed-tab-${name}`);
  if (!tab) return;
  tab.click();
}

/* ---- rendering -------------------------------------------------------------------------------- */

function progress(jobs) {
  const list = [...jobs.values()];
  const share = list.reduce((n, job) => n + Math.min(1, Math.max(0, Number(job.status === "done" ? 1 : job.progress) || 0)), 0) /
    Math.max(1, list.length);
  const pct = Math.round(share * 100);
  const live = list.find((job) => !["done", "failed", "canceled"].includes(job.status)) || list[0] || {};
  const label = live.status === "queued" ? "Waiting for a free renderer"
    : STATUS_LABEL[live.stage] || STATUS_LABEL[live.status] || "Rendering";
  const done = list.filter((job) => job.status === "done").length;
  ui.stage.textContent = list.length > 1 ? `${label} · ${done} of ${list.length} formats` : label;
  ui.pct.textContent = `${pct}%`;
  ui.bar.style.width = `${pct}%`;
  ui.meter.setAttribute("aria-valuenow", String(pct));
}

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function render() {
  if (rendering) return;
  const dirty = isDirty();
  if (!dirty && !behind().length) return;
  // Unchanged, but a format failed last time: render just those again, from the edit the others have.
  const spec = dirty ? specOf(store.state) : specOf(rendered);
  const body = dirty ? { spec } : { spec, formats: behind().map((f) => f.aspect) };
  await watchRender(api(`/api/clips/${enc}/render`, { method: "POST", body }), { state: clone(dirty ? store.state : rendered), spec });
}

/**
 * Show the renders' progress until every one ends, then adopt the new versions. `started` resolves to POST
 * /render's answer (its `formats`: one job per format), or the active jobs after a reload; `mine` is what this
 * page sent, or null for renders started elsewhere.
 */
async function watchRender(started, mine) {
  rendering = true;
  showError("");
  ui.progress.hidden = false;
  ui.render.setAttribute("aria-busy", "true");
  const jobs = new Map();
  progress(jobs);
  chrome();
  try {
    const job = await started;
    const ids = Array.isArray(job.formats) && job.formats.length
      ? job.formats.map((f) => f.job_id).filter(Boolean) : [job.id || job.job_id].filter(Boolean);
    if (!ids.length) throw new Error("The server didn’t start a render. Try again.");
    ids.forEach((id) => jobs.set(id, { status: "queued", progress: 0 }));
    progress(jobs);
    const finals = await Promise.all(ids.map((id) => followJob(id, {
      getJob: (x) => api(`/api/jobs/${encodeURIComponent(x)}`),
      wait,
      onProgress: (x) => {
        jobs.set(id, x);
        progress(jobs);
      },
      hidden: () => document.hidden,
    }).catch((err) => ({ status: "failed", error: { message: err && err.message ? err.message : "" } }))));
    const failed = finals.filter((x) => failureText(x));
    if (failed.length === finals.length) throw new Error(failureText(failed[0]));
    await adoptRender(mine);
    if (failed.length) {
      const which = behind().map(formatName).join(", ");
      showError(`${which ? `${which} didn’t render. ` : ""}${failureText(failed[0])}`);
    }
  } catch (err) {
    showError(err && err.message ? err.message : "The render didn’t finish. Try again.");
  } finally {
    rendering = false;
    ui.progress.hidden = true;
    ui.render.removeAttribute("aria-busy");
    chrome();
  }
}

/** Renders finished: the new versions become what "unsaved" is measured against, and the one on screen plays. */
async function adoptRender(mine) {
  const [fresh, freshClip] = await Promise.all([
    api(`/api/clips/${enc}/edit`).catch(() => null),
    api(`/api/clips/${enc}`).catch(() => clip),
  ]);
  clip = freshClip;
  if (fresh) {
    adoptServer(readEdit(fresh));
  } else if (mine) {
    serverKeys = new Set(Object.keys(mine.spec));
    rendered = mine.state;
  }
  // A render this page didn't send (resumed after a reload): if nothing was edited meanwhile, the editor
  // starts from the new version; otherwise the customer's edits stay and are measured against it.
  if (!mine && fresh && store.pristine) {
    touched = new Set();
    lastState = null;
    store.reset(rendered);
  }
  versions = await loadVersions(formatOf().clip_id);
  fillVersions();
  const top = latest();
  await showView(top.n, { at: 0 });
  const many = formats.length > 1 ? ` in ${plural(formats.length, "format", "formats")}` : "";
  toast(`Version ${top.n} is ready${many} and playing. Choose “Preview of your edits” to keep editing.`, "info", 5000);
}

/* ---- wiring ----------------------------------------------------------------------------------- */

ui.undo.addEventListener("click", () => store?.undo());
ui.redo.addEventListener("click", () => store?.redo());
ui.retry.addEventListener("click", () => busy(ui.retry, () => load()));
ui.render.addEventListener("click", render);
ui.play.addEventListener("click", () => player.toggle());
ui.mute.addEventListener("click", () => {
  const muted = !player.muted;
  player.setMuted(muted);
  ui.mute.setAttribute("aria-pressed", String(muted));
  ui.iconSound.hidden = muted;
  ui.iconMuted.hidden = !muted;
});
ui.version.addEventListener("change", () => {
  showView(ui.version.value === "preview" ? "preview" : Number(ui.version.value));
});
ui.compare.addEventListener("click", () => {
  const target = Number(ui.compare.dataset.target);
  if (Number.isInteger(target)) showView(target);
});
ui.formats.addEventListener("change", (e) => {
  if (e.target.name === "ed-format") showFormat(e.target.value);
});
ui.languages.addEventListener("change", (e) => {
  if (e.target.name === "ed-language") showLanguage(e.target.value);
});

const TYPING = "input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=button]), textarea, select, [contenteditable]";

document.addEventListener("keydown", (e) => {
  if (!store) return;
  const target = e.target instanceof Element ? e.target : document.body;
  const typing = Boolean(target.closest(TYPING));
  const mod = e.ctrlKey || e.metaKey;
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  if (mod && !e.altKey && (key === "z" || key === "y")) {
    if (typing) return; // a text field keeps its own undo
    e.preventDefault();
    if (key === "y" || e.shiftKey) store.redo();
    else store.undo();
    return;
  }
  if (mod || e.altKey || typing || document.querySelector("dialog[open]")) return;
  if (target.closest(".ed-tok")) return; // the transcript's own keys (script.js)
  const onControl = Boolean(target.closest("button, a, summary, [role=slider], [role=tab], input"));
  if ((key === " " && !onControl) || key === "k") {
    e.preventDefault();
    player.toggle();
  } else if (key === "j") {
    player.nudge(-1);
  } else if (key === "l") {
    player.nudge(1);
  } else if (key === "t" && script) {
    // To the transcript, on the word being said.
    e.preventDefault();
    selectTab("script");
    const t = player.time;
    const at = model ? model.words.find((w) => w.end_s > t) : null;
    script.focusWord(at ? at.w : ctx.transcript.cut[0][0]);
  } else if (key === "f" && inLanguage().length > 1) {
    const mine = inLanguage();
    const n = mine.findIndex((f) => f.aspect === aspect);
    showFormat(mine[(n + 1) % mine.length].aspect);
  }
});

// Coming back through the back/forward cache: put the edit state back into every control.
window.addEventListener("pageshow", (e) => {
  if (e.persisted && store) {
    panels.sync(store.state, true);
    script?.sync(store.state, model, true);
  }
});

window.addEventListener("beforeunload", (e) => {
  if (rendering || isDirty()) {
    e.preventDefault();
    e.returnValue = "";
  }
});

// Exposed for the page's own checks (scripts/app_preview/capture.py drives the editor through it).
root.editor = {
  get time() { return player.time; },
  get source() { return player.screen.currentTime; },
  get rate() { return player.screen.playbackRate; },
  get model() { return model; },
  seek: (t) => player.seek(t),
  play: () => player.play(),
  pause: () => player.pause(),
  toCut,
};

load();
