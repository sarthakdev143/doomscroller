// /app/jobs/{id}: while it runs, the source's picture going through the stages (app-theatre.js) beside the real
// progress counted 000-100 over the strip and its blade; once done, each clip as a row (the Short playing, its
// words to fix, when to post it, the downloads), and its publish package.
import { aiWait, api, browserTimeZone, busy, clock, dateTime, el, fail, minutes, plural, statusBadge } from "./api.js";
import { me } from "./app-shell.js";
import { motionReview } from "./app-motion.js";
import { theatre } from "./app-theatre.js";
import { copyText, toast } from "./site.js";

const root = document.querySelector("[data-job]");
const jobId = root.dataset.job;
// An edited clip's words are only in this page until saved: leaving asks first.
window.addEventListener("beforeunload", (e) => {
  if (document.querySelector("[data-clip-form][data-dirty]")) {
    e.preventDefault();
    e.returnValue = "";
  }
});
const STAGES = ["queued", "fetching", "transcribing", "selecting", "rendering", "done"];
const MOTION_STAGES = ["queued", "writing", "review", "rendering", "done"]; // a video from a prompt
const FINAL = ["done", "failed", "canceled"];
const rendered = new Map();
const stageShow = theatre(root.querySelector("[data-theatre]"));
let accountTz = "";
let clipCount = 0;

const tzReady = me.then((account) => {
  accountTz = account?.timezone && account.timezone !== "UTC" ? account.timezone : "";
});

/* ---- the job ----------------------------------------------------------------------------------- */

function facts(job) {
  const box = root.querySelector("[data-job-facts]");
  box.textContent = "";
  const add = (label, value) => {
    if (value === null || value === undefined || value === "") return;
    box.append(el("div", {}, el("dt", { text: label }), el("dd", { text: value })));
  };
  add("Length", job.source.duration_s ? clock(job.source.duration_s) : "");
  if (job.output === "motion") {
    add("Length", `About ${job.options?.seconds || 45} s`);
    add("Style", job.options?.template === "ranking" ? "3D ranking" : job.options?.template === "facts" ? "Kinetic facts" : job.options?.template);
    add("Tone", job.options?.tone);
  } else if (job.output === "highlights") {
    add("Highlights", `Up to ${plural(job.options?.minutes || 5, "minute", "minutes")}`);
    if (job.source.urls) add("Videos", String(job.source.urls.length));
  } else {
    add("Shorts asked", job.options?.clips === "auto" ? "As many as it holds" : job.options?.clips);
  }
  add("Language", job.language_name);
  add("Also captioned in", (job.caption_language_names || []).join(" · "));
  if (job.options?.prompt && job.output !== "motion") add("About", `“${job.options.prompt}”`);
  const frames = job.options?.aspect || [];
  if (job.output === "shorts" && (frames.length > 1 || (frames[0] && frames[0] !== "9:16"))) {
    add("Formats", frames.join(" · "));
  }
  const unconfirmed = job.output === "motion" && !job.credits_reserved; // holds nothing: its price is on the review
  if (unconfirmed) {
    /* no cost line */
  } else if (job.funding === "free") {
    add(job.status === "done" ? "Free Shorts used" : "Free Shorts set aside", job.status === "done" ? job.shorts_charged : job.shorts_reserved);
  } else {
    add(job.status === "done" ? "Charged" : "Set aside", minutes(job.status === "done" ? job.credits_charged : job.credits_reserved));
  }
  add("Started", job.started_at ? dateTime(job.started_at) : dateTime(job.created_at));
  if (job.finished_at) add("Finished", dateTime(job.finished_at));
}

