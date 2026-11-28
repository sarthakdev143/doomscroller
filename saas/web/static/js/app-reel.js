// A finished Short as a 9:16 frame: its poster, and on a pointer that can hover, the clip itself playing muted
// while the pointer rests on it. Used by the dashboard's shelf and the clips page.
import { clock, el } from "./api.js";

const canHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** `href: null` makes a frame that is not a link (an example): a tap or Enter plays it, on any device. */
export function reel(clip, { track = "clip-open", meta = "", href, credit = "" } = {}) {
  const frame = el("span", { class: "reel__frame" });
  const img = el("img", { src: clip.thumbnail_url, alt: "", loading: "lazy", decoding: "async" });
  img.addEventListener("error", () => img.replaceWith(el("span", { class: "thumb-fallback", text: "No preview" })));
  frame.append(img, el("span", { class: "reel__dur", text: clock(clip.duration_s) }));
  const title = el("span", { class: "reel__title", text: clip.title || `Clip ${(clip.index ?? 0) + 1}` });
  const extra = [meta ? el("span", { class: "reel__meta", text: meta }) : null,
    credit ? el("span", { class: "reel__credit", text: credit }) : null];
  const link = href === null
    ? el("button", { class: "reel", type: "button", "data-track": track, "aria-label": `Play: ${clip.title}` }, frame, title, extra)
    : el("a", { class: "reel", href: href || `/app/jobs/${encodeURIComponent(clip.job_id)}#clip-${clip.id}`, "data-track": track },
      frame, title, extra);

  let video = null;
  const play = () => {
    if (!video) {
      video = el("video", { muted: true, loop: true, playsinline: true, preload: "auto", "aria-hidden": "true" });
      video.muted = true;
      video.src = clip.video_url;
      frame.insertBefore(video, frame.lastChild);
    }
    video.currentTime = 0;
    video.play().then(() => link.classList.add("is-playing")).catch(() => {});
  };
  const stop = () => {
    link.classList.remove("is-playing");
    video?.pause();
  };
  if (canHover && !calm && clip.video_url) {
    let timer = 0;
    link.addEventListener("pointerenter", () => {
      timer = window.setTimeout(play, 140);
    });
    link.addEventListener("pointerleave", () => {
      window.clearTimeout(timer);
      stop();
    });
  }
  if (href === null && clip.video_url) {
    link.addEventListener("click", () => (link.classList.contains("is-playing") ? stop() : play()));
  }
  return link;
}
