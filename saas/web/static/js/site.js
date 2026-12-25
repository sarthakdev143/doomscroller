// Behaviour shared by every page. Each feature binds to data attributes, so markup decides what is on.

/** Where a waitlist join leaves its result for /waitlist/thanks. */
export const RESULT_KEY = "ds_waitlist";

/** Headers for a state-changing fetch: the double-submit CSRF token, when the security layer set one.
 * Reviewer HIGH (2026-12-25): prod sets `__Host-csrf` (A-N1); read it first, then plain `csrf`. */
export function csrfHeaders() {
  const match = document.cookie.match(/(?:^|;\s*)(?:__Host-)?csrf=([^;]+)/);
  return match ? { "X-CSRF-Token": decodeURIComponent(match[1]) } : {};
}

/** A custom analytics event. t.js may be absent (ad blockers), so this never throws. */
export function track(name, props = {}) {
  try {
    if (typeof window.dsTrack === "function") window.dsTrack(name, props);
  } catch (_) {
    /* analytics must never break the page */
  }
}

/** A short status message at the bottom of the screen, announced to screen readers. */
export function toast(message, kind = "info", ms = 3200) {
  const host = document.querySelector("[data-toasts]");
  if (!host) return;
  const el = document.createElement("div");
  el.className = `toast${kind === "error" ? " toast--error" : ""}`;
  el.textContent = message;
  host.append(el);
  setTimeout(() => el.remove(), ms);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    // Clipboard API needs a secure context; fall back to a selection copy.
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.className = "visually-hidden";
    document.body.append(area);
    area.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_) {
      ok = false;
    }
    area.remove();
    return ok;
  }
}

/** Keep a referral code from ?ref= for the waitlist form, even if the visitor wanders first. */
function rememberReferral() {
  const ref = new URLSearchParams(location.search).get("ref");
  if (!ref) return;
  try {
    localStorage.setItem("ds_ref", ref.slice(0, 64));
  } catch (_) {
    /* private mode: the server already rendered it into the form */
  }
}

/** Where this visit started: the first page (with its UTM tags) and the site that sent the visitor.
 *  Kept for the tab's session, so joining from /pricing still credits the original campaign. */
export const LANDING_KEY = "ds_landing";

function rememberLanding() {
  try {
    if (sessionStorage.getItem(LANDING_KEY)) return;
    sessionStorage.setItem(LANDING_KEY, JSON.stringify({
      page_url: location.href.slice(0, 2000),
      referrer: document.referrer.slice(0, 2000),
    }));
  } catch (_) {
    /* storage blocked: the join sends the current page instead */
  }
}

export function landing() {
  try {
    const stored = JSON.parse(sessionStorage.getItem(LANDING_KEY) || "null");
    if (stored && typeof stored.page_url === "string") return stored;
  } catch (_) {
    /* fall through */
  }
  return { page_url: location.href.slice(0, 2000), referrer: document.referrer.slice(0, 2000) };
}

function header() {
  const bar = document.querySelector("[data-site-header]");
  if (!bar) return;
  const onScroll = () => bar.setAttribute("data-scrolled", String(window.scrollY > 8));
  onScroll();
  window.addEventListener("scroll", onScroll, { passive: true });

  const toggle = bar.querySelector("[data-menu-toggle]");
  if (!toggle) return;
  const setOpen = (open) => {
    bar.setAttribute("data-menu", open ? "open" : "closed");
    toggle.setAttribute("aria-expanded", String(open));
  };
  toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
  bar.querySelectorAll(".site-nav__links a").forEach((a) => a.addEventListener("click", () => setOpen(false)));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && toggle.getAttribute("aria-expanded") === "true") {
      setOpen(false);
      toggle.focus();
    }
  });
}

/** A header's way in ([data-head-cta], hidden by site.css) shows once the hero's own ([data-hero-cta]) is off screen,
 *  so the two never sit on one screen. Where the browser cannot tell, it simply shows. */
function headerCta() {
  const head = document.querySelectorAll("[data-head-cta]");
  const hero = document.querySelector("[data-hero-cta]");
  if (!head.length) return;
  const show = (on) => head.forEach((a) => a.classList.toggle("is-on", on));
  if (!hero || !("IntersectionObserver" in window)) {
    show(true);
    return;
  }
  new IntersectionObserver((entries) => show(!entries[entries.length - 1].isIntersecting)).observe(hero);
}