function stages(job) {
  const live = root.querySelector("[data-job-live]");
  const running = !FINAL.includes(job.status) && job.status !== "review"; // in review, the script is the page
  live.hidden = !running;
  if (!running) return;
  stageShow.update(job);
  const motion = job.output === "motion";
  const order = motion ? MOTION_STAGES : STAGES;
  root.querySelectorAll("[data-stages]").forEach((list) => {
    list.hidden = list.dataset.for !== (motion ? "motion" : "video");
  });
  // A confirmed script waiting for a runner is back in the queue, but past the review.
  const stage = motion && job.status === "queued" && job.stage === "waiting_runner" ? "rendering" : job.stage || job.status;
  const now = Math.max(0, order.indexOf(stage));
  root.querySelectorAll(`[data-stages][data-for="${motion ? "motion" : "video"}"] [data-stage]`).forEach((li) => {
    const i = order.indexOf(li.dataset.stage);
    li.dataset.state = i < now ? "done" : i === now ? "now" : "todo";
  });
  const pct = Math.round((job.progress || 0) * 100);
  root.querySelector("[data-job-bar]").style.width = `${Math.max(1, pct)}%`;
  root.querySelector("[data-job-progress]").setAttribute("aria-valuenow", String(pct));
  const cells = root.querySelector("[data-job-digits]").children;
  String(pct).padStart(3, "0").split("").forEach((d, i) => {
    cells[i].textContent = d;
  });
  root.querySelector("[data-job-cancel]").hidden = Boolean(job.cancel_requested);
  const hint = root.querySelector("[data-job-hint]");
  if (hint.dataset.usual === undefined) hint.dataset.usual = hint.textContent;
  const waiting = aiWait(job);
  const usual = motion ? (job.status === "writing" || stage === "queued" ? "About a minute to write and check the script. Nothing is charged until you confirm it."
    : "A few minutes to render on our machines. Close the tab if you like: your video will be here.") : hint.dataset.usual;
  const runner = job.stage === "waiting_runner" ? "Waiting for a free render machine" : "";
  if (job.cancel_requested) hint.textContent = "Stopping at the next step. Your minutes come back in full.";
  else hint.textContent = waiting || runner ? `${waiting || runner}.` : usual;
}

function heading() {
  const highlights = root.dataset.output === "highlights";
  root.querySelector("[data-clips-heading]").textContent = clipCount
    ? (root.dataset.output === "motion" ? "Your video, ready to post." : highlights ? "Your highlights, ready to post." : `${plural(clipCount, "clip", "clips")}, ready to post.`)
    : "No clips left from this job.";
}

function render(job) {
  document.title = `${job.source.title || "Job"} | ${document.title.split(" | ").pop()}`;
  root.dataset.output = job.output || "shorts";
  root.querySelector("[data-job-title]").textContent = job.source.title || job.source.url || "Uploaded video";
  const status = root.querySelector("[data-job-status]");
  status.textContent = "";
  status.append(statusBadge(job.status));
  facts(job);
  stages(job);
  if (job.output === "motion") motionReview(root, job, poll);
  if (FINAL.includes(job.status)) root.querySelector("[data-job-cancel]").hidden = true;
  else if (job.status === "review") root.querySelector("[data-job-cancel]").hidden = false;
  if (job.error && job.status !== "done") {
    root.querySelector("[data-job-error]").textContent =
      `${job.error.message || "The job stopped."} ${job.status === "canceled" ? "" : "Any minutes set aside went back to your balance."}`.trim();
    root.querySelector("[data-job-error-box]").hidden = false;
    const retry = root.querySelector("[data-job-retry]");
    if (job.source.kind === "url" && job.source.url) retry.href = `/app/new?url=${encodeURIComponent(job.source.url)}`;
    else retry.hidden = true;
  }
  root.querySelector("[data-job-watermark]").hidden = !job.watermark || job.status !== "done";
  const notes = root.querySelector("[data-job-notes]");
  notes.textContent = "";
  (job.notes || []).forEach((n) => notes.append(el("li", { text: n })));
  notes.hidden = !(job.notes || []).length;
  const clips = job.clips || [];
  if (clips.length || job.status === "done") {
    root.querySelector("[data-job-clips-section]").hidden = false;
    clips.forEach((clip) => {
      if (!rendered.has(clip.id)) {
        const node = clipCard(clip);
        rendered.set(clip.id, node);
        root.querySelector("[data-clip-grid]").append(node);
      }
    });
    clipCount = rendered.size;
    heading();
    if (location.hash && !root.dataset.scrolled) {
      root.dataset.scrolled = "1";
      document.querySelector(location.hash)?.scrollIntoView();
    }
  }
}

// One line for a dropped connection, updated in place instead of a toast every try; after a few it offers Retry.
const offline = el("p", { class: "notice", role: "status", hidden: true });
root.querySelector("[data-job-error-box]").before(offline);
let pollMisses = 0;

