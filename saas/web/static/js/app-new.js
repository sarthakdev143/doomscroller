// /app/new: a link (estimated), a file (uploaded in parts with real progress: a 000-100 counter, a frame drawing
// itself around the drop area, bytes, speed and time left; pause, resume, and picking up after a reload), or several
// links at once (each estimated, then sent as its own job, one after another, stopping at the first the account
// can't start). Then the options, the cost, POST /api/jobs.
// How many Shorts has no cap: a number, or "As many as possible" (clips: "auto"). The cost is a range: a job starts at
// what one Short needs (the video's length, for one of three minutes or more) and sets each further Short's cost aside
// as it is made, so the page shows from-to and how many Shorts the balance pays for.
// Or "Long highlights": one 16:9 video with chapters from the link, the file or the several links together, at one
// exact price (the minutes of video sent).
import { ApiError, api, busy, clock, el, messageFor, minutes, plural } from "./api.js";
import { balanceParts, me } from "./app-shell.js";
import { createUpload, formatBytes, formatEta, formatRate } from "./chunked-upload.js";
import { csrfHeaders } from "./site.js";
import { sampleShorts } from "./app-deck.js";
import { frameOf, preview } from "./app-preview.js";

const form = document.querySelector("[data-new-form]");
const MB = 1024 * 1024;
let maxBytes = Number(form.dataset.maxUploadMb || 2048) * MB; // the server's cap; the plan's may be lower (below)
let maxSourceS = 0; // the plan's longest source, once the account loads
const $ = (sel) => form.querySelector(sel);
const MAX_BATCH = 10;

const state = {
  mode: "link",
  source: null,
  batch: [],
  account: null,
  brand: { logo: null, memes: [] },
  upload: null, // the file going up (chunked-upload.js), while it is
  uploadId: null,
  frame: "", // a frame of the chosen file (data URL), handed to the job page, which has no picture for an upload
};

/* ---- the preview --------------------------------------------------------------------------------- */

// div: the language options carry data-preview too, and now come first in the page
const look = preview(document.querySelector("div[data-preview]"));
let ownPicture = false;
sampleShorts().then((items) => {
  const pick = items[2] || items[0];
  if (pick && !ownPicture) look.set({ src: pick.poster, sample: true });
});

/** The caption-style picker follows the language: its samples are drawn in Devanagari for a language written in it
 *  (each option's data-preview, from app/clipper/languages.py). */
function syncCaptionStyles(lang) {
  form.querySelectorAll("[data-capstyle-img]").forEach((img) => {
    const want = `/static/media/caption-styles/${img.dataset.capstyleImg}-${lang}-still.webp`;
    if (!img.getAttribute("src").startsWith(want)) img.src = want;
  });
  const chosen = form.querySelector('input[name="caption_style"]:checked');
  const blurb = form.querySelector("[data-capstyle-blurb]");
  if (chosen && blurb) blurb.textContent = chosen.dataset.blurb || "";
  return chosen;
}

function syncPreview() {
  const f = form.elements;
  const lang = f.language.selectedOptions?.[0]?.dataset.preview === "hi" ? "hi" : "en";
  const chosen = syncCaptionStyles(lang);
  look.set({ layout: f.layout.value, captions: f.captions.checked, memes: f.memes.checked, clips: clipsValue(),
    logo: state.brand.logo && f.logo.checked ? state.brand.logo.url : "",
    captionStyle: chosen ? chosen.value : "bold", lang,
    captionLabel: chosen ? chosen.closest("label")?.textContent.trim() : "" });
}
form.addEventListener("change", syncPreview);
form.elements.clips.addEventListener("input", syncPreview);

/* ---- how many Shorts: a number, or as many as the video holds ------------------------------------------------ */

const countBox = $("[data-count]");

function isAuto() {
  return form.elements.clips_mode.value === "auto";
}

/** The number typed, as a whole number of at least 1 (the field may be mid-edit). */
function typedCount() {
  const n = Math.floor(Number(form.elements.clips.value));
  return Number.isFinite(n) && n >= 1 ? n : 1;
}

/** What the job is sent: a number, or "auto". */
function clipsValue() {
  return isAuto() ? "auto" : typedCount();
}

function syncCount() {
  const auto = isAuto();
  countBox.dataset.off = String(auto);
  form.elements.clips.disabled = auto;
  countBox.querySelectorAll("[data-count-step]").forEach((b) => {
    b.disabled = auto;
  });
}

countBox.querySelectorAll("[data-count-step]").forEach((button) => {
  button.addEventListener("click", () => {
    form.elements.clips.value = String(Math.max(1, typedCount() + Number(button.dataset.countStep)));
    form.elements.clips.dispatchEvent(new Event("input", { bubbles: true }));
  });
});
form.elements.clips.addEventListener("change", () => {
  form.elements.clips.value = String(typedCount());
  optionsChanged();
});
form.querySelectorAll('input[name="clips_mode"]').forEach((radio) => radio.addEventListener("change", () => {
  syncCount();
  syncPreview();
  optionsChanged();
}));

/* ---- Shorts or long highlights (docs/saas/highlights.md) ---------------------------------------- */

function isHighlights() {
  return form.elements.output.value === "highlights";
}

