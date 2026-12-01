// Direction E (templates/redesign/e.html). The hero's Short plays muted, on a loop, only while it is on screen; it
// starts paused under reduced motion or Save-Data (nothing downloads until asked), and its button pauses or plays it.
// "Or join with email" goes to the form at #join and puts the cursor in it.

const video = document.querySelector("[data-e-video]");
const button = document.querySelector("[data-e-play]");

if (video && button) {
  const label = button.querySelector("[data-e-play-label]");
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches || Boolean(navigator.connection?.saveData);
  let wanted = !calm; // the visitor's choice once they press the button
  let visible = true; // a press before the observer's first answer is on a Short in view

  const show = (playing) => {
    button.setAttribute("aria-label", playing ? "Pause the Short" : "Play the Short");
    button.classList.toggle("is-playing", playing);
    if (label) label.textContent = playing ? "Pause" : "Play";
  };

  const sync = () => {
    if (wanted && visible) {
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
  // after the page has loaded, so the Short never competes with the first screen for the network
  const watch = () => new IntersectionObserver((entries) => {
    visible = entries[entries.length - 1].isIntersecting;
    sync();
  }, { threshold: 0.25 }).observe(video);
  if (document.readyState === "complete") watch();
  else addEventListener("load", watch, { once: true });
}

document.querySelectorAll("[data-e-email]").forEach((link) => {
  link.addEventListener("click", () => {
    requestAnimationFrame(() => document.querySelector("#join input[type=email]")?.focus({ preventScroll: true }));
  });
});