async function poll() {
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    pollMisses = 0;
    offline.hidden = true;
    render(job);
    // A script in review waits for the customer: the review screen calls poll again when they act.
    if (!FINAL.includes(job.status) && job.status !== "review") setTimeout(poll, document.hidden ? 8000 : 2000);
  } catch (err) {
    if (err.status === 404) {
      root.querySelector("[data-job-missing]").hidden = false;
      root.querySelector("[data-job-title]").textContent = "Job not found";
      return;
    }
    pollMisses += 1;
    offline.hidden = false;
    offline.textContent = "";
    if (pollMisses < 4) {
      offline.append(el("span", { text: "Couldn’t reach the server. Trying again…" }));
      setTimeout(poll, 6000);
    } else {
      const retry = el("button", { type: "button", class: "btn btn--ghost btn--sm", text: "Retry" });
      retry.addEventListener("click", () => { pollMisses = 0; poll(); });
      offline.append(el("span", { text: "Couldn’t reach the server." }), " ", retry);
    }
  }
}

root.querySelector("[data-job-cancel]").addEventListener("click", async (e) => {
  if (!window.confirm("Cancel this job? Minutes set aside for it come back in full.")) return;
  await busy(e.currentTarget, async () => {
    try {
      render(await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }));
    } catch (err) {
      fail(err);
    }
  });
});

/* ---- a clip ------------------------------------------------------------------------------------ */

function counters(form) {
  form.querySelectorAll("[data-limit]").forEach((input) => {
    const out = form.querySelector(`[data-count="${input.name}"]`);
    const update = () => {
      const n = input.value.length;
      const limit = Number(input.dataset.limit);
      out.textContent = `${n}/${limit}`;
      out.dataset.over = String(n > limit);
    };
    input.addEventListener("input", update);
    update();
  });
}

function zone() {
  return accountTz || browserTimeZone();
}

/** The first suggested time to post on YouTube Shorts, in the account's zone: "Post at 19:00, Sat 30 Nov". */
async function postAt(clip, node) {
  await tzReady;
  try {
    const data = await api(`/api/clips/${encodeURIComponent(clip.id)}/package?tz=${encodeURIComponent(zone())}`);
    const first = Object.values(data.platforms || {})[0]?.suggested_times?.[0];
    const zip = node.querySelector("[data-zip]");
    if (data.files?.zip_url) zip.href = data.files.zip_url;
    if (!first) return;
    const day = new Date(`${String(first.local).slice(0, 10)}T12:00:00`);
    const label = Number.isFinite(day.getTime())
      ? day.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })
      : first.day;
    const box = node.querySelector("[data-clip-post]");
    box.replaceChildren(el("span", { text: "Post at" }), el("b", { text: String(first.local).slice(11, 16) }),
      el("span", { text: [label, first.part_of_day, data.timezone].filter(Boolean).join(" · ") }));
    box.hidden = false;
  } catch (_) {
    /* the package panel says what went wrong if they open it */
  }
}