/** The page says what it makes: the options shown, the hints, and what several links do. */
function syncOutput() {
  const mode = isHighlights() ? "highlights" : "shorts";
  form.querySelectorAll("[data-for-output]").forEach((box) => {
    box.hidden = box.dataset.forOutput !== mode;
  });
  form.querySelectorAll("[data-output-hint], [data-batch-hint]").forEach((hint) => {
    hint.textContent = hint.dataset[mode];
  });
  $("[data-options-title]").textContent = mode === "highlights" ? "The highlights" : "The Shorts";
  $("[data-sum-clips-label]").textContent = mode === "highlights" ? "Highlights" : "Shorts";
  $("[data-sum-formats-row]").hidden = mode === "highlights";
  syncCaptionLanguages(); // the chips sit with the Shorts options; their summary line follows them
  optionsChanged();
}

form.querySelectorAll('input[name="output"], input[name="minutes"]').forEach((radio) => {
  radio.addEventListener("change", syncOutput);
});

/** One highlights video from the checked links (or the one link or file): its exact price, as service.highlights_quote
 *  works it (the minutes of video sent, rounded up), and the least video the chosen length needs. */
function highlightsPrice(items) {
  const ready = items.filter((b) => b && !b.error && !b.sent && b.duration_s);
  const total = ready.reduce((n, b) => n + Number(b.duration_s || 0), 0);
  const ratio = Math.max(1, Number(ready[0]?.quote?.multiplier || 0));
  const wanted = Number(form.elements.minutes.value);
  return { ready, total, credits: Math.max(1, Math.ceil(total / 60)), wanted, need: ratio * wanted * 60 };
}

/** The summary for a highlights job: one exact price, who pays it, and whether the videos are long enough. */
function summariseHighlights(items, shortBox, note, submit) {
  const account = state.account;
  const price = highlightsPrice(items);
  $("[data-sum-clips]").textContent = `One video, up to ${price.wanted} min`;
  $("[data-submit-label]").textContent = "Make the highlights";
  $("[data-sum-length]").textContent = price.ready.length ? clock(price.total) : "–";
  if (!price.ready.length) {
    setCost("–");
    note.textContent = state.mode === "upload" ? "Upload a file to see the cost." : "Check the links to see the cost.";
    submit.disabled = true;
    return;
  }
  const free = account?.free || { minutes: 0, shorts: 0 };
  const balance = Number(account?.balance || 0);
  const funding = free.minutes >= price.credits && free.shorts >= 1 ? "free" : balance >= price.credits ? "credits" : null;
  setCost(funding === "free" ? "Free" : minutes(price.credits));
  note.textContent = funding === "free"
    ? `Uses ${plural(price.credits, "free minute", "free minutes")} and one free Short. It carries a small watermark until you buy minutes or a plan.`
    : "Exactly this: a highlights video costs the minutes of video you send. A job that fails costs nothing.";
  const blocked = blockedReason(account);
  if (blocked) {
    shortBox.textContent = blocked;
  } else if (price.total < price.need) {
    shortBox.textContent = `Highlights of ${price.wanted} minutes need at least ${Math.round(price.need / 60)} minutes of video. Pick a shorter cut or add links.`;
  } else if (account && !funding) {
    shortBox.append(`You need ${minutes(price.credits - balance)} more. `,
      el("a", { href: "/app/billing", "data-track": "new-highlights-buy-minutes", text: "Buy minutes" }));
  }
  shortBox.hidden = !shortBox.textContent;
  submit.disabled = !shortBox.hidden;
}

/* ---- options ---------------------------------------------------------------------------------- */

function options() {
  const f = form.elements;
  if (isHighlights()) return { output: "highlights", minutes: Number(f.minutes.value) };
  const out = {
    clips: clipsValue(),
    max_clip_seconds: Number(f.max_clip_seconds.value),
    language: f.language.value,
    layout: f.layout.value,
    captions: f.captions.checked,
    caption_style: f.caption_style.value,
    broll: f.broll.checked,
    memes: f.memes.checked,
    sfx: f.sfx.checked,
    music: f.music.checked,
  };
  out.logo = Boolean(state.brand.logo) && f.logo.checked;
  out.custom_memes = state.brand.memes.length > 0 && f.custom_memes.checked;
  const prompt = f.prompt.value.replace(/\s+/g, " ").trim();
  if (prompt) out.prompt = prompt;
  out.aspect = chosenFormats();
  const langs = chosenCaptionLanguages();
  if (langs.length) out.caption_languages = langs;
  return out;
}

/* ---- caption languages ------------------------------------------------------------------------- */

const langBox = form.querySelector("[data-caption-langs]");

/** The extra caption languages ticked (never the language picked for the speech: that is the Short itself). */
function chosenCaptionLanguages() {
  return [...langBox.querySelectorAll("input:checked:not(:disabled)")].map((input) => input.value);
}

/** At most data-max ticked; the speech's own language is not offered. */
function syncCaptionLanguages() {
  const spoken = form.elements.language.value;
  const full = chosenCaptionLanguages().length >= Number(langBox.dataset.max);
  langBox.querySelectorAll("input").forEach((input) => {
    if (input.value === spoken) input.checked = false;
    input.disabled = input.value === spoken || (full && !input.checked);
  });
  const names = [...langBox.querySelectorAll("input:checked")].map((input) => input.nextElementSibling.textContent);
  const row = form.querySelector("[data-sum-langs-row]");
  row.hidden = !names.length || isHighlights(); // a highlights video has no captions to translate
  row.querySelector("[data-sum-langs]").textContent = names.join(" · ");
}
langBox.addEventListener("change", syncCaptionLanguages);
form.elements.language.addEventListener("change", syncCaptionLanguages);

