// The deck: up to three Shorts fanned out like phones on a table. The front one plays (muted) and throws its own
// light on the page; tap a side one, swipe, or use the arrow keys to bring another forward; the sound button
// unmutes the front one. A new account's deck is the three Shorts this product cut from a MrBeast video; an
// account with clips gets its own latest three.
import { clock, el } from "./api.js";
import { ambient, calm, playOne, shortVideo } from "./app-media.js";

const POS = ["front", "right", "left"];

let samplesOnce = null;

/** The three Shorts this product cut from a MrBeast video (landing D's media), as deck items. */
export function sampleShorts() {
  samplesOnce ||= fetch("/static/media/d/shorts.json", { credentials: "same-origin" })
    .then((res) => (res.ok ? res.json() : { shorts: [] }))
    .then(({ shorts }) => (shorts || []).map((s) => ({ title: s.title, duration: s.duration, credit: s.credit || "",
      poster: `/static/media/d/${s.poster}?v=${s.poster_v}`, video: `/static/media/d/${s.file}?v=${s.v}` })))
    .catch(() => []);
  return samplesOnce;
}

/**
 * @param {HTMLElement} root   the deck's box
 * @param {Array<{title:string, poster:string, video:string, duration:number, credit?:string}>} items
 * @param {{glow?: HTMLCanvasElement, onFront?: (item: object, i: number) => void, track?: string}} opts
 */