function clipCard(clip) {
  const node = document.querySelector("[data-clip-template]").content.firstElementChild.cloneNode(true);
  node.id = `clip-${clip.id}`;
  const n = (clip.index ?? 0) + 1;
  const video = node.querySelector("[data-video]");
  video.src = clip.video_url;
  video.poster = clip.thumbnail_url;
  const glow = node.querySelector("[data-glow]");
  glow.src = clip.thumbnail_url;
  glow.addEventListener("error", () => glow.remove(), { once: true });
  video.addEventListener("play", () => node.classList.add("is-playing"));
  video.addEventListener("pause", () => node.classList.remove("is-playing"));
  video.setAttribute("aria-label", `Clip ${n}: ${clip.title || ""}`);
  video.addEventListener("error", () => {
    node.querySelector("[data-player-fallback]").hidden = false;
  });

  node.querySelector("[data-clip-head]").append(
    el("span", { class: "cut__n", text: String(n).padStart(2, "0") }),
    el("span", { text: clock(clip.duration_s) }),
    ...(root.dataset.output === "motion" ? [] : [el("span", { text: clip.chapters
      ? plural(clip.chapters.length, "chapter", "chapters")
      : `from ${clock(clip.start_s)} to ${clock(clip.end_s)} in the source` })]),
    ...(clip.language_name ? [el("span", { text: clip.language_name })] : []));

  const form = node.querySelector("[data-clip-form]");
  form.querySelectorAll("[data-for]").forEach((label) => {
    const id = `${node.id}-${label.dataset.for}`;
    label.setAttribute("for", id);
    form.elements[label.dataset.for].id = id;
  });
  // The file the card shows: its words (another language's, for a translated version) are what the form edits.
  const active = { id: clip.id };
  const fill = (words) => {
    form.elements.title.value = words.title || "";
    form.elements.description.value = words.description || "";
    form.elements.hashtags.value = (words.hashtags || []).join(" ");
    delete form.dataset.dirty;  // the form now shows what is stored
  };
  fill(clip);
  counters(form);
  const saveState = node.querySelector("[data-save-state]");
  form.addEventListener("input", () => {
    form.dataset.dirty = "1";
    saveState.textContent = "Not saved yet";
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const hashtags = form.elements.hashtags.value.split(/[\s,]+/).map((t) => t.trim()).filter(Boolean)
      .map((t) => (t.startsWith("#") ? t : `#${t}`));
    await busy(form.querySelector("button[type=submit]"), async () => {
      try {
        const saved = await api(`/api/clips/${encodeURIComponent(active.id)}`, {
          method: "PATCH",
          body: { title: form.elements.title.value.trim(), description: form.elements.description.value, hashtags },
        });
        form.elements.hashtags.value = (saved.hashtags || hashtags).join(" ");
        delete form.dataset.dirty;
        saveState.textContent = "Saved";
        // Every file of this clip in that language now carries these words.
        (clip.formats || []).filter((f) => f.language === saved.language).forEach((f) => {
          Object.assign(f, { title: saved.title, description: saved.description, hashtags: saved.hashtags });
        });
        const pkg = node.querySelector("[data-package]");
        if (!pkg.hidden) loadPackage(active, pkg);
        else pkg.dataset.loaded = "";
      } catch (err) {
        saveState.textContent = err.message;
      }
    });
  });

  const download = node.querySelector("[data-download]");
  download.href = clip.download_url;
  download.setAttribute("download", "");
  download.addEventListener("click", () => {
    download.classList.remove("is-done");
    void download.offsetWidth;
    download.classList.add("is-done");
    window.setTimeout(() => download.classList.remove("is-done"), 1800);
  });
  const zip = node.querySelector("[data-zip]");
  zip.href = `/api/clips/${encodeURIComponent(clip.id)}/package.zip?tz=${encodeURIComponent(zone())}`;
  zip.setAttribute("download", "");

  // The clip editor (saas/web/editor_routes.py). It draws the 9:16 frame, so it opens only the 9:16 cut.
  const edit = node.querySelector("[data-clip-edit]");
  edit.href = `/app/clips/${encodeURIComponent(clip.id)}/edit`;
  edit.setAttribute("aria-label", `Edit clip ${n}`);
  const nineSixteen = (clip.formats || []).find((f) => f.aspect === "9:16" && f.language === clip.language);
  if ((clip.aspect || "9:16") !== "9:16") {
    if (nineSixteen) edit.href = `/app/clips/${encodeURIComponent(nineSixteen.clip_id)}/edit`;
    else edit.hidden = true;
  }
  if (root.dataset.output === "motion") edit.hidden = true; // its script is what changes: "make it again"
  if (clip.chapters) chapterEditor(clip, node, video); // a highlights video edits its chapters right here

  const toggle = node.querySelector("[data-package-toggle]");
  const pkg = node.querySelector("[data-package]");
  toggle.addEventListener("click", () => {
    const open = toggle.getAttribute("aria-expanded") !== "true";
    toggle.setAttribute("aria-expanded", String(open));
    pkg.hidden = !open;
    if (open && !pkg.dataset.loaded) loadPackage(active, pkg);
  });

  scoreBlock(clip, node);
  formatSwitch(clip, node, { video, glow, download, zip }, (format) => {
    if (format.clip_id === active.id) return;
    active.id = format.clip_id;
    fill(format);
    form.querySelectorAll("[data-limit]").forEach((input) => input.dispatchEvent(new Event("input")));
    saveState.textContent = "";
    pkg.dataset.loaded = "";
    if (!pkg.hidden) loadPackage(active, pkg);
  });

  node.querySelector("[data-clip-discard]").addEventListener("click", async (e) => {
    if (!window.confirm(`Discard clip ${n}? It is deleted for good, with its package.`)) return;
    await busy(e.currentTarget, async () => {
      try {
        await api(`/api/clips/${encodeURIComponent(clip.id)}`, { method: "DELETE" });
        // Focus goes to the next clip (or the one before it), else the heading, never to the top of the page.
        const after = node.nextElementSibling || node.previousElementSibling || root.querySelector("[data-clips-heading]");
        node.remove();
        if (after) {
          after.setAttribute("tabindex", "-1");
          after.focus({ preventScroll: false });
        }
        rendered.delete(clip.id);
        clipCount = rendered.size;
        heading();
        toast(`Clip ${n} discarded.`);
      } catch (err) {
        fail(err);
      }
    });
  });

  postAt(clip, node);
  return node;
}

