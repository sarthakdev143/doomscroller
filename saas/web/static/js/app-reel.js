// A finished Short as a 9:16 frame: its poster, and the clip itself playing muted while a pointer rests on it.
// On a touch screen there is no hover, so the page hands `link.media` to followView (app-media.js), which plays
// the one most in view. The poster's colours glow under the frame while it plays. Used by the dashboard and the
// clips page.
import { clock, el } from "./api.js";
import { calm, canHover, playOne, shortVideo } from "./app-media.js";

/** `href: null` makes a frame that is not a link (an example): a tap or Enter plays it, on any device. */
export function reel(clip, { track = "clip-open", meta = "", href, credit = "" } = {}) {
  const frame = el("span", { class: "reel__frame" });
  const glow = el("img", { class: "reel__glow", src: clip.thumbnail_url, alt: "", loading: "lazy", decoding: "async", "aria-hidden": "true" });
  const img = el("img", { class: "reel__poster", src: clip.thumbnail_url, alt: "", loading: "lazy", decoding: "async" });
  img.addEventListener("error", () => {
    glow.remove();
    img.replaceWith(el("span", { class: "thumb-fallback", text: "No preview" }));
  });
  frame.append(img, el("span", { class: "reel__dur", text: clock(clip.duration_s) }));
  if (clip.score !== null && clip.score !== undefined) {
    // The clip's 0-100 (app/clipper/scoring.py), with its reason for a pointer or a screen reader.
    frame.append(el("span", { class: "reel__score", text: String(clip.score), title: clip.score_reason || null,
      "aria-label": `Score ${clip.score}` }));
  }
  const title = el("span", { class: "reel__title", text: clip.title || `Clip ${(clip.index ?? 0) + 1}` });
  const extra = [meta ? el("span", { class: "reel__meta", text: meta }) : null,
    credit ? el("span", { class: "reel__credit", text: credit }) : null];
  const body = [el("span", { class: "reel__stage" }, glow, frame), title, ...extra];
  const link = href === null
    ? el("button", { class: "reel", type: "button", "data-track": track, "aria-label": `Play: ${clip.title}` }, body)
    : el("a", { class: "reel", href: href || `/app/jobs/${encodeURIComponent(clip.job_id)}#clip-${clip.id}`, "data-track": track },
      body);

  let video = null;
  const play = () => {
    if (!clip.video_url) return;
    if (!video) {
      video = shortVideo(clip.video_url, clip.thumbnail_url);
      video.preload = "auto";
      video.addEventListener("playing", () => link.classList.add("is-playing"));
      video.addEventListener("error", () => {
        video?.remove();
        video = null;
        link.classList.remove("is-playing");
      }, { once: true });
      frame.insertBefore(video, frame.lastChild);
    }
    video.currentTime = 0;
    playOne(video);
  };
  const stop = () => {
    link.classList.remove("is-playing");
    video?.pause();
  };
  if (canHover && !calm() && clip.video_url) {
    let timer = 0;
    link.addEventListener("pointerenter", () => {
      timer = window.setTimeout(play, 140);
    });
    link.addEventListener("pointerleave", () => {
      window.clearTimeout(timer);
      stop();
    });
    link.addEventListener("focus", () => {
      if (link.matches(":focus-visible")) play();
    });
    link.addEventListener("blur", stop);
  }
  if (href === null && clip.video_url) {
    link.addEventListener("click", () => (link.classList.contains("is-playing") ? stop() : play()));
  }
  link.media = clip.video_url ? { node: link, start: play, stop } : null;
  return link;
}
