// Direction E (templates/redesign/e.html). The hero's Short plays muted, on a loop, only while it is on screen; it
// starts paused under reduced motion or Save-Data (nothing downloads until asked), and its buttons pause or play it
// and turn its sound on or off (a browser never starts a video with sound by itself); it waits while a modal (the
// trailer) is open. "Or join with email" goes to the form at #join and puts the cursor in it.

const video = document.querySelector("[data-e-video]");
const button = document.querySelector("[data-e-play]");
let held = false; // the trailer is open: the Short waits
let sync = () => {};

if (video && button) {
  const label = button.querySelector("[data-e-play-label]");
  const sound = document.querySelector("[data-e-sound]");
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches || Boolean(navigator.connection?.saveData);
  let wanted = !calm; // the visitor's choice once they press a button
  let visible = true; // a press before the observer's first answer is on a Short in view

  const show = (playing) => {
    button.setAttribute("aria-label", playing ? "Pause the Short" : "Play the Short");
    button.classList.toggle("is-playing", playing);
    if (label) label.textContent = playing ? "Pause" : "Play";
  };

  sync = () => {
    if (wanted && visible && !held) {
      video.play().then(() => show(true), () => show(false));
    } else {
      video.pause();
      show(false);
    }
  };

  button.addEventListener("click", () => {
    wanted = video.paused;
    sync();
  });
  sound?.addEventListener("click", () => {
    video.muted = !video.muted;
    sound.setAttribute("aria-pressed", String(!video.muted));
    if (!video.muted) wanted = true; // asking for the sound is asking for the Short
    sync();
  });
  // after the page has loaded, so the Short never competes with the first screen for the network
  const watch = () => new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    sync();
  }, { threshold: 0.25 }).observe(video);
  if (document.readyState === "complete") watch();
  else addEventListener("load", watch, { once: true });
}

// The trailer is the site's modal (site.js, partials/media_modal.html); the Short waits while one is open.
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-modal-open]")) return;
  held = true;
  sync();
});
document.querySelectorAll("dialog").forEach((d) => d.addEventListener("close", () => {
  held = false;
  sync();
}));

document.querySelectorAll("[data-e-email]").forEach((link) => {
  link.addEventListener("click", () => {
    requestAnimationFrame(() => document.querySelector("#join input[type=email]")?.focus({ preventScroll: true }));
  });
});
