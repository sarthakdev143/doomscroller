// /app/clips: every clip as a 9:16 frame (its poster, playing on hover, or on a phone the one most in view), paged
// with the API's `next` cursor. With nothing cut yet, the sample deck shows what will land here.
import { ago, api, busy, el } from "./api.js";
import { deck, sampleShorts } from "./app-deck.js";
import { followView } from "./app-media.js";
import { reel } from "./app-reel.js";
import "./app-shell.js";

const grid = document.querySelector("[data-clips]");
const more = document.querySelector("[data-clips-more]");
let cursor = null;
let first = true;
let stopFollowing = () => {};
const shown = [];

/** A failed request is not an empty one: say it failed, and offer the way back. */
function retryButton() {
  const b = el("button", { class: "link-btn", type: "button", text: "Retry" });
  b.addEventListener("click", () => load());
  return b;
}

async function showSamples() {
  const items = await sampleShorts();
  if (!items.length) return;
  deck(document.querySelector("[data-clips-deck]"), items, {
    glow: document.querySelector("[data-clips-glow]"),
    track: "clips-sample",
    onFront: (item) => {
      document.querySelector("[data-clips-deck-title]").textContent = item.title;
      document.querySelector("[data-clips-deck-credit]").textContent = ["A sample Short.", item.credit].filter(Boolean).join(" ");
    },
  });
}

async function load() {
  const query = new URLSearchParams({ limit: "24" });
  if (cursor) query.set("before", cursor);
  try {
    const { clips, next } = await api(`/api/clips?${query}`);
    document.querySelector("[data-clips-error]").hidden = true;
    if (first) {
      grid.hidden = false;
      grid.textContent = "";
      grid.removeAttribute("aria-busy");
      first = false;
      if (!clips.length) {
        grid.hidden = true;
        document.querySelector("[data-clips-empty]").hidden = false;
        document.querySelector("[data-clips-head-new]").hidden = true; // the empty state has its own way in
        showSamples();
      }
    }
    // A clip made in several formats is one card: its other frames are named on it and open from its job.
    const others = new Map();
    clips.filter((c) => c.primary_id).forEach((c) => {
      others.set(c.primary_id, [...(others.get(c.primary_id) || []), c.aspect]);
    });
    clips.filter((c) => !c.primary_id || !clips.some((p) => p.id === c.primary_id)).forEach((c) => {
      const formats = others.has(c.id) ? [c.aspect || "9:16", ...others.get(c.id)].join(" · ") : "";
      const r = reel(c, { track: "clips-open", meta: [ago(c.created_at), formats].filter(Boolean).join(" · ") });
      grid.append(r);
      if (r.media) shown.push(r.media);
    });
    stopFollowing();
    stopFollowing = followView(shown);
    cursor = next;
    more.hidden = !next;
  } catch (err) {
    const out = document.querySelector("[data-clips-error]");
    out.textContent = `Couldn’t load your clips. ${err.message} `;
    out.append(retryButton());
    out.hidden = false;
    grid.removeAttribute("aria-busy");
    if (first) grid.hidden = true;
  }
}

more.addEventListener("click", () => busy(more, load));
load();
