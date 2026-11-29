// The sign-in stage: landing D's film, moving. The still is the first paint; once the page has loaded (and the
// browser is idle) a short muted loop of the same film is laid over it. The loop starts on the still's own frame,
// so the moment it takes over cannot be seen. The pointer is a light grazing the film and a little parallax on it.
//
// What keeps the still instead: reduced motion, Save-Data or a 2G connection, a refused autoplay (iOS Low Power),
// a decode error, or turning the phone so the loop no longer matches the picture the CSS chose.

const calm = window.matchMedia("(prefers-reduced-motion: reduce)");
const portrait = window.matchMedia("(orientation: portrait)");
const fine = window.matchMedia("(hover: hover) and (pointer: fine)");

function frugal() {
  const c = navigator.connection;
  return Boolean(c && (c.saveData || /(^|-)2g$/.test(c.effectiveType || "")));
}

function whenIdle(fn) {
  const go = () => (window.requestIdleCallback ? window.requestIdleCallback(fn, { timeout: 1200 }) : window.setTimeout(fn, 250));
  if (document.readyState === "complete") go();
  else window.addEventListener("load", go, { once: true });
}

function loop(film, cam) {
  const tall = portrait.matches;
  const src = tall ? film.dataset.filmPhone : film.dataset.filmDesk;
  if (!src) return;
  const video = document.createElement("video");
  video.className = "auth__loop";
  video.muted = true;
  video.defaultMuted = true;
  video.loop = true;
  video.playsInline = true;
  video.preload = "auto";
  video.disablePictureInPicture = true;
  ["muted", "playsinline", "loop"].forEach((a) => video.setAttribute(a, ""));
  video.setAttribute("aria-hidden", "true");
  video.setAttribute("tabindex", "-1");
  const off = () => {
    film.dataset.film = "off";
    video.pause();
  };
  const show = () => {
    film.dataset.film = "on";
  };
  video.addEventListener("playing", () => {
    if (typeof video.requestVideoFrameCallback === "function") video.requestVideoFrameCallback(show);
    else window.setTimeout(show, 120);
  }, { once: true });
  video.addEventListener("error", () => {
    off();
    video.remove();
  }, { once: true });
  video.src = src;
  cam.append(video);
  const play = () => video.play().catch(() => {
    off();
  });
  play();
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) video.pause();
    else if (film.dataset.film === "on") play();
  });
  calm.addEventListener?.("change", (e) => e.matches && off());
  portrait.addEventListener?.("change", (e) => e.matches !== tall && off());
}

/** The pointer: a warm light where it rests, and the film leaning a few pixels away from it. */
function pointer(stage, cam, light) {
  if (!fine.matches || calm.matches) return;
  let tx = 0;
  let ty = 0;
  let x = 0;
  let y = 0;
  let raf = 0;
  const step = () => {
    x += (tx - x) * 0.07;
    y += (ty - y) * 0.07;
    cam.style.setProperty("--px", `${x.toFixed(2)}px`);
    cam.style.setProperty("--py", `${y.toFixed(2)}px`);
    raf = Math.abs(tx - x) + Math.abs(ty - y) > 0.05 ? window.requestAnimationFrame(step) : 0;
  };
  stage.addEventListener("pointermove", (e) => {
    const box = stage.getBoundingClientRect();
    const nx = (e.clientX - box.left) / box.width - 0.5;
    const ny = (e.clientY - box.top) / box.height - 0.5;
    tx = nx * -22;
    ty = ny * -12;
    if (light) {
      light.style.setProperty("--lx", `${Math.round(e.clientX - box.left)}px`);
      light.style.setProperty("--ly", `${Math.round(e.clientY - box.top)}px`);
      stage.dataset.light = "on";
    }
    if (!raf) raf = window.requestAnimationFrame(step);
  });
  stage.addEventListener("pointerleave", () => {
    stage.dataset.light = "off";
    tx = 0;
    ty = 0;
    if (!raf) raf = window.requestAnimationFrame(step);
  });
}

export function filmStage(stage) {
  const film = stage?.querySelector("[data-auth-film]");
  const cam = film?.querySelector("[data-auth-cam]");
  if (!film || !cam) return;
  pointer(stage, cam, stage.querySelector("[data-auth-light]"));
  if (calm.matches || frugal()) return;
  whenIdle(() => loop(film, cam));
}