/* ---- a highlights video's chapters ---------------------------------------------------------------- */

const wait = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/** Every chapter the video was first made with (GET /api/clips/{id}/edit), each with where it starts now (a click
 *  seeks the player), its title and whether it stays. Saving queues the editor's re-render job with
 *  {chapters: [{keep, title}]}, follows it, then plays the new version. */
async function chapterEditor(clip, node, video) {
  const box = node.querySelector("[data-chapters]");
  const list = box.querySelector("[data-chapter-list]");
  const state = box.querySelector("[data-chapters-state]");
  const save = box.querySelector("[data-chapters-save]");
  const id = encodeURIComponent(clip.id);
  let view = null;
  try {
    view = await api(`/api/clips/${id}/edit`);
  } catch (_) {
    view = null; // not editable (its footage is gone): the chapters still show
  }
  const rows = [];
  const draw = (current, spec) => {
    list.textContent = "";
    rows.length = 0;
    let k = 0;
    (view?.chapters || current).forEach((ch, i) => {
      const part = spec[i] || {};
      const keep = part.keep !== false;
      const at = keep ? current[k++]?.start_s : null;
      const seek = el("button", { type: "button", class: "link-btn chapters__at", "data-track": "clip-chapter-seek",
        text: at === null || at === undefined ? "–" : clock(at), disabled: at === null || at === undefined,
        "aria-label": `Play chapter ${i + 1}` });
      seek.addEventListener("click", () => {
        video.currentTime = Number(at);
        video.play().catch(() => {});
      });
      const title = el("input", { class: "input", dir: "auto", maxlength: String(view?.limits?.max_title_chars || 80),
        "aria-label": `Chapter ${i + 1} title`, value: part.title || ch.title || "" });
      const keepBox = el("input", { type: "checkbox", checked: keep, "data-track": "clip-chapter-keep" });
      const li = el("li", { "data-kept": String(keep) }, seek, title,
        el("label", { class: "chapters__keep" }, keepBox, el("span", { text: "Keep" })));
      keepBox.addEventListener("change", () => {
        li.dataset.kept = String(keepBox.checked);
        state.textContent = "Not rendered yet";
      });
      title.addEventListener("input", () => { state.textContent = "Not rendered yet"; });
      title.disabled = !view;
      keepBox.disabled = !view;
      rows.push({ title, keepBox });
      list.append(li);
    });
  };
  draw(view?.current || clip.chapters, view?.spec?.chapters || []);
  box.hidden = false;
  if (!view) {
    save.hidden = true;
    return;
  }
  const cost = Number(view.limits?.save_cost || 0);
  state.textContent = cost ? `Rendering the edit costs ${minutes(cost)}.` : "";
  save.addEventListener("click", async () => {
    const chapters = rows.map(({ title, keepBox }) => ({ keep: keepBox.checked, title: title.value.trim() }));
    await busy(save, async () => {
      try {
        const job = await api(`/api/clips/${id}/render`, { method: "POST", body: { spec: { chapters } } });
        state.textContent = "Rendering the edit…";
        let done = job;
        while (!FINAL.includes(done.status)) {
          await wait(document.hidden ? 8000 : 3000);
          done = await api(`/api/jobs/${encodeURIComponent(job.id)}`);
        }
        if (done.status !== "done") {
          state.textContent = done.error?.message || "The edit didn’t render.";
          return;
        }
        const fresh = await api(`/api/clips/${id}`);
        video.src = `${clip.video_url}?v=${fresh.created_at}-${Date.now()}`;
        node.querySelector("[data-clip-head] span:nth-child(2)").textContent = clock(fresh.duration_s);
        draw(fresh.chapters || [], chapters);
        state.textContent = "Rendered. The package has the new chapters.";
        node.querySelector("[data-package]").dataset.loaded = "";
      } catch (err) {
        state.textContent = err.message;
      }
    });
  });
}

/* ---- score and formats ---------------------------------------------------------------------------- */

