// /app/new's top choice: Shorts from a video or long highlights (app-new.js's form, through its own output choice),
// or "Prompt to video": its own form, a prompt and a few choices in, a job that writes and fact-checks the script
// (docs/saas/motion-product.md). Its price comes from the API's own quote (POST /api/jobs/estimate, output motion).
import { api, busy, minutes } from "./api.js";

const $ = (sel) => document.querySelector(sel);
const videoForm = $("[data-new-form]");
const motionForm = $("[data-motion-form]");
const hint = $("[data-make-hint]");

function show(make) {
  const motion = make === "motion";
  if (motionForm) motionForm.hidden = !motion;
  videoForm.hidden = motion;
  hint.textContent = hint.dataset[make];
  ["[data-make-title]", "[data-make-sub]"].forEach((sel) => {
    const node = $(sel);
    node.textContent = node.dataset[motion ? "motion" : "video"];
  });
  if (!motion && videoForm.elements.output.value !== make) {
    videoForm.querySelector(`input[name="output"][value="${make}"]`).checked = true;
    videoForm.querySelector(`input[name="output"][value="${make}"]`).dispatchEvent(new Event("change"));
  }
  if (motion) quote();
}

document.querySelectorAll('input[name="make"]').forEach((radio) => {
  radio.addEventListener("change", () => show(radio.value));
});

/* ---- Prompt to video ---------------------------------------------------------------------------- */

let asked = 0;

/** The exact price for the length chosen, and whether the balance covers it, as the API works it out. */
async function quote() {
  if (!motionForm) return;
  const seconds = Number(motionForm.elements.seconds.value);
  $("[data-motion-length]").textContent = `About ${seconds} s`;
  const n = ++asked;
  try {
    const q = await api("/api/jobs/estimate", { method: "POST", body: { output: "motion", seconds } });
    if (n !== asked) return;
    $("[data-motion-cost]").textContent = minutes(q.credits);
    const free = q.free && q.funding === "free" ? ` (free: ${minutes(q.free.minutes)})` : "";
    $("[data-motion-balance]").textContent = `${minutes(q.balance ?? 0)}${free}`;
    const short = $("[data-motion-short]");
    short.textContent = q.ok ? "" : q.message || "";
    short.hidden = q.ok;
    $("[data-motion-submit]").disabled = !q.ok;
  } catch (err) {
    $("[data-motion-error]").textContent = err.message;
    $("[data-motion-cost]").textContent = "–";  // never a stale price over an enabled button
    $("[data-motion-submit]").disabled = true;
    const short = $("[data-motion-short]");
    short.textContent = err.message;
    short.hidden = false;
  }
}

function syncVoices() {
  const lang = motionForm.elements.language.value;
  const select = motionForm.elements.voice;
  const mine = [...select.options].filter((o) => o.dataset.lang === lang);
  [...select.options].forEach((o) => {
    o.hidden = o.dataset.lang !== lang;
    o.disabled = o.hidden;
  });
  if (!mine.includes(select.selectedOptions[0])) select.value = mine[0]?.value || "";
}

function syncBlurb() {
  const picked = motionForm.querySelector('input[name="template"]:checked');
  $("[data-motion-template-blurb]").textContent = picked?.dataset.blurb || "";
}

if (motionForm) {
  const f = motionForm.elements;
  f.language.addEventListener("change", syncVoices);
  motionForm.querySelectorAll('input[name="template"]').forEach((r) => r.addEventListener("change", syncBlurb));
  motionForm.querySelectorAll('input[name="seconds"]').forEach((r) => r.addEventListener("change", quote));
  motionForm.querySelectorAll("[data-motion-ideas] button").forEach((chip) => {
    chip.addEventListener("click", () => {
      f.prompt.value = chip.textContent.trim();
      f.prompt.focus();
    });
  });
  motionForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = $("[data-motion-error]");
    out.textContent = "";
    const prompt = f.prompt.value.trim();
    if (prompt.length < 3) {
      out.textContent = "Say what the video is about first.";
      f.prompt.focus();
      return;
    }
    const options = { output: "motion", prompt, template: f.template.value, language: f.language.value,
      voice: f.voice.value, tone: f.tone.value, seconds: Number(f.seconds.value) };
    await busy($("[data-motion-submit]"), async () => {
      try {
        const job = await api("/api/jobs", { method: "POST", body: { options } });
        location.assign(`/app/jobs/${encodeURIComponent(job.id)}`);
      } catch (err) {
        out.textContent = err.message;
      }
    });
  });
  syncVoices();
  syncBlurb();
}

// Arriving for a video from a prompt (?make=motion&prompt=...), or with "Long highlights" kept from a reload.
const params = new URLSearchParams(location.search);
const start = params.get("make") === "motion" && motionForm ? "motion"
  : videoForm.elements.output.value === "highlights" ? "highlights" : "shorts";
if (start === "motion" && params.get("prompt")) motionForm.elements.prompt.value = params.get("prompt").slice(0, 300);
document.querySelector(`input[name="make"][value="${start}"]`).checked = true;
show(start);
