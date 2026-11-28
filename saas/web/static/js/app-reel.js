// A finished Short as a 9:16 frame: its poster, and on a pointer that can hover, the clip itself playing muted
// while the pointer rests on it. Used by the dashboard's shelf and the clips page.
import { clock, el } from "./api.js";

const canHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export function reel(clip, { track = "clip-open", meta = "" } = {}) {
  const frame = el("div", { class: "reel__frame" });
  const img = el("img", { src: clip.thumbnail_url, alt: "", loading: "lazy", decoding: "async" });
  img.addEventListener("error", () => img.replaceWith(el("div", { class: "thumb-fallback", text: "No preview" })));
  frame.append(img, el("span", { class: "reel__dur", text: clock(clip.duration_s) }));
  const link = el("a", { class: "reel", href: `/app/jobs/${encodeURIComponent(clip.job_id)}#clip-${clip.id}`, "data-track": track },
    frame,
    el("p", { class: "reel__title", text: clip.title || `Clip ${(clip.index ?? 0) + 1}` }),
    meta ? el("p", { class: "reel__meta", text: meta }) : null);

  if (canHover && !calm && clip.video_url) {
    let video = null;
    let timer = 0;
    link.addEventListener("pointerenter", () => {
      timer = window.setTimeout(() => {
        if (!video) {
          video = el("video", { muted: true, loop: true, playsinline: true, preload: "auto", "aria-hidden": "true" });
          video.muted = true;
          video.src = clip.video_url;
          frame.insertBefore(video, frame.lastChild);
        }
        video.currentTime = 0;
        video.play().then(() => link.classList.add("is-playing")).catch(() => {});
      }, 140);
    });
    link.addEventListener("pointerleave", () => {
      window.clearTimeout(timer);
      link.classList.remove("is-playing");
      video?.pause();
    });
  }
  return link;
}