/* ---- prompt and formats ------------------------------------------------------------------------ */

/** The formats ticked, in the order shown (the first is each clip's own); never none. */
function chosenFormats() {
  const picked = [...form.querySelectorAll('input[name="aspect"]:checked')].map((input) => input.value);
  return picked.length ? picked : ["9:16"];
}

form.querySelectorAll('input[name="aspect"]').forEach((input) => {
  input.addEventListener("change", () => {
    if (!form.querySelector('input[name="aspect"]:checked')) input.checked = true; // one format at least
    const sum = form.querySelector("[data-sum-formats]");
    if (sum) sum.textContent = chosenFormats().join(" · ");
  });
});

form.querySelectorAll("[data-prompt-ideas] button").forEach((chip) => {
  chip.addEventListener("click", () => {
    form.elements.prompt.value = chip.textContent.trim();
    form.elements.prompt.focus();
  });
});

/** A range's filled share, for the hairline it draws. */
function paintRange(input) {
  const min = Number(input.min);
  const max = Number(input.max);
  const pct = max > min ? ((Number(input.value) - min) / (max - min)) * 100 : 0;
  input.style.setProperty("--fill", `${pct}%`);
}

/** charge_for, from the numbers a quote carries (its source term and multiplier): max(source minutes, N x
 *  ceil(finished minutes)). Moving an option re-prices without another estimate request. */
function charge(q, finishedS) {
  const n = Number(q.multiplier || 0);
  const fin = n > 0 && finishedS > 0 ? n * Math.ceil(finishedS / 60) : 0;
  return Math.max(Number(q.credits_source), fin);
}

/** The price range of `item` (a checked link or upload) with the options as they are now, as service.job_quote
 *  works it: {low: what it needs to start, high: every Short it may make at its longest, want: how many it may make}.
 *  Null when the item carries no quote to work from. */
function priceOf(item, clips = clipsValue(), len = Number(form.elements.max_clip_seconds.value)) {
  const q = item?.quote;
  const d = Number(item?.duration_s || 0);
  if (!q || q.credits_source === undefined || q.credits_source === null || q.multiplier === undefined || !d) return null;
  const ceiling = Math.max(1, Math.floor(d / Number(q.seconds_per_short_guard || 30)));
  const want = clips === "auto" ? ceiling : Math.max(1, Math.min(Number(clips), ceiling));
  return { low: charge(q, Math.min(len, Math.max(1, d))), high: charge(q, want * len), want, len, d, q };
}

/** How many Shorts at their longest (the chosen length, or the whole video if shorter) `budget` minutes pay for,
 *  at most `limit`: service.shorts_covered. */
function covered(price, budget, limit) {
  if (!price.q) return limit; // nothing to re-price from: the server's own estimate stands
  const longest = Math.min(price.len, Math.max(1, price.d));
  let k = 0;
  while (k < limit && charge(price.q, (k + 1) * longest) <= budget) k += 1;
  return k;
}

/** ledger.reserve's order, as service.funding_for works it: the free meters when they cover the whole job, else paid
 *  credits when they cover its start, else the free meters when they cover its start (the job stops where they run
 *  out). -> {funding: "free" | "credits" | null, covers: Shorts that pays for}. */
function fundingOf(price, account, free = account?.free || { minutes: 0, shorts: 0 }) {
  const balance = Number(account?.balance || 0);
  if (free.minutes >= price.high && free.shorts >= price.want) return { funding: "free", covers: price.want, whole: true };
  if (balance >= price.low) return { funding: "credits", covers: covered(price, balance, price.want) };
  if (free.minutes >= price.low && free.shorts >= 1) {
    return { funding: "free", covers: covered(price, free.minutes, Math.min(price.want, free.shorts)) };
  }
  return { funding: null, covers: 0 };
}

function rangeText(price) {
  if (!price) return "–";
  return price.high > price.low ? `${minutes(price.low)} to ${minutes(price.high)}` : minutes(price.low);
}

function quoteOf(res) {
  return { credits_source: res.credits_source, multiplier: res.multiplier,
    seconds_per_short_guard: res.seconds_per_short_guard };
}

function sourceFacts(item) {
  const price = priceOf(item);
  return `${clock(item.duration_s)} long · ${price ? `from ${plural(price.low, "minute", "minutes")}` : plural(item.credits, "minute", "minutes")}`;
}

function optionsChanged() {
  if (state.source) $("[data-source-facts]").textContent = sourceFacts(state.source);
  if (state.batch.length) drawBatch();
  summarise();
}

form.elements.clips.addEventListener("input", () => {
  optionsChanged();
});
form.elements.max_clip_seconds.addEventListener("input", () => {
  form.querySelector('[data-out="max_clip_seconds"]').textContent = `${form.elements.max_clip_seconds.value} s`;
  paintRange(form.elements.max_clip_seconds);
  optionsChanged();
});
paintRange(form.elements.max_clip_seconds);

/* ---- which source --------------------------------------------------------------------------------- */

