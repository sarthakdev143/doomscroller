// A video from a prompt on its job page (app-job.js calls motionReview on each poll; docs/saas/motion-product.md).
// In review: each beat of the script (its narration, what is shown, its number) with what the fact-check found, to
// edit or have rewritten; the exact price; then Render, which holds that price and sends the script to a runner.
// Nothing renders before that. Once finished: "Edit the script and make it again", a new job paying only its render.
import { api, busy, el, fail, minutes, plural } from "./api.js";

const FINAL = ["done", "failed", "canceled"];
const LABELS = { say: "Narration", headline: "On screen", name: "Name", value: "Number", number: "Number",
  shown: "Shown as", prefix: "Before the number", suffix: "After the number", label: "Under the number",
  emoji: "Visual", title: "Title on screen", unit: "What the number measures", year: "Year", flag: "Flag",
  lat: "Latitude (north +)", lon: "Longitude (east +)", model: "3D model" };
const NUMBERS = new Set(["value", "number"]);
let drawn = "";
let wired = false;

/** What the check found, in one line: sure and right, corrected, flagged, or no claim. */
function verdict(check) {
  if (!check) return { text: "Not checked.", tone: "flag" };
  const sure = check.confidence ? ` (${check.confidence}% sure)` : "";
  const why = [check.note, check.source ? `Source: ${check.source}` : ""].filter(Boolean).join(" ");
  const parts = [];
  let tone = "ok";
  if (check.corrected) {
    parts.push(`Corrected by our check${sure}: ${Object.entries(check.corrected)
      .map(([k, [was, now]]) => `${(LABELS[k] || k).toLowerCase()} “${was}” → “${now}”`).join("; ")}.`);
  } else if (check.flagged) {
    tone = "flag";
    parts.push(check.verdict === "wrong" ? `Our check thinks this is wrong${sure}.`
      : check.verdict === "unchecked" ? "" : `Our check could not confirm this${sure}.`);
  } else if (check.verdict === "none") {
    parts.push("No factual claim.");
  } else {
    parts.push(`${check.rewritten ? "Rewritten and checked" : "Checked"}${sure}.`);
  }
  parts.push(why);
  if (check.edited) parts.push("Edited by you.");
  return { text: parts.filter(Boolean).join(" "), tone };
}

const scalar = (v) => v === null || ["string", "number", "boolean"].includes(typeof v);

function field(beatId, key, value, limit, editable) {
  const id = `beat-${beatId.replace(".", "-")}-${key}`;
  const attrs = { id, name: key, dir: "auto", disabled: !editable, "data-key": key };
  let input;
  if (key === "say") input = el("textarea", { ...attrs, class: "textarea", rows: "2", maxlength: limit || null });
  else if (NUMBERS.has(key)) input = el("input", { ...attrs, class: "input", type: "number", step: "any", min: "0" });
  else input = el("input", { ...attrs, class: "input", maxlength: limit || null });
  input.value = value ?? "";
  return el("div", { class: `field${key === "say" ? " span-2" : ""}` }, el("label", { class: "label", for: id, text: LABELS[key] || key }), input);
}

export function beatCard(beat, i, view, onRewrite) {
  const { text, tone } = verdict(beat.check);
  // Non-scalar fields (a story beat's shots) are the shot plan, not words to edit: no input, and collect()
  // never sends them, so the server keeps the originals instead of choking on "[object Object]".
  const keys = Object.keys(beat).filter((k) => !["id", "kind", "check"].includes(k) && scalar(beat[k]));
  keys.sort((a, b) => (a === "say" ? -1 : b === "say" ? 1 : 0));
  const rewrite = el("button", { type: "button", class: "btn btn--ghost btn--sm", "data-track": "review-rewrite",
    disabled: !view.editable || !view.rewrites_left, text: "Rewrite this beat" });
  rewrite.addEventListener("click", () => onRewrite(beat.id, rewrite));
  return el("li", { class: "beat", "data-beat": beat.id, "data-tone": tone },
    el("p", { class: "beat__n", text: String(i + 1).padStart(2, "0") }),
    el("div", { class: "beat__body" },
      el("div", { class: "options" }, keys.map((k) => field(beat.id, k, beat[k], view.limits?.[k], view.editable))),
      el("p", { class: `beat__check beat__check--${tone}`, text }),
      el("div", { class: "cluster" }, rewrite)));
}

export function collect(box) {
  const beats = [...box.querySelectorAll("[data-beat]")].map((li) => {
    const out = { id: li.dataset.beat };
    li.querySelectorAll("[data-key]").forEach((input) => {
      out[input.dataset.key] = NUMBERS.has(input.dataset.key) ? Number(input.value) : input.value;
    });
    return out;
  });
  const heading = {};
  box.querySelectorAll("[data-review-heading] [data-key]").forEach((input) => { heading[input.dataset.key] = input.value; });
  return { beats, heading };
}

