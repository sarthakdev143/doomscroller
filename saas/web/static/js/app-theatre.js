// The running job, staged with the source's own picture (its thumbnail, or its title when an upload has none):
//   fetching      the picture arrives behind a scan line
//   transcribing  the sound runs along the bottom of it, a playhead listening, caption marks lighting up
//   selecting     the video laid out as a strip of tiles, a bracket moving along it, stopping, moving on
//   rendering     one vertical frame per clip asked for, in the framed layout the renderer uses (the picture at
//                 full width over a dimmed, zoomed copy of itself), filling as each is cut
// Only stage and progress come from the API; the motion between polls is the stage's own loop, and nothing here
// claims a word or a moment. The picture is a remote image (drawn with no referrer, never onto a canvas), or for an
// upload the frame the new-job page took from the file.
import { el } from "./api.js";

const ORDER = ["queued", "fetching", "transcribing", "selecting", "rendering", "done"];
const TILES = 14;
const BARS = 56;

/** A small deterministic random from the job id, so the waveform and tiles look the same on every poll. */
function seeded(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  return () => {
    h = Math.imul(h ^ (h >>> 15), 2246822507);
    h = Math.imul(h ^ (h >>> 13), 3266489909);
    return ((h ^= h >>> 16) >>> 0) / 4294967296;
  };
}

/** An upload has no thumbnail; the new-job page keeps a frame it took from the file, for this tab only. */
function uploadFrame(id) {
  try {
    const data = sessionStorage.getItem(`ds:frame:${id}`) || "";
    return /^data:image\/jpeg;base64,/.test(data) ? data : "";
  } catch (_) {
    return "";
  }
}

function picture(src, cls) {
  const img = el("img", { class: cls, src, alt: "", decoding: "async", referrerpolicy: "no-referrer", draggable: "false" });
  img.addEventListener("error", () => img.closest("[data-theatre]")?.setAttribute("data-picture", "none"), { once: true });
  return img;
}

export function theatre(box) {
  let built = false;
  let cuts = null;
  let count = 0;

  function build(job) {
    const src = /^https:\/\//.test(job.source?.thumbnail || "") ? job.source.thumbnail : uploadFrame(job.id);
    const rnd = seeded(job.id || "job");
    box.dataset.picture = src ? "yes" : "none";
    const title = job.source?.title || "Your video";

    const glow = el("div", { class: "theatre__glow" }, src ? picture(src, "") : null);

    const bars = el("span", { class: "theatre__wave" });
    for (let i = 0; i < BARS; i++) {
      const bar = el("i");
      const loud = 0.18 + 0.82 * Math.abs(Math.sin(i * 0.37 + rnd() * 2)) * (0.45 + 0.55 * rnd());
      bar.style.setProperty("--h", loud.toFixed(3));
      bar.style.setProperty("--d", `${Math.round(rnd() * -1400)}ms`);
      bar.style.setProperty("--t", `${Math.round(620 + rnd() * 700)}ms`);
      bars.append(bar);
    }
    const marks = el("span", { class: "theatre__marks" });
    for (let i = 0; i < 7; i++) {
      const m = el("i");
      m.style.setProperty("--w", `${Math.round(26 + rnd() * 70)}px`);
      m.style.setProperty("--d", `${i * 420}ms`);
      marks.append(m);
    }
    const screen = el("div", { class: "theatre__screen" },
      src ? picture(src, "theatre__src") : el("span", { class: "theatre__title", text: title }),
      el("span", { class: "theatre__scan" }), bars, marks, el("span", { class: "theatre__head" }));

    const tiles = el("div", { class: "theatre__strip" });
    for (let i = 0; i < TILES; i++) {
      const tile = el("span", { class: "theatre__tile" });
      if (src) {
        const img = picture(src, "");
        img.style.setProperty("--x", `${Math.round(rnd() * 100)}%`);
        img.style.setProperty("--y", `${Math.round(30 + rnd() * 40)}%`);
        img.style.setProperty("--z", (1.6 + rnd() * 1.4).toFixed(2));
        tile.append(img);
      }
      tile.style.setProperty("--i", String(i));
      tiles.append(tile);
    }
    tiles.append(el("span", { class: "theatre__bracket" }));

    cuts = el("div", { class: "theatre__cuts" });
    count = job.options?.clips === "auto" ? 5 : Math.max(1, Math.min(5, Number(job.options?.clips) || 3));
    for (let i = 0; i < count; i++) {
      const cut = el("span", { class: "tcut" },
        el("span", { class: "tcut__back" }, src ? picture(src, "") : null),
        el("span", { class: "tcut__pic" }, src ? picture(src, "") : null),
        el("span", { class: "tcut__words" }, el("i"), el("i"), el("i")),
        el("span", { class: "tcut__bar" }));
      cut.style.setProperty("--i", String(i));
      cut.style.setProperty("--n", String(count));
      cuts.append(cut);
    }
    box.style.setProperty("--n", String(count));
    box.append(glow, screen, tiles, cuts);
    built = true;
  }

  return {
    update(job) {
      if (!built) build(job);
      const stage = ORDER.includes(job.stage) ? job.stage : ORDER.includes(job.status) ? job.status : "queued";
      box.dataset.stage = stage;
      const p = Number(job.progress) || 0;
      // rendering: clip k starts at 0.4 + 0.55 * (k - 1) / n (app/clipper/standalone.py); those before it are cut
      const at = stage === "rendering" ? Math.max(0, Math.min(count - 1, Math.floor(((p - 0.4) / 0.55) * count))) : -1;
      [...(cuts?.children || [])].forEach((cut, i) => {
        cut.dataset.state = stage !== "rendering" ? "todo" : i < at ? "done" : i === at ? "now" : "todo";
      });
    },
  };
}