function syncMode() {
  const tab = form.querySelector('[data-source-tab][aria-selected="true"]');
  const mode = tab ? tab.dataset.sourceTab : "link";
  if (mode === state.mode) return;
  state.mode = mode;
  sourceError("");
  const wanted = state.mode === "link" ? "url" : "upload";
  $("[data-source-result]").hidden = state.mode === "batch" || !state.source || state.source.kind !== wanted;
  summarise();
}

// site.js selects a tab on click and on the arrow keys (which move focus to it), so follow both.
form.querySelectorAll("[data-source-tab]").forEach((tab) => {
  tab.addEventListener("click", () => window.setTimeout(syncMode));
  tab.addEventListener("focus", () => window.setTimeout(syncMode));
});

function sourceError(message) {
  $("[data-source-error]").textContent = message || "";
}

function showSource({ title, duration_s, thumbnail }) {
  const box = $("[data-source-result]");
  const thumb = $("[data-source-thumb]");
  thumb.textContent = "";
  if (thumbnail && /^https:\/\//.test(thumbnail)) {
    ownPicture = true;
    look.set({ src: thumbnail, remote: true });
  }
  if (thumbnail) {
    const img = el("img", { src: thumbnail, alt: "", loading: "lazy", referrerpolicy: "no-referrer" });
    img.addEventListener("error", () => img.replaceWith(el("div", { class: "thumb-fallback", text: "No preview" })));
    thumb.append(img);
  } else {
    thumb.append(el("div", { class: "thumb-fallback", text: clock(duration_s) }));
  }
  $("[data-source-title]").textContent = title || "Untitled video";
  if (state.source) $("[data-source-facts]").textContent = sourceFacts(state.source);
  box.hidden = false;
}

/* ---- one link --------------------------------------------------------------------------------------- */

const LINK = /^https?:\/\/\S+\.\S+/;

async function estimateOne(url) {
  const o = options();
  return api("/api/jobs/estimate", { method: "POST", body: { url, clips: o.clips, max_clip_seconds: o.max_clip_seconds } });
}

function takeAccount(res) {
  if (!state.account) return;
  state.account.balance = res.balance ?? state.account.balance;
  if (res.free) state.account.free = res.free;
}

async function estimate(button, { quiet = false } = {}) {
  const url = (state.source?.kind === "url" && quiet ? state.source.url : form.elements.url.value.trim());
  if (!LINK.test(url)) {
    sourceError("Paste the full link, starting with https://");
    form.elements.url.focus();
    return;
  }
  if (!quiet) sourceError("");
  await busy(button, async () => {
    try {
      const res = await estimateOne(url);
      if (res.ok === false && res.reason === "insufficient_credits" && res.duration_s) {
        // The video is fine; the account can't start it. Keep it and its quote, so the options re-price it and the
        // summary says what is missing.
        state.source = { kind: "url", url, credits: res.credits, duration_s: res.duration_s, quote: quoteOf(res) };
        takeAccount(res);
        showSource(res);
      } else if (res.ok === false) {
        state.source = null;
        $("[data-source-result]").hidden = true;
        sourceError(res.message || "We can’t use that link. Try another, or upload the file.");
      } else {
        state.source = { kind: "url", url, credits: res.credits, duration_s: res.duration_s, funding: res.funding,
          quote: quoteOf(res) };
        takeAccount(res);
        showSource(res);
      }
    } catch (err) {
      sourceError(err.message);
    }
    summarise();
  });
}

$("[data-estimate]").addEventListener("click", (e) => estimate(e.currentTarget));
form.elements.url.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    estimate($("[data-estimate]"));
  }
});
form.elements.url.addEventListener("input", () => {  // an edited link is no longer the one that was checked
  if (state.source?.kind === "url" && state.source.url !== form.elements.url.value.trim()) {
    state.source = null;
    $("[data-source-result]").hidden = true;
    summarise();
  }
});
form.elements.urls.addEventListener("input", () => {  // the batch's checked items came from the old text
  if (state.batch.length) {
    state.batch = [];
    drawBatch();
    summarise();
  }
});

/* ---- a file: sent in parts (chunked-upload.js), so a file of several GB goes up through the edge ---------- */

const drop = $("[data-dropzone]");
const digits = [...$("[data-upload-digits]").children];
const progressBox = $("[data-upload-progress]");
const pauseButton = $("[data-upload-pause]");
const UPLOADS = "/api/uploads/sessions";
const LIVE = ["starting", "checking", "uploading", "completing"];
const NOTES = { paused: "Paused.", stalled: "Connection lost. Trying again shortly.", checking: "Picking up where it stopped." };
let stallTimer = 0;

/** One part, by XHR: fetch can't report upload progress. Errors carry what chunked-upload.js's classify() reads.
 *  A part that moves no byte for two minutes (a connection that went quiet without failing) is dropped and retried. */
