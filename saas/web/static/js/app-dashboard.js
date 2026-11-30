// /app: one line that says what the account has, beside a deck of Shorts (its latest three, or on a new account
// the three this product cut from a MrBeast video) whose front one plays and lights the page; then what is being
// cut right now, more Shorts, and every job with its source's picture.
import { ago, api, clock, el, minutes, plural, statusBadge } from "./api.js";
import { balanceText, freeGrant, freeLeft, me } from "./app-shell.js";
import { deck, sampleShorts } from "./app-deck.js";
import { reel } from "./app-reel.js";
import { followView } from "./app-media.js";

const $ = (sel) => document.querySelector(sel);
const FINAL = ["done", "failed", "canceled"];
const STAGE = { queued: "Waiting its turn", fetching: "Fetching the video", transcribing: "Listening",
  selecting: "Choosing moments", rendering: "Rendering" };
const state = { jobs: null, clips: null };
let lastRunning = null;
let deckFor = "";
let deckNow = null;
let unfollow = () => {};

/** The big figure and its label: paid minutes, or the free Shorts while there are no paid minutes yet. */
function showBalance(account) {
  const figure = $("[data-stat-balance]");
  const label = figure.nextElementSibling;
  if (Number(account.balance) <= 0 && freeLeft(account)) {
    figure.textContent = String(account.free.shorts);
    label.textContent = "free Shorts left";
    figure.removeAttribute("aria-label");
  } else {
    figure.textContent = (Number(account.balance) || 0).toLocaleString();
    label.textContent = "min left";
    figure.setAttribute("aria-label", balanceText(account.balance));
  }
}

me.then((account) => {
  if (!account) return;
  showBalance(account);
  $("[data-stat-plan]").textContent = `${account.plan?.name || "Free"} plan`;
  const grant = freeGrant();
  const free = account.free || { minutes: 0, shorts: 0 };
  const note = $("[data-free-note]");
  const teach = $("[data-teach-free]");
  if (!account.email_verified) {
    note.textContent = "Free tier unlocks when you confirm your email.";
  } else if (!account.free_credits_granted) {
    note.textContent = "";
  } else if (!freeLeft(account)) {
    note.textContent = "Free tier used. Paid minutes from here.";
  } else {
    note.textContent = `Free: ${free.shorts} of ${grant.shorts} Shorts, ${free.minutes} of ${grant.minutes} min`;
    if (teach) teach.textContent = `Your first ${grant.shorts} Shorts or ${grant.minutes} minutes are free.`;
  }
});

/** The line and its kicker: what the account has, in the plainest words. */
function writeLine() {
  if (!state.jobs || !state.clips) return;
  const running = state.jobs.filter((j) => !FINAL.includes(j.status)).length;
  const n = state.clips.length;
  let line = "Long video in.";
  let kicker = "";
  let tone = "";
  if (n) {
    line = "Ready to post.";
    kicker = `${n >= 10 ? "10+" : n} ${n === 1 ? "Short" : "Shorts"} ready`;
    tone = "ready";
  } else if (running) {
    line = "Your first Shorts are on the way.";
    kicker = "Cutting now";
    tone = "live";
  } else if (state.jobs.length) {
    line = "Try another video.";
  }
  if (running && n) {
    kicker = `${kicker} · ${running} cutting`;
    tone = "live";
  }
  const h1 = $("[data-dash-line]");
  h1.textContent = line;
  h1.dataset.state = n ? "ready" : running ? "running" : state.jobs.length ? "tried" : "new";
  const k = $("[data-dash-kicker]");
  k.textContent = kicker;
  k.dataset.tone = tone;
  k.hidden = !kicker;
  $("[data-steps]").hidden = Boolean(state.jobs.length);
  showDeck();
}

/* ---- the deck ------------------------------------------------------------------------------------------ */