export function deck(root, items, { glow, onFront, track = "dash-deck" } = {}) {
  const list = items.slice(0, 3);
  root.textContent = "";
  if (!list.length) return null;
  const light = glow ? ambient(glow) : null;
  const off = new AbortController(); // every listener on long-lived nodes goes when the deck is destroyed
  let io = null;
  let front = 0;
  let sound = false;
  let swiped = false;
  let seen = !("IntersectionObserver" in window); // nothing loads or plays until the deck is on screen

  const cards = list.map((item, i) => {
    const img = el("img", { src: item.poster, alt: "", decoding: "async", draggable: "false" });
    img.addEventListener("error", () => img.replaceWith(el("span", { class: "thumb-fallback", text: "No preview" })));
    const card = el("button", { class: "deck__card", type: "button", "data-track": `${track}-card`,
      "aria-label": item.title || `Short ${i + 1}` }, img, el("span", { class: "deck__dur", text: clock(item.duration) }));
    card.addEventListener("click", () => {
      if (swiped) {
        swiped = false;
        return;
      }
      if (i !== front) bring(i);
      else toggle();
    });
    return { item, card, img, video: null };
  });

  const soundBtn = el("button", { class: "deck__sound", type: "button", "aria-pressed": "false",
    "data-track": `${track}-sound` }, el("span", { class: "deck__sound-icon", "aria-hidden": "true" }, el("i"), el("i"), el("i")),
  el("span", { class: "deck__sound-text", text: "Sound" }));
  const prev = el("button", { class: "deck__step deck__step--prev", type: "button", "aria-label": "Previous Short",
    "data-track": `${track}-prev` }, el("span", { "aria-hidden": "true" }));
  const next = el("button", { class: "deck__step deck__step--next", type: "button", "aria-label": "Next Short",
    "data-track": `${track}-next` }, el("span", { "aria-hidden": "true" }));
  const dots = el("span", { class: "deck__dots", "aria-hidden": "true" }, list.map(() => el("i")));
  const stage = el("div", { class: "deck__stage" }, cards.map((c) => c.card));
  const bar = el("div", { class: "deck__bar" }, list.length > 1 ? prev : null, dots, list.length > 1 ? next : null, soundBtn);
  root.append(stage, bar);
  root.dataset.count = String(list.length);

  function ensureVideo(c) {
    if (c.video || !c.item.video) return c.video;
    c.video = shortVideo(c.item.video, c.item.poster);
    c.video.preload = "auto";
    c.video.addEventListener("playing", () => c.card.classList.add("is-playing"));
    c.video.addEventListener("pause", () => c.card.classList.remove("is-playing"));
    c.video.addEventListener("error", () => {
      c.video?.remove();
      c.video = null;
      c.card.classList.remove("is-playing");
    }, { once: true });
    c.card.insertBefore(c.video, c.card.lastChild);
    return c.video;
  }

  function layout() {
    cards.forEach((c, i) => {
      const rel = (i - front + list.length) % list.length;
      c.card.dataset.pos = POS[rel] || "back";
      c.card.setAttribute("aria-current", rel === 0 ? "true" : "false");
      c.card.tabIndex = rel === 0 ? 0 : -1;
      if (rel !== 0 && c.video) {
        c.video.pause();
        c.video.muted = true;
      }
    });
    [...dots.children].forEach((d, i) => d.classList.toggle("is-on", i === front));
    const c = cards[front];
    if (!calm() && seen) {
      const v = ensureVideo(c);
      if (v) {
        v.muted = !sound;
        v.currentTime = 0;
        playOne(v);
        light?.follow(v);
      } else {
        light?.follow(c.img);
      }
    } else {
      light?.follow(c.img);
    }
    onFront?.(c.item, front);
  }

  function bring(i) {
    front = (i + list.length) % list.length;
    layout();
  }

  function toggle() {
    const v = cards[front].video;
    if (!v) {
      if (calm()) {
        const fresh = ensureVideo(cards[front]);
        if (fresh) {
          fresh.muted = !sound;
          playOne(fresh);
          light?.follow(fresh);
        }
      }
      return;
    }
    if (v.paused) playOne(v);
    else v.pause();
  }

  soundBtn.addEventListener("click", () => {
    sound = !sound;
    soundBtn.setAttribute("aria-pressed", String(sound));
    soundBtn.querySelector(".deck__sound-text").textContent = sound ? "Sound on" : "Sound";
    const v = cards[front].video || (sound ? ensureVideo(cards[front]) : null);
    if (v) {
      v.muted = !sound;
      if (sound && v.paused) playOne(v);
    }
  });
  prev.addEventListener("click", () => bring(front - 1));
  next.addEventListener("click", () => bring(front + 1));
  root.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    bring(front + (e.key === "ArrowRight" ? 1 : -1));
    cards[front].card.focus({ preventScroll: true });
  }, { signal: off.signal });

  // a swipe on the stage brings the next (or the previous) one forward
  let x0 = null;
  stage.addEventListener("pointerdown", (e) => {
    x0 = e.clientX;
  });
  stage.addEventListener("pointerup", (e) => {
    if (x0 === null) return;
    const dx = e.clientX - x0;
    x0 = null;
    if (Math.abs(dx) > 44 && list.length > 1) {
      swiped = true;
      window.setTimeout(() => {
        swiped = false;
      }, 400);
      bring(front + (dx < 0 ? 1 : -1));
    }
  });
  stage.addEventListener("pointercancel", () => {
    x0 = null;
  });

  // off screen, nothing plays; back in view, the front one carries on
  if ("IntersectionObserver" in window) {
    io = new IntersectionObserver(([e]) => {
      if (e.isIntersecting && !seen) {
        seen = true;
        layout();
        return;
      }
      const v = cards[front].video;
      if (!v) return;
      if (e.isIntersecting && !calm()) playOne(v);
      else v.pause();
    }, { threshold: 0.25 }).observe(root);
  }

  layout();
  return {
    bring,
    get front() {
      return front;
    },
    /** Stop everything this deck started: its videos (and their downloads), its light, its observers. */
    destroy() {
      off.abort();
      io?.disconnect();
      light?.stop();
      cards.forEach((c) => {
        if (!c.video) return;
        c.video.pause();
        c.video.removeAttribute("src");
        c.video.load();
      });
      root.textContent = "";
    },
  };
}