function putPart(path, blob, headers, onProgress, signal) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    let last = Date.now();
    let quiet = false;
    const watch = window.setInterval(() => {
      if (Date.now() - last > 120000) {
        quiet = true;
        xhr.abort();
      }
    }, 10000);
    xhr.addEventListener("loadend", () => window.clearInterval(watch));
    xhr.open("PUT", path);
    xhr.setRequestHeader("Accept", "application/json");
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    Object.entries({ ...csrfHeaders(), ...headers }).forEach(([k, v]) => xhr.setRequestHeader(k, v));
    xhr.upload.addEventListener("progress", (e) => {
      last = Date.now();
      onProgress(e.loaded);
    });
    xhr.addEventListener("load", () => {
      let data = null;
      try {
        data = JSON.parse(xhr.responseText || "null");
      } catch (_) {
        data = null;
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(data || {});
        return;
      }
      const err = new ApiError(xhr.status, (data && data.error) || `http_${xhr.status}`,
        (data && data.message) || messageFor(xhr.status), data);
      err.retryAfter = Number(xhr.getResponseHeader("Retry-After")) || 0;
      reject(err);
    });
    xhr.addEventListener("error", () => reject(new ApiError(0, "network", messageFor(0))));
    xhr.addEventListener("abort", () => reject(quiet ? new ApiError(0, "network", messageFor(0))
      : new ApiError(0, "aborted", "Upload cancelled.")));
    if (signal) signal.addEventListener("abort", () => xhr.abort(), { once: true });
    xhr.send(blob);
  });
}

const transport = { json: (method, path, body) => api(path, { method, body }), put: putPart };

/** The browser's reading of a file's length, so a video the plan can't take is refused before it is sent. */
function durationOf(file) {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const v = document.createElement("video");
    v.preload = "metadata";
    v.muted = true;
    let done = false;
    const finish = (d) => {
      if (done) return;
      done = true;
      URL.revokeObjectURL(url);
      v.removeAttribute("src");
      v.load();
      resolve(Number.isFinite(d) && d > 0 ? d : 0);
    };
    v.addEventListener("loadedmetadata", () => finish(v.duration));
    v.addEventListener("error", () => finish(0));
    window.setTimeout(() => finish(0), 3000);
    v.src = url;
  });
}

function paint(snap) {
  const pct = Math.max(0, Math.min(100, Math.floor(snap.progress * 100)));
  String(pct).padStart(3, "0").split("").forEach((d, i) => {
    digits[i].textContent = d;
  });
  drop.style.setProperty("--p", String(snap.progress));
  drop.dataset.phase = snap.phase;
  progressBox.setAttribute("aria-valuenow", String(pct));
  $("[data-upload-pct]").textContent = snap.phase === "completing" ? "checking the file" : `${pct}%`;
  const line = [`${formatBytes(snap.sent)} of ${formatBytes(snap.total)}`];
  if (snap.phase === "uploading") line.push(formatRate(snap.rate), formatEta(snap.eta));
  $("[data-upload-stats]").textContent = line.filter(Boolean).join(" · ");
  $("[data-upload-note]").textContent = NOTES[snap.phase] || snap.note || "";
  const held = snap.phase === "paused" || snap.phase === "stalled";
  pauseButton.textContent = held ? "Resume" : "Pause";
  pauseButton.hidden = !held && !["starting", "checking", "uploading"].includes(snap.phase);
  // Stalled (the connection, or the studio, is away): try again every 30 s, and at once when the browser is back online.
  window.clearTimeout(stallTimer);
  if (snap.phase === "stalled") stallTimer = window.setTimeout(() => state.upload?.resume(), 30000);
}

async function sendFile(file) {
  sourceError("");
  if (!file || state.upload) return;
  if (file.type && !file.type.startsWith("video/")) {
    sourceError("That isn’t a video file.");
    return;
  }
  if (file.size > maxBytes) {
    sourceError(`That file is larger than ${sizeText(maxBytes)} on your plan. For a longer video, paste its link.`);
    return;
  }
  const seconds = await durationOf(file);
  if (seconds && maxSourceS && seconds > maxSourceS) {
    sourceError(`That video runs ${clock(seconds)}. Your plan takes up to ${Math.round(maxSourceS / 60)} minutes.`);
    return;
  }
  state.frame = "";
  frameOf(file).then((data) => {
    if (!data) return;
    state.frame = data;
    ownPicture = true;
    look.set({ src: data });
  });
  $("[data-upload-name]").textContent = file.name;
  $("[data-upload-resume]").hidden = true;
  progressBox.hidden = false;
  drop.dataset.state = "uploading";
  const job = createUpload({ file, transport, base: UPLOADS, durationS: seconds, onChange: paint });
  state.upload = job;
  paint(job.snapshot());
  try {
    const res = await job.start();
    if (state.uploadId) api(`/api/uploads/${encodeURIComponent(state.uploadId)}`, { method: "DELETE" }).catch(() => {});
    state.uploadId = res.upload_id;
    state.source = { kind: "upload", upload_id: res.upload_id, credits: res.credits, duration_s: res.duration_s,
      quote: res.quote ? quoteOf(res.quote) : null };
    showSource({ title: file.name, duration_s: res.duration_s });
  } catch (err) {
    if (err && err.code !== "aborted") sourceError(err.message || messageFor(500));
  } finally {
    window.clearTimeout(stallTimer);
    state.upload = null;
    progressBox.hidden = true;
    drop.dataset.state = "";
    drop.dataset.phase = "";
    drop.style.setProperty("--p", "0");
    summarise();
    findUnfinished();
  }
}