async function draw(root, box, jobId, refresh) {
  const id = encodeURIComponent(jobId);
  const state = box.querySelector("[data-review-state]");
  let view;
  try {
    view = await api(`/api/jobs/${id}/script`);
  } catch (err) {
    box.hidden = false;
    const retry = el("button", { type: "button", class: "btn btn--ghost btn--sm", text: "Retry" });
    retry.addEventListener("click", () => draw(root, box, jobId, refresh));
    state.replaceChildren(el("span", { text: err.message }), " ", retry);
    box.querySelector("[data-review-render]").closest(".cluster").hidden = true;
    return;
  }
  box.querySelector("[data-review-render]").closest(".cluster").hidden = false;
  let dirty = false;
  const head = box.querySelector("[data-review-heading]");
  head.replaceChildren(el("div", { class: "options" }, Object.entries(view.heading || {})
    .map(([k, v]) => field("heading", k, v, view.limits?.[k], view.editable))));
  const list = box.querySelector("[data-review-beats]");
  const save = async () => {
    if (!dirty) return true;
    try {
      await api(`/api/jobs/${id}/script`, { method: "PUT", body: collect(box) });
      dirty = false;
      state.textContent = "Saved.";
      return true;
    } catch (err) {
      state.textContent = err.message;
      return false;
    }
  };
  const onRewrite = async (beatId, button) => {
    await busy(button, async () => {
      if (!(await save())) return;
      try {
        await api(`/api/jobs/${id}/script/rewrite`, { method: "POST", body: { beat: beatId } });
        drawn = "";
        refresh();
      } catch (err) {
        state.textContent = err.message;
      }
    });
  };
  list.replaceChildren(...view.beats.map((b, i) => beatCard(b, i, view, onRewrite)));
  box.addEventListener("input", () => {
    dirty = true;
    state.textContent = "Not saved yet";
  });

  const q = view.quote;
  box.querySelector("[data-review-cost]").textContent = minutes(q.credits);
  const balance = box.querySelector("[data-review-balance]");
  balance.textContent = q.funding === "free"
    ? `From your free tier (${minutes(q.free.minutes)} left). Charged only when the video is made.`
    : q.funding ? `You have ${minutes(q.balance)}. Charged only when the video is made; nothing if it fails.`
      : `You have ${minutes(q.balance)}: not enough.`;
  if (!q.funding) balance.append(" ", el("a", { href: "/app/billing", "data-track": "review-billing", text: "Buy minutes" }));
  const flags = box.querySelector("[data-review-flags]");
  const accept = box.querySelector("[data-review-accept]");
  flags.hidden = accept.hidden = !view.flags;
  flags.textContent = `${plural(view.flags, "fact", "facts")} our check could not confirm ${view.flags === 1 ? "is" : "are"} marked. Fix ${view.flags === 1 ? "it" : "them"}, rewrite the beat, or keep ${view.flags === 1 ? "it" : "them"} if you know ${view.flags === 1 ? "it is" : "they are"} right.`;
  box.querySelector("[data-review-accept-text]").textContent = `I checked the ${plural(view.flags, "flagged fact", "flagged facts")}`;
  const render = box.querySelector("[data-review-render]");
  render.disabled = !view.editable || !q.funding;
  box.querySelector("[data-review-save]").onclick = (e) => busy(e.currentTarget, save);
  render.onclick = (e) => busy(e.currentTarget, async () => {
    const accepted = box.querySelector("[data-review-accept-box]").checked;
    if (view.flags && !accepted) {
      state.textContent = "Tick the box to say you checked the flagged facts.";
      return;
    }
    if (!(await save())) return;
    try {
      await api(`/api/jobs/${id}/confirm`, { method: "POST", body: { accept_flags: accepted } });
      drawn = "";
      refresh();
    } catch (err) {
      state.textContent = err.message;
    }
  });
  const rewrites = view.rewrites_left;
  state.textContent = view.editable ? `${plural(rewrites, "beat rewrite", "beat rewrites")} left.` : "";
  box.hidden = false;
}

/** Called with the job on every poll; draws the review once each time the job enters it. */
export function motionReview(root, job, refresh) {
  if (!wired) {
    wired = true;
    root.querySelectorAll("[data-motion-remake]").forEach((button) => button.addEventListener("click", (e) => busy(e.currentTarget, async () => {
      try {
        const copy = await api(`/api/jobs/${encodeURIComponent(job.id)}/remake`, { method: "POST" });
        location.assign(`/app/jobs/${encodeURIComponent(copy.id)}`);
      } catch (err) {
        fail(err);
      }
    })));
  }
  const again = FINAL.includes(job.status) && job.error?.code !== "script_failed";
  root.querySelectorAll("[data-motion-remake]").forEach((button) => { button.hidden = !again; });
  const box = root.querySelector("[data-motion-review]");
  if (job.status !== "review") {
    box.hidden = true;
    drawn = "";
    return;
  }
  if (drawn === job.id) return;
  drawn = job.id;
  draw(root, box, job.id, refresh).catch((err) => {
    drawn = "";
    fail(err);
  });
}