async function showDeck() {
  const own = state.clips.slice(0, 3);
  const key = own.length ? own.map((c) => c.id).join() : "samples";
  if (key === deckFor) return;
  deckFor = key;
  const items = own.length
    ? own.map((c) => ({ clip: c, title: c.title || `Clip ${(c.index ?? 0) + 1}`, duration: c.duration_s,
      poster: c.thumbnail_url, video: c.video_url }))
    : await sampleShorts();
  if (deckFor !== key) return; // the account's own clips arrived while the samples were loading
  const box = $("[data-deck-box]");
  if (!items.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.dataset.kind = own.length ? "own" : "samples";
  $("[data-feature]").hidden = !own.length;
  deckNow?.destroy();
  deckNow = deck($("[data-deck]"), items, {
    glow: $("[data-hero-glow]"),
    track: own.length ? "dash-deck" : "dash-sample",
    onFront: (item) => (own.length ? feature(item.clip) : sample(item)),
  });
}

function sample(item) {
  $("[data-deck-title]").textContent = item.title;
  $("[data-deck-credit]").textContent = ["A sample Short.", item.credit].filter(Boolean).join(" ");
}

function feature(clip) {
  $("[data-deck-title]").textContent = "";
  $("[data-deck-credit]").textContent = "";
  $("[data-feature-title]").textContent = clip.title || `Clip ${(clip.index ?? 0) + 1}`;
  $("[data-feature-meta]").textContent = [clock(clip.duration_s), ago(clip.created_at)].filter(Boolean).join(" · ");
  const dl = $("[data-feature-download]");
  dl.href = clip.download_url;
  const open = $("[data-feature-open]");
  open.href = `/app/jobs/${encodeURIComponent(clip.job_id)}#clip-${clip.id}`;
  const edit = $("[data-feature-edit]");
  edit.href = `/app/clips/${encodeURIComponent(clip.id)}/edit`;
}

// The download button answers: a tick and "Saved" for a moment, then back to what it was.
$("[data-feature-download]").addEventListener("click", (e) => {
  const b = e.currentTarget;
  if (!b.href) return;
  b.classList.remove("is-done");
  void b.offsetWidth;
  b.classList.add("is-done");
  window.setTimeout(() => b.classList.remove("is-done"), 1800);
});

/* ---- jobs ---------------------------------------------------------------------------------------------- */

function costText(job) {
  if (job.funding === "free") return plural(job.shorts_charged || job.shorts_reserved || 0, "free Short", "free Shorts");
  return minutes(job.status === "done" ? job.credits_charged : job.credits_reserved);
}

/** The source's own picture (a remote image: no referrer, never drawn onto a canvas), or a quiet tile. */
function thumb(job) {
  const box = el("span", { class: "job__thumb", "aria-hidden": "true" });
  const src = job.source?.thumbnail;
  if (src && /^https:\/\//.test(src)) {
    const img = el("img", { src, alt: "", loading: "lazy", decoding: "async", referrerpolicy: "no-referrer" });
    img.addEventListener("error", () => img.remove());
    box.append(img);
  } else {
    box.append(el("span", { class: "job__file", text: job.source?.kind === "upload" ? "File" : "Link" }));
  }
  return box;
}

function jobRow(job, track) {
  const title = job.source.title || job.source.url || "Uploaded video";
  const live = !FINAL.includes(job.status);
  const pct = Math.round((job.progress || 0) * 100);
  const meta = live
    ? [STAGE[job.stage] || STAGE[job.status] || "Working", `${pct}%`].join(" · ")
    : [ago(job.created_at), job.source.duration_s ? clock(job.source.duration_s) : null,
      job.options?.clips === "auto" ? "as many as it holds"
        : job.options?.clips ? plural(job.options.clips, "Short", "Shorts") + " asked" : null].filter(Boolean).join(" · ");
  const status = statusBadge(job.status);
  const row = el("a", { class: `job${live ? " job--live" : ""}`, href: `/app/jobs/${encodeURIComponent(job.id)}`, "data-track": track },
    thumb(job),
    el("div", { class: "job__text" }, el("div", { class: "job__title", text: title }), el("div", { class: "job__meta", text: meta })),
    el("div", { class: "job__cost", text: costText(job) }),
    status);
  if (live) {
    const fill = el("span", { class: "strip__fill" });
    fill.style.width = `${Math.max(2, pct)}%`;
    row.append(el("span", { class: "strip", "aria-hidden": "true" }, fill));
  }
  return row;
}

async function loadJobs() {
  const box = $("[data-jobs]");
  try {
    const { jobs } = await api("/api/jobs?limit=12");
    state.jobs = jobs;
    box.textContent = "";
    box.removeAttribute("aria-busy");
    const running = jobs.filter((j) => !FINAL.includes(j.status));
    const rest = jobs.filter((j) => FINAL.includes(j.status));
    if (lastRunning !== null && running.length < lastRunning) {
      loadShelf();
      api("/api/me").then(showBalance).catch(() => {});
    }
    lastRunning = running.length;
    const runBox = $("[data-running]");
    runBox.textContent = "";
    running.forEach((j) => runBox.append(jobRow(j, "dash-job-running")));
    $("[data-running-section]").hidden = !running.length;
    rest.forEach((j) => box.append(jobRow(j, "dash-job-row")));
    $("[data-recent-section]").hidden = !rest.length;
    $("[data-jobs-empty]").hidden = Boolean(jobs.length);
    writeLine();
    if (running.length) setTimeout(loadJobs, document.hidden ? 10000 : 4000);
  } catch (err) {
    box.hidden = true;
    box.removeAttribute("aria-busy");
    const out = $("[data-jobs-error]");
    out.textContent = `Couldn’t load your jobs. ${err.message}`;
    out.hidden = false;
    state.jobs = state.jobs || [];
    writeLine();
  }
}

async function loadShelf() {
  try {
    const listed = (await api("/api/clips?limit=10")).clips;
    // One card per clip: another format of a clip (primary_id) is reached from the clip's job page.
    const clips = listed.filter((c) => !c.primary_id || !listed.some((p) => p.id === c.primary_id));
    state.clips = clips;
    const shelf = $("[data-shelf]");
    shelf.textContent = "";
    const more = clips.slice(3);
    const reels = more.map((c) => reel(c, { track: "dash-shelf-clip", meta: ago(c.created_at) }));
    shelf.append(...reels);
    $("[data-shelf-section]").hidden = !more.length;
    unfollow();
    unfollow = followView(reels.map((r) => r.media).filter(Boolean));
  } catch (_) {
    state.clips = [];
  }
  writeLine();
}

loadJobs();
loadShelf();