/** An upload a reload or a lost connection left half sent: name it, so choosing the file again finishes it. */
async function findUnfinished() {
  const box = $("[data-upload-resume]");
  let sessions = [];
  try {
    sessions = (await api(UPLOADS)).sessions || [];
  } catch (_) {
    sessions = [];
  }
  const left = sessions.find((s) => s.state === "open" && s.received_bytes > 0);
  box.hidden = !left || Boolean(state.upload);
  if (!left) return;
  box.dataset.session = left.upload_session_id;
  const pct = Math.floor((left.received_bytes / left.size_bytes) * 100);
  $("[data-upload-resume-text]").textContent = `${left.name} stopped at ${pct}%. Add it again to finish.`;
}

const fileInput = $("[data-file-input]");
fileInput.addEventListener("change", () => {
  const file = fileInput.files[0];
  fileInput.value = ""; // choosing the same file again (to resume it) must fire change
  sendFile(file);
});
["dragenter", "dragover"].forEach((name) => drop.addEventListener(name, (e) => {
  e.preventDefault();
  if (drop.dataset.state !== "uploading") drop.dataset.over = "true";
}));
["dragleave", "drop"].forEach((name) => drop.addEventListener(name, (e) => {
  e.preventDefault();
  drop.dataset.over = "false";
}));
drop.addEventListener("drop", (e) => {
  if (drop.dataset.state !== "uploading") sendFile(e.dataTransfer?.files?.[0]);
});
$("[data-upload-cancel]").addEventListener("click", () => state.upload?.cancel());
pauseButton.addEventListener("click", () => {
  const phase = state.upload?.snapshot().phase;
  if (phase === "paused" || phase === "stalled") state.upload.resume();
  else state.upload?.pause();
});
$("[data-upload-discard]").addEventListener("click", async () => {
  const id = $("[data-upload-resume]").dataset.session;
  if (id) await api(`${UPLOADS}/${encodeURIComponent(id)}`, { method: "DELETE" }).catch(() => {});
  findUnfinished();
});
window.addEventListener("online", () => {
  if (state.upload?.snapshot().phase === "stalled") state.upload.resume();
});
window.addEventListener("beforeunload", (e) => {
  if (state.upload && LIVE.includes(state.upload.snapshot().phase)) {
    e.preventDefault();
    e.returnValue = "";
  }
});
findUnfinished();

/* ---- several links ------------------------------------------------------------------------------------ */

function batchLinks() {
  const seen = new Set();
  return form.elements.urls.value.split(/\s+/).map((s) => s.trim()).filter((s) => {
    if (!s || seen.has(s)) return false;
    seen.add(s);
    return true;
  });
}

/** Fund each ready link in order as the jobs will (fundingOf, with the free meters and paid balance each earlier
 *  job would use). A free-funded job holds only its start (ledger.reserve: price.low minutes and 1 Short).
 *  Marks item.funding and item.price; returns {low, high}: what the paid jobs need to start, and the most they cost. */
function planBatch() {
  const account = state.account;
  const free = { ...(account?.free || { minutes: 0, shorts: 0 }) };
  let balance = Number(account?.balance || 0);
  const total = { low: 0, high: 0 };
  state.batch.forEach((b) => {
    if (b.error || b.sent || b.credits === undefined) return;
    b.price = priceOf(b) || { low: b.credits, high: b.credits, want: 1 };
    const fund = account ? fundingOf(b.price, { ...account, balance }, free) : { funding: "credits" };
    b.funding = fund.funding;
    if (fund.funding === "free") {
      free.minutes -= b.price.low;
      free.shorts -= 1;
    } else {
      if (account && fund.funding === "credits") balance -= b.price.low;
      total.low += b.price.low;
      total.high += b.price.high;
    }
  });
  return total;
}

function drawBatch() {
  const list = $("[data-batch-list]");
  list.textContent = "";
  planBatch();
  state.batch.forEach((item, i) => {
    let cost = "…";
    if (item.sent) cost = "Sent";
    else if (item.error) cost = "Can’t use";
    else if (item.credits !== undefined && isHighlights()) cost = clock(item.duration_s); // one price for them all
    else if (item.credits !== undefined) cost = item.funding === "free" ? "Free" : `from ${minutes(item.price?.low ?? item.credits)}`;
    const li = el("li", { "data-state": item.sent ? "sent" : item.error ? "error" : "ok" },
      el("span", { class: "batch__n", text: String(i + 1) }),
      el("span", { class: "batch__title", text: item.error || item.title || item.url }),
      el("span", { class: "batch__cost", text: cost }),
      el("span", { class: "batch__url", text: item.duration_s ? `${clock(item.duration_s)} · ${item.url}` : item.url }));
    if (item.job_id) {
      li.querySelector(".batch__cost").replaceChildren(el("a", { href: `/app/jobs/${encodeURIComponent(item.job_id)}`, "data-track": "new-batch-job", text: "Open" }));
    }
    list.append(li);
  });
  list.hidden = !state.batch.length;
}