const PARTS = [["hook", "Hook"], ["pacing", "Pacing"], ["completeness", "Ending"], ["story", "Story"],
  ["relevance", "On topic"]];

/** The clip's score, its one line, and each part that was measured (none is shown for a clip without one). */
function scoreBlock(clip, node) {
  if (clip.score === null || clip.score === undefined) return;
  const box = node.querySelector("[data-clip-score]");
  box.style.setProperty("--s", String(clip.score));
  box.querySelector("[data-score-num]").textContent = String(clip.score);
  box.querySelector("[data-score-why]").textContent = clip.score_reason || "";
  const parts = box.querySelector("[data-score-parts]");
  PARTS.forEach(([key, label]) => {
    const value = clip.score_parts?.[key];
    if (value === null || value === undefined) return;
    const row = el("div", {}, el("dt", { text: label }), el("dd", { text: String(Math.round(value)) }));
    row.style.setProperty("--v", String(Math.round(value)));
    parts.append(row);
  });
  box.setAttribute("aria-label", `Score ${clip.score} out of 100. ${clip.score_reason || ""}`.trim());
  box.hidden = false;
}

/** One button per caption language the clip was made in (its speech's, then each translated version), and one per
 *  frame in that language; picking one plays and downloads that file, and `onPick(format)` hands the card its words. */
function formatSwitch(clip, node, { video, glow, download, zip }, onPick) {
  const shape = (aspect) => {
    node.dataset.aspect = aspect || "9:16";
    node.style.setProperty("--clip-ar", (aspect || "9:16").replace(":", " / "));
  };
  shape(clip.aspect);
  const formats = clip.formats || [];
  if (formats.length < 2) return;
  let shown = formats[0];
  const show = (format) => {
    shown = format;
    shape(format.aspect);
    video.pause();
    video.src = format.video_url;
    video.poster = format.thumbnail_url;
    glow.src = format.thumbnail_url;
    download.href = format.download_url;
    zip.href = `/api/clips/${encodeURIComponent(format.clip_id)}/package.zip?tz=${encodeURIComponent(zone())}`;
    onPick(format);
  };
  const box = node.querySelector("[data-formats]");
  const frames = () => {
    const mine = formats.filter((f) => f.language === shown.language);
    box.replaceChildren(...mine.map((format) => {
      const button = el("button", { type: "button", class: "formats-switch__opt",
        "aria-pressed": String(format === shown), "data-track": "clip-format", text: format.aspect });
      button.addEventListener("click", () => {
        show(format);
        frames();
      });
      return button;
    }));
    box.hidden = mine.length < 2;
  };
  const langs = [...new Map(formats.map((f) => [f.language, f.language_name || f.language || "Original"])).entries()];
  if (langs.length > 1) {
    const langBox = node.querySelector("[data-languages]");
    langs.forEach(([code, name]) => {
      const button = el("button", { type: "button", class: "formats-switch__opt", lang: code || null,
        "aria-pressed": String(code === shown.language), "data-track": "clip-language", text: name });
      button.addEventListener("click", () => {
        langBox.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
        const mine = formats.filter((f) => f.language === code);
        show(mine.find((f) => f.aspect === shown.aspect) || mine[0]);
        frames();
      });
      langBox.append(button);
    });
    langBox.hidden = false;
  }
  frames();
}

/* ---- the publish package ------------------------------------------------------------------------ */

function zones(selected) {
  const list = new Set(["UTC", browserTimeZone(), accountTz, selected].filter(Boolean));
  try {
    (Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : []).forEach((z) => list.add(z));
  } catch (_) {
    /* older browsers: the short list is enough */
  }
  return [...list].sort();
}

function copyBlock(label, text, track) {
  const pre = el("pre", { class: "copy-block__text", text });
  const button = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": track, text: "Copy" });
  button.addEventListener("click", async () => {
    const ok = await copyText(text);
    toast(ok ? `${label} copied.` : "Could not copy. Select the text and copy it yourself.", ok ? "info" : "error");
  });
  return el("div", { class: "copy-block" }, el("div", { class: "copy-block__label" }, el("span", { text: label }), button), pre);
}

/** `local` is ISO with the zone's own offset, so its wall-clock part is read as written, never re-zoned. */
function times(list) {
  return el("ol", { class: "times", role: "list" }, (list || []).map((t) => {
    const hhmm = String(t.local).slice(11, 16);
    const day = t.day || String(t.local).slice(0, 10);
    return el("li", {}, el("strong", { text: hhmm }),
      el("span", { text: [day, t.part_of_day].filter(Boolean).join(" · ") }));
  }));
}