/** [data-reveal] sections rise in once as they come into view (site.css); never under reduced motion. */
function reveal() {
  const items = document.querySelectorAll("[data-reveal]");
  if (!items.length || !("IntersectionObserver" in window)) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const io = new IntersectionObserver((entries) => {
    entries.forEach((e) => {
      if (!e.isIntersecting) return;
      e.target.classList.add("is-in");
      io.unobserve(e.target);
    });
  }, { rootMargin: "0px 0px -6% 0px" });
  items.forEach((el) => {
    if (el.getBoundingClientRect().top < window.innerHeight) el.classList.add("is-in"); // on the first screen: no rise
    else io.observe(el);
  });
  document.documentElement.classList.add("reveal-on");
}

/** WAI-ARIA tabs: arrow keys move between tabs, Home/End jump. */
function tabs() {
  document.querySelectorAll("[data-tabs]").forEach((root) => {
    const list = Array.from(root.querySelectorAll('[role="tab"]'));
    const select = (tab, focus) => {
      list.forEach((t) => {
        const on = t === tab;
        t.setAttribute("aria-selected", String(on));
        t.tabIndex = on ? 0 : -1;
        const panel = document.getElementById(t.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      });
      if (focus) tab.focus();
    };
    list.forEach((tab, i) => {
      tab.addEventListener("click", () => select(tab, false));
      tab.addEventListener("keydown", (e) => {
        const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: list.length - 1 }[e.key];
        if (next === undefined) return;
        e.preventDefault();
        select(list[(next + list.length) % list.length], true);
      });
    });
  });
}

/** [data-copy="#id"] copies that element's value or text. */
function copyButtons() {
  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-copy]");
    if (!btn) return;
    const target = document.querySelector(btn.getAttribute("data-copy"));
    if (!target) return;
    const text = "value" in target && target.value !== undefined ? target.value : target.textContent;
    const ok = await copyText(text.trim());
    toast(ok ? "Copied." : "Could not copy. Select the text and copy it yourself.", ok ? "info" : "error");
    if (ok) {
      const label = btn.textContent;
      btn.textContent = "Copied";
      setTimeout(() => (btn.textContent = label), 1600);
    }
  });
}

/** Open a modal <dialog>: its media load only now (video[data-src], with data-src-portrait for a tall screen, and
 *  their posters), a video[data-play-on-open] starts, and every medium in it pauses when it closes. */
function openModal(dialog) {
  dialog.querySelectorAll("video[data-src]").forEach((v) => {
    if (v.getAttribute("src")) return;
    const tall = Boolean(v.dataset.srcPortrait) && window.matchMedia("(max-aspect-ratio: 3 / 4)").matches;
    const poster = tall ? v.dataset.posterPortrait : v.dataset.poster;
    if (poster) v.poster = poster;
    v.src = tall ? v.dataset.srcPortrait : v.dataset.src;
  });
  if (!dialog.dataset.modalReady) {
    dialog.dataset.modalReady = "1";
    dialog.addEventListener("close", () => dialog.querySelectorAll("video, audio").forEach((m) => m.pause()));
  }
  dialog.showModal();
  dialog.querySelector("video[data-play-on-open]")?.play().catch(() => {}); // a refused start leaves the controls
}

/** Native <dialog> modals, one pattern for every page: [data-modal-open="#id"] opens it (the browser keeps focus
 *  inside and Esc closes it, handing focus back to the opener), [data-modal-close] closes it, and so does a click on
 *  the backdrop of a [data-modal-backdrop] dialog. An opener that needs a script starts hidden and shows here. */
function modals() {
  if (typeof HTMLDialogElement !== "function") return;
  document.querySelectorAll("[data-modal-open][hidden]").forEach((b) => {
    b.hidden = false;
  });
  document.addEventListener("click", (e) => {
    const opener = e.target.closest("[data-modal-open]");
    if (opener) {
      const dialog = document.querySelector(opener.getAttribute("data-modal-open"));
      if (dialog && typeof dialog.showModal === "function") openModal(dialog);
      return;
    }
    const closer = e.target.closest("[data-modal-close]");
    if (closer) {
      closer.closest("dialog")?.close();
      return;
    }
    const d = e.target;
    if (d instanceof HTMLDialogElement && d.open && d.hasAttribute("data-modal-backdrop")) {
      const r = d.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if (!inside) d.close();
    }
  });
}

/** "Cookie settings" reopens the consent choice (consent.js or t.js), else explains on /cookies. */
function consentLinks() {
  document.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-consent-open]");
    if (!btn) return;
    if (window.dsConsent && typeof window.dsConsent.open === "function") {
      window.dsConsent.open();
    } else {
      location.href = "/cookies#choices";
    }
  });
}

// Page modules import "./site.js" while the page also loads "site.js?v=<hash>": two URLs, so this module
// can be evaluated twice. Bind the page behaviour once.
if (!window.__dsSiteReady) {
  window.__dsSiteReady = true;
  rememberLanding();
  rememberReferral();
  header();
  headerCta();
  reveal();
  tabs();
  copyButtons();
  modals();
  consentLinks();
}