async function checkBatch(button, { quiet = false } = {}) {
  const links = batchLinks();
  if (!quiet) sourceError("");
  if (!links.length) {
    sourceError("Paste at least one link, one per line.");
    return;
  }
  if (links.length > MAX_BATCH) {
    sourceError(`Up to ${MAX_BATCH} links at a time. The first ${MAX_BATCH} are checked.`);
  }
  state.batch = links.slice(0, MAX_BATCH).map((url) => ({ url }));
  drawBatch();
  await busy(button, async () => {
    for (const item of state.batch) {
      if (!LINK.test(item.url)) {
        item.error = "Not a full link (it should start with https://)";
        drawBatch();
        continue;
      }
      try {
        const res = await estimateOne(item.url);
        if (res.ok === false) item.error = res.message || "We can’t use that link.";
        else Object.assign(item, { title: res.title, duration_s: res.duration_s, credits: res.credits, funding: res.funding,
          quote: quoteOf(res) });
        takeAccount(res);
      } catch (err) {
        item.error = err.message;
      }
      drawBatch();
    }
  });
  summarise();
}

$("[data-batch-check]").addEventListener("click", (e) => checkBatch(e.currentTarget));

/* ---- brand kit -------------------------------------------------------------------------------------- */

api("/api/brand").then((brand) => {
  state.brand = { logo: brand.logo, memes: brand.memes || [] };
  if (!brand.logo && !state.brand.memes.length) {
    $("[data-brand-none]").hidden = false;
    return;
  }
  $("[data-brand-has]").hidden = false;
  const img = $("[data-brand-logo]");
  if (brand.logo) {
    img.src = brand.logo.url;
    $("[data-brand-logo-name]").textContent = brand.logo.name || "Your logo";
  } else {
    img.hidden = true;
    form.elements.logo.closest(".switch").hidden = true;
  }
  if (state.brand.memes.length) {
    $("[data-brand-memes-count]").textContent = plural(state.brand.memes.length, "meme", "memes");
  } else {
    $("[data-brand-memes-row]").hidden = true;
  }
  syncPreview();
}).catch(() => {
  $("[data-brand-none]").hidden = false;
});

/* ---- cost and submit -------------------------------------------------------------------------------- */

function blockedReason(account) {
  if (account && !account.email_verified) return "Confirm your email first, then you can start.";
  if (account && account.billing_hold) return "New jobs are paused on this account. Contact support.";
  return "";
}

function setCost(text) {
  const out = $("[data-sum-cost]");
  out.textContent = text;
  out.dataset.empty = String(text === "–");
}

function summarise() {
  const clips = clipsValue();
  const auto = clips === "auto";
  const submit = $("[data-submit]");
  const shortBox = $("[data-sum-short]");
  const note = $("[data-sum-note]");
  const account = state.account;
  shortBox.hidden = true;
  shortBox.textContent = "";
  // One balance statement everywhere (app-shell.js balanceParts): a free account reads "10 free Shorts", not "0 min".
  if (account) $("[data-sum-balance]").textContent = balanceParts(account).short;

  if (isHighlights()) {
    const wanted = state.mode === "upload" ? "upload" : "url";
    const items = state.mode === "batch" ? state.batch
      : [state.source && state.source.kind === wanted ? state.source : null];
    summariseHighlights(items, shortBox, note, submit);
    return;
  }

  if (state.mode === "batch") {
    const ready = state.batch.filter((b) => !b.error && !b.sent && b.credits !== undefined);
    const paid = planBatch();
    const freeCount = ready.filter((b) => b.funding === "free").length;
    const length = ready.reduce((n, b) => n + (b.duration_s || 0), 0);
    const each = auto ? "As many as each holds" : String(clips);
    $("[data-sum-clips]").textContent = ready.length && !auto ? `${clips} × ${ready.length}` : each;
    $("[data-sum-length]").textContent = ready.length ? clock(length) : "–";
    setCost(!ready.length ? "–" : paid.low ? rangeText(paid) : "Free");
    if (ready.length && account && paid.low > account.balance) {
      shortBox.append(`${freeCount ? `${plural(freeCount, "job is", "jobs are")} free; the rest need` : "These need"} `
        + `${minutes(paid.low - account.balance)} more than you have to start. Links go in order until one can’t start; the rest stay here. `,
      el("a", { href: "/app/billing", "data-track": "new-batch-buy-minutes", text: "Buy minutes" }));
      shortBox.hidden = false;
    }
    $("[data-submit-label]").textContent = ready.length ? `Start ${plural(ready.length, "job", "jobs")}` : "Start the jobs";
    const cap = Number(account?.plan?.features?.concurrency || 1);
    note.textContent = ready.length
      ? `Sent one after another. Your plan runs ${plural(cap, "job", "jobs")} at a time; what doesn’t fit stays here to send later.`
      : "Check the links to see what they cost.";
    const blocked = blockedReason(account);
    if (blocked) {
      shortBox.textContent = blocked;
      shortBox.hidden = false;
    }
    submit.disabled = !ready.length || Boolean(blocked);
    return;
  }

  $("[data-sum-clips]").textContent = auto ? "As many as it holds" : String(clips);
  $("[data-submit-label]").textContent = auto ? "Make every Short it holds" : `Make ${plural(clips, "Short", "Shorts")}`;
  const source = state.source && state.source.kind === (state.mode === "upload" ? "upload" : "url") ? state.source : null;
  if (!source) {
    $("[data-sum-length]").textContent = "–";
    setCost("–");
    note.textContent = state.mode === "upload" ? "Upload a file to see the cost." : "Check a link to see the cost.";
    submit.disabled = true;
    return;
  }
  $("[data-sum-length]").textContent = clock(source.duration_s);
  const price = priceOf(source) || { low: source.credits, high: source.credits, want: 1, len: 60, d: 60, q: null };
  const fund = account ? fundingOf(price, account) : { funding: "credits", covers: price.want };
  // charge_for in words: finished minutes up to a third of the source term cost nothing more; past that, N each.
  const n = Number(price.q?.multiplier || 0);
  const included = n > 0 ? Math.floor(Number(price.q.credits_source) / n) : 0;
  let rule = "";
  if (n > 0) {
    rule = included >= 1
      ? `The first ${plural(included, "minute", "minutes")} of Shorts are included; each minute past that adds ${n}. `
      : `Each minute of Shorts costs ${n}. `;
  }
  if (fund.funding === "free") {
    setCost("Free");
    note.textContent = fund.whole
      ? `Uses up to ${plural(price.high, "free minute", "free minutes")} and ${plural(price.want, "free Short", "free Shorts")}. `
        + "Free Shorts carry a small watermark until you buy minutes or a plan."
      : `Your free tier pays for ${plural(fund.covers, "Short", "Shorts")} here, and the job stops there. `
        + "Free Shorts carry a small watermark until you buy minutes or a plan.";
  } else {
    setCost(rangeText(price));
    const covers = fund.funding && fund.covers < price.want
      ? `Your balance pays for ${plural(fund.covers, "Short", "Shorts")} at ${price.len} s; shorter ones cost less. `
      : "";
    note.textContent = `${rule}${covers}You pay for the Shorts you get; a job that fails costs nothing.`;
  }
  const blocked = blockedReason(account);
  if (blocked) {
    shortBox.textContent = blocked;
    shortBox.hidden = false;
  } else if (account && !fund.funding) {
    shortBox.append(`You need ${minutes(price.low - Number(account.balance || 0))} more to start. `,
      el("a", { href: "/app/billing", "data-track": "new-buy-minutes", text: "Buy minutes" }));
    shortBox.hidden = false;
  }
  submit.disabled = !shortBox.hidden;
}