async function loadPackage(clip, box, tz) {
  const zoneNow = tz || box.dataset.tz || zone();
  box.dataset.tz = zoneNow;
  box.textContent = "";
  box.append(el("span", { class: "skeleton skeleton--text" }), el("span", { class: "skeleton skeleton--text" }));
  let data;
  try {
    data = await api(`/api/clips/${encodeURIComponent(clip.id)}/package?tz=${encodeURIComponent(zoneNow)}`);
  } catch (err) {
    box.textContent = "";
    box.append(el("p", { class: "notice notice--error", text: `Couldn’t build the package. ${err.message}` }));
    return;
  }
  box.dataset.loaded = "1";
  box.textContent = "";

  const select = el("select", { class: "select", "aria-label": "Time zone for the suggested times", "data-track": "package-tz" });
  zones(data.timezone || zoneNow).forEach((z) => select.append(el("option", { value: z, selected: z === (data.timezone || zoneNow), text: z })));
  select.addEventListener("change", () => loadPackage(clip, box, select.value));

  box.append(el("div", { class: "package__head" },
    el("h3", { text: "What to post with it" }),
    el("label", { class: "package__tz" }, el("span", { text: "Times in" }), select)));

  const platforms = data.platforms || {};
  const tabs = el("div", { class: "tabs", "data-tabs": "" });
  const list = el("div", { class: "tabs__list", role: "tablist", "aria-label": "Platform" });
  tabs.append(list);
  Object.entries(platforms).forEach(([key, p], i) => {
    const tabId = `${clip.id}-${key}-tab`;
    const panelId = `${clip.id}-${key}-panel`;
    const tab = el("button", { class: "tabs__tab", role: "tab", type: "button", id: tabId, "aria-controls": panelId,
      "aria-selected": String(i === 0), tabindex: i === 0 ? "0" : "-1", "data-track": `package-tab-${key}`, text: p.label || key });
    list.append(tab);
    const panel = el("div", { class: "tabs__panel", role: "tabpanel", id: panelId, "aria-labelledby": tabId, hidden: i !== 0,
      "data-platform": key });
    if (p.title) panel.append(copyBlock("Title", p.title, `package-copy-title-${key}`));
    if (p.description) panel.append(copyBlock("Description", p.description, `package-copy-description-${key}`));
    if (p.caption) panel.append(copyBlock("Caption", p.caption, `package-copy-caption-${key}`));
    if (p.tags && p.tags.length) panel.append(copyBlock("Tags", p.tags.join(", "), `package-copy-tags-${key}`));
    panel.append(el("p", { class: "label package__times-label", text: "Times to post" }), times(p.suggested_times));
    tabs.append(panel);
  });
  wireTabs(tabs);
  box.append(tabs);
  if (data.schedule_note) box.append(el("p", { class: "hint", text: data.schedule_note }));
  const zip = el("a", { class: "btn btn--sm", href: data.files?.zip_url || `/api/clips/${clip.id}/package.zip?tz=${encodeURIComponent(zoneNow)}`,
    download: "", "data-track": "package-zip", text: "Download the package (.zip)" });
  box.append(el("div", { class: "clip-card__actions" }, zip,
    el("span", { class: "hint", text: "The MP4, its thumbnail, and the text for each platform." })));
  // Posting from here (app-publish.js, only loaded when a platform is switched on) fills each platform's tab.
  document.dispatchEvent(new CustomEvent("ds:package", { detail: { clip, box, data, tz: zoneNow } }));
}

/** Tabs built after load: the same keyboard behaviour as site.js gives server-rendered tabs. */
function wireTabs(tabsRoot) {
  const tabs = [...tabsRoot.querySelectorAll('[role="tab"]')];
  const select = (tab, focus) => {
    tabs.forEach((t) => {
      const on = t === tab;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on ? 0 : -1;
      tabsRoot.querySelector(`#${CSS.escape(t.getAttribute("aria-controls"))}`).hidden = !on;
    });
    if (focus) tab.focus();
  };
  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => select(tab, false));
    tab.addEventListener("keydown", (e) => {
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select(tabs[(next + tabs.length) % tabs.length], true);
    });
  });
}

poll();
