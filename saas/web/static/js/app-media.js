// Shorts on the app's pages: muted inline players, one decoding at a time on a phone, playback that follows what
// is in view on a touch screen, and the light a playing Short throws on the page around it (its own colours, drawn
// small onto a canvas that the CSS blows up and blurs, the way a screen lights a dark room).

const calmQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
export const canHover = window.matchMedia("(hover: hover) and (pointer: fine)").matches;
export const calm = () => calmQuery.matches;

/** A Short as a muted, looping, inline video that never takes focus or offers picture-in-picture. */
export function shortVideo(src, poster = "") {
  const v = document.createElement("video");
  v.muted = true;
  v.defaultMuted = true;
  v.loop = true;
  v.playsInline = true;
  v.preload = "metadata";
  v.disablePictureInPicture = true;
  ["muted", "playsinline", "loop"].forEach((a) => v.setAttribute(a, ""));
  v.setAttribute("aria-hidden", "true");
  v.setAttribute("tabindex", "-1");
  if (poster) v.poster = poster;
  v.src = src;
  return v;
}

let current = null;

/** Play a video. On a phone the one that was playing pauses first: one decoder, one stream of bytes. */
export function playOne(video) {
  if (!canHover && current && current !== video && !current.paused) current.pause();
  current = video;
  const p = video.play();
  return p && p.catch ? p.catch(() => {}) : Promise.resolve();
}

/** On a touch screen, play whichever of `items` is most in view ({ node, start(), stop() }), and only that one. */
export function followView(items) {
  if (canHover || calm() || !("IntersectionObserver" in window) || !items.length) return () => {};
  const ratio = new Map();
  let on = null;
  const pick = () => {
    let best = null;
    let top = 0.6;
    items.forEach((it) => {
      const r = ratio.get(it.node) || 0;
      if (r > top) {
        top = r;
        best = it;
      }
    });
    if (best === on) return;
    on?.stop();
    on = best;
    on?.start();
  };
  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => ratio.set(e.target, e.isIntersecting ? e.intersectionRatio : 0));
    pick();
  }, { threshold: [0, 0.3, 0.6, 0.8, 1] });
  items.forEach((it) => io.observe(it.node));
  const away = () => (document.hidden ? on?.stop() : on?.start());
  document.addEventListener("visibilitychange", away);
  return () => {
    io.disconnect();
    document.removeEventListener("visibilitychange", away);
    on?.stop();
    on = null;
  };
}

/**
 * The light a Short throws. `canvas` is tiny (its width/height attributes, e.g. 18x32); follow(source) draws a
 * video every ~120 ms while it plays (every ~250 ms on a phone), or an image once. Same-origin sources only: a
 * remote image would taint the canvas, so the caller never passes one.
 */
export function ambient(canvas) {
  const ctx = canvas.getContext("2d", { alpha: false });
  const every = canHover ? 120 : 250;
  let src = null;
  let raf = 0;
  let last = 0;
  const draw = () => {
    try {
      ctx.drawImage(src, 0, 0, canvas.width, canvas.height);
      canvas.dataset.lit = "1";
    } catch (_) {
      /* not decoded yet, or not drawable: the last frame stays */
    }
  };
  const tick = (now) => {
    raf = 0;
    if (!(src instanceof HTMLVideoElement) || src.paused || document.hidden) return;
    if (now - last > every && src.readyState >= 2) {
      last = now;
      draw();
    }
    raf = window.requestAnimationFrame(tick);
  };
  const wake = () => {
    if (!raf) raf = window.requestAnimationFrame(tick);
  };
  const still = () => {
    if (src instanceof HTMLVideoElement && src.paused) draw();
  };
  return {
    /** Stop drawing and let go of the source (the deck calls this when it is rebuilt). */
    stop() {
      if (raf) window.cancelAnimationFrame(raf);
      raf = 0;
      if (src instanceof HTMLVideoElement) {
        src.removeEventListener("playing", wake);
        src.removeEventListener("loadeddata", still);
        src.removeEventListener("seeked", still);
      }
      src = null;
    },
    follow(next) {
      if (!next || next === src) return;
      if (src instanceof HTMLVideoElement) {
        src.removeEventListener("playing", wake);
        src.removeEventListener("loadeddata", still);
        src.removeEventListener("seeked", still);
      }
      src = next;
      if (src instanceof HTMLImageElement) {
        if (src.complete && src.naturalWidth) draw();
        else src.addEventListener("load", draw, { once: true });
        return;
      }
      src.addEventListener("playing", wake);
      src.addEventListener("loadeddata", still);
      src.addEventListener("seeked", still);
      if (src.readyState >= 2) draw();
      if (!src.paused) wake();
    },
  };
}