function sizeText(bytes) {
  const gb = bytes / 1024 / MB;
  return gb >= 1 ? `${Math.round(gb * 10) / 10} GB` : `${Math.round(bytes / MB)} MB`;
}

me.then((account) => {
  state.account = account;
  // Uploads are capped per plan (saas/jobs/uploads.py): say the account's own limit, and check against it.
  const planMb = Number(account?.plan?.features?.max_upload_mb || 0);
  if (planMb > 0 && planMb * MB < maxBytes) maxBytes = planMb * MB;
  maxSourceS = Number(account?.plan?.features?.max_source_minutes || 0) * 60;
  const limit = $("[data-upload-limit]");
  if (limit && account) limit.textContent = `MP4, MOV, MKV or WebM, up to ${sizeText(maxBytes)} on your plan.`;
  summarise();
});

async function sendBatch(button) {
  const out = $("[data-submit-error]");
  const body = { options: options() };
  let sent = 0;
  await busy(button, async () => {
    for (const item of state.batch) {
      if (item.error || item.sent || item.credits === undefined) continue;
      try {
        const job = await api("/api/jobs", { method: "POST", body: { ...body, source_url: item.url } });
        item.sent = true;
        item.job_id = job.id;
        sent += 1;
        drawBatch();
      } catch (err) {
        const left = state.batch.filter((b) => !b.sent && !b.error).length;
        out.textContent = `${sent ? `Started ${plural(sent, "job", "jobs")}. ` : ""}${err.message} ${left ? `${plural(left, "link stays", "links stay")} here to send later.` : ""}`.trim();
        break;
      }
    }
  });
  // What was sent leaves the box; what wasn't stays for later.
  form.elements.urls.value = state.batch.filter((b) => !b.sent).map((b) => b.url).join("\n");
  if (sent && !out.textContent) location.assign("/app");
  summarise();
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const out = $("[data-submit-error]");
  out.textContent = "";
  const body = { options: options() };
  if (state.mode === "batch" && isHighlights()) {
    body.source_urls = highlightsPrice(state.batch).ready.map((b) => b.url); // several links, one video
  } else if (state.mode === "batch") {
    await sendBatch($("[data-submit]"));
    return;
  }
  const source = body.source_urls ? { kind: "links" } : state.source;
  if (!source) return;
  if (source.kind === "url") body.source_url = source.url;
  else if (source.kind === "upload") body.upload_id = source.upload_id;
  await busy($("[data-submit]"), async () => {
    try {
      const job = await api("/api/jobs", { method: "POST", body });
      if (source.kind === "upload" && state.frame) {
        try {
          sessionStorage.setItem(`ds:frame:${job.id}`, state.frame);
        } catch (_) {
          /* storage full or off: the job page shows the title instead */
        }
      }
      location.assign(`/app/jobs/${encodeURIComponent(job.id)}`);
    } catch (err) {
      out.textContent = err.message;
    }
  });
});

/* ---- arriving with a link (the dashboard's field) or for an upload ------------------------------------------ */

const params = new URLSearchParams(location.search);
if (location.hash === "#upload") {
  document.getElementById("tab-upload")?.click();
} else if (params.get("url")) {
  form.elements.url.value = params.get("url").slice(0, 2000);
  me.then(() => estimate($("[data-estimate]")));
}

syncCount();
syncPreview();
syncOutput(); // a reload may bring back "Long highlights" ticked
summarise();
