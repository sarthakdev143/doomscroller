// /app/clips: every clip as a 9:16 frame (its poster, playing on hover), paged with the API's `next` cursor.
import { ago, api, busy } from "./api.js";
import { reel } from "./app-reel.js";
import "./app-shell.js";

const grid = document.querySelector("[data-clips]");
const more = document.querySelector("[data-clips-more]");
let cursor = null;
let first = true;

async function load() {
  const query = new URLSearchParams({ limit: "24" });
  if (cursor) query.set("before", cursor);
  try {
    const { clips, next } = await api(`/api/clips?${query}`);
    if (first) {
      grid.textContent = "";
      grid.removeAttribute("aria-busy");
      first = false;
      if (!clips.length) {
        grid.hidden = true;
        document.querySelector("[data-clips-empty]").hidden = false;
        document.querySelector("[data-clips-head-new]").hidden = true; // the empty state has its own way in
      }
    }
    clips.forEach((c) => grid.append(reel(c, { track: "clips-open", meta: ago(c.created_at) })));
    cursor = next;
    more.hidden = !next;
  } catch (err) {
    const out = document.querySelector("[data-clips-error]");
    out.textContent = `Couldn’t load your clips. ${err.message}`;
    out.hidden = false;
    grid.removeAttribute("aria-busy");
    if (first) grid.hidden = true;
  }
}

more.addEventListener("click", () => busy(more, load));
load();
