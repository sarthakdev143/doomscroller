// /app: the balance, the latest Shorts on a shelf, what is running (with its blade), and every job; or, on a new
// account, the link field and three steps. The page's one line says which of those states the account is in.
import { ago, api, clock, el, minutes, plural, statusBadge } from "./api.js";
import { balanceText, freeGrant, freeLeft, me } from "./app-shell.js";
import { reel } from "./app-reel.js";

const $ = (sel) => document.querySelector(sel);
const FINAL = ["done", "failed", "canceled"];
const state = { jobs: null, clips: null };
let lastRunning = null;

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

/** The one line: what the account has, in the plainest words. */
function writeLine() {
  if (!state.jobs || !state.clips) return;
  const running = state.jobs.filter((j) => !FINAL.includes(j.status)).length;
  let line = "Long video in.";
  if (state.clips.length) line = "Ready to post.";
  else if (running) line = "Your first Shorts are on the way.";
  else if (state.jobs.length) line = "Try another video.";
  const h1 = $("[data-dash-line]");
  h1.textContent = line;
  h1.dataset.state = state.clips.length ? "ready" : running ? "running" : state.jobs.length ? "tried" : "new";
}

function costText(job) {
  if (job.funding === "free") return plural(job.shorts_charged || job.shorts_reserved || 0, "free Short", "free Shorts");
  return minutes(job.status === "done" ? job.credits_charged : job.credits_reserved);
}

function jobRow(job, track) {
  const title = job.source.title || job.source.url || "Uploaded video";
  const live = !FINAL.includes(job.status);
  const meta = [
    ago(job.created_at),
    job.source.duration_s ? clock(job.source.duration_s) : null,
    job.options?.clips ? plural(job.options.clips, "clip", "clips") + " asked" : null,
  ].filter(Boolean).join(" · ");
  const status = statusBadge(job.status);
  if (live) status.textContent = `${status.textContent} · ${Math.round((job.progress || 0) * 100)}%`;
  const row = el("a", { class: "job", href: `/app/jobs/${encodeURIComponent(job.id)}`, "data-track": track },
    el("div", {}, el("div", { class: "job__title", text: title }), el("div", { class: "job__meta", text: meta })),
    el("div", { class: "job__cost", text: costText(job) }),
    status);
  if (live) {
    const fill = el("span", { class: "strip__fill" });
    fill.style.width = `${Math.max(2, Math.round((job.progress || 0) * 100))}%`;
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
    if (!jobs.length) showExamples();
    writeLine();
    if (running.length) setTimeout(loadJobs, document.hidden ? 10000 : 4000);
  } catch (err) {
    box.hidden = true;
    box.removeAttribute("aria-busy");
    const out = $("[data-jobs-error]");
    out.textContent = `Couldn’t load your jobs. ${err.message}`;
    out.hidden = false;
  }
}

async function loadShelf() {
  try {
    const { clips } = await api("/api/clips?limit=10");
    state.clips = clips;
    const shelf = $("[data-shelf]");
    shelf.textContent = "";
    clips.forEach((c) => shelf.append(reel(c, { track: "dash-shelf-clip", meta: ago(c.created_at) })));
    $("[data-shelf-section]").hidden = !clips.length;
  } catch (_) {
    state.clips = [];
  }
  writeLine();
}

/** A new account sees what comes out: the Shorts this product cut for its own landing page, credits beside them. */
let examplesShown = false;
async function showExamples() {
  if (examplesShown) return;
  examplesShown = true;
  try {
    const res = await fetch("/static/media/d/shorts.json", { credentials: "same-origin" });
    if (!res.ok) return;
    const { shorts } = await res.json();
    const shelf = $("[data-examples-shelf]");
    shorts.forEach((s) => shelf.append(reel({
      title: s.title, duration_s: s.duration,
      thumbnail_url: `/static/media/d/${s.poster}?v=${s.poster_v}`, video_url: `/static/media/d/${s.file}?v=${s.v}`,
    }, { href: null, track: "dash-example-play", credit: `Footage: ${s.credit}` })));
    $("[data-examples]").hidden = !shorts.length;
  } catch (_) {
    /* no examples: the field and the steps still guide */
  }
}

loadJobs();
loadShelf();
