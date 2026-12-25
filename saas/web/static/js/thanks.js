// /waitlist/thanks: the result of joining (sessionStorage) or a lookup by referral code (?code=).
import { RESULT_KEY, track } from "./site.js";

const root = document.querySelector("[data-thanks]");

function show(state) {
  root.querySelectorAll("[data-thanks-state]").forEach((el) => {
    el.hidden = el.getAttribute("data-thanks-state") !== state;
  });
  const busy = root.querySelector('[data-thanks-state="loading"]');
  if (busy) busy.setAttribute("aria-busy", String(state === "loading"));
}

function stored() {
  try {
    return JSON.parse(sessionStorage.getItem(RESULT_KEY) || "null");
  } catch (_) {
    return null;
  }
}

function shareLinks(url) {
  const brand = root.dataset.brand || "";
  const text = `I’m on the waitlist for ${brand}. It turns long videos into finished Shorts. Join with my link:`;
  const enc = encodeURIComponent;
  const targets = {
    x: `https://twitter.com/intent/tweet?text=${enc(text)}&url=${enc(url)}`,
    whatsapp: `https://wa.me/?text=${enc(`${text} ${url}`)}`,
    linkedin: `https://www.linkedin.com/sharing/share-offsite/?url=${enc(url)}`,
    email: `mailto:?subject=${enc(`Join me on the ${brand} waitlist`)}&body=${enc(`${text}\n\n${url}`)}`,
  };
  root.querySelectorAll("[data-share]").forEach((a) => {
    a.href = targets[a.getAttribute("data-share")] || "#";
  });
  const native = root.querySelector("[data-native-share]");
  if (native && navigator.share) {
    native.hidden = false;
    native.addEventListener("click", async () => {
      try {
        await navigator.share({ title: brand, text, url });
        track("referral_shared", { via: "native" });
      } catch (_) {
        /* the visitor closed the share sheet */
      }
    });
  }
}

// The link comes from this site's own /api/waitlist/me; only the app's sign-up and sign-in pages are followed.
function appLink(url) {
  if (!url) return null;
  try {
    const u = new URL(url, location.href);
    const local = u.hostname === "localhost" || u.hostname === "127.0.0.1";
    return (u.protocol === "https:" || local) && ["/signup", "/login"].includes(u.pathname) ? u.href : null;
  } catch (_) {
    return null;
  }
}

// Invited (POST /api/waitlist/status on the site, from the app): the sign-up link, a sign-in link once they have an
// account, or a note that the link expired. Only an explicit expired flag (or a past expiry date) counts as
// expired — a missing link while still waiting must not render as expired (2026-12-26 regression).
function renderInvited(result) {
  const link = appLink(result.sign_in_url || "");
  const until = Date.parse(result.invite_expires_at || "");
  const expired = result.invite_expired === true || (Number.isFinite(until) && until <= Date.now());
  const part = result.signed_up ? "done" : link && !expired ? "open" : expired ? "expired" : "joined";
  root.querySelector("[data-invite-open]").hidden = part !== "open";
  root.querySelector("[data-invite-done]").hidden = part !== "done";
  root.querySelector("[data-invite-expired]").hidden = part !== "expired";
  if (part === "joined") {
    renderJoined(result);
    return;
  }
  if (part === "open") {
    root.querySelector("[data-invite-link]").href = link;
    if (Number.isFinite(until)) {
      root.querySelector("[data-invite-date]").textContent = new Date(until).toLocaleDateString(undefined,
        { day: "numeric", month: "long" });
      root.querySelector("[data-invite-expires]").hidden = false;
    }
  } else if (part === "done" && link) {
    root.querySelector("[data-signin-link]").href = link;
  }
  show("invited");
}

function render(result) {
  // Still waiting (or an invited row with no redeemable link yet): the joined view, never expired.
  const waiting = result.status === "invited" && !result.sign_in_url && !result.signed_up && !result.invite_expired;
  if (result.status === "invited" && !waiting) {
    renderInvited(result);
    return;
  }
  renderJoined(result);
}

function renderJoined(result) {
  const position = Number(result.position);
  const posEl = root.querySelector("[data-thanks-position]");
  if (Number.isFinite(position) && position > 0) {
    root.querySelector("[data-position]").textContent = position.toLocaleString();
    posEl.hidden = false;
  }
  root.querySelector("[data-thanks-already]").hidden = !result.already;

  const url = result.referral_url || "";
  if (url) {
    root.querySelector("[data-referral-url]").value = url;
    shareLinks(url);
    root.querySelector("[data-thanks-share]").hidden = false;
  } else {
    // A repeat join from another network gets no place or link back, so nobody can farm someone else's.
    root.querySelector("[data-thanks-nolink]").hidden = false;
  }
  const referrals = Number(result.referrals);
  if (Number.isFinite(referrals) && referrals > 0) {
    const el = root.querySelector("[data-referrals]");
    el.textContent = referrals === 1 ? "1 person has joined with your link." : `${referrals} people have joined with your link.`;
    el.hidden = false;
  }
  show("joined");
}

async function lookup(code) {
  show("loading");
  try {
    const res = await fetch(`/api/waitlist/me?code=${encodeURIComponent(code)}`, {
      headers: { Accept: "application/json" },
      credentials: "same-origin",
    });
    if (res.status === 404) {
      const local = stored();
      if (local) render(local);
      else show("empty");
      return;
    }
    if (!res.ok) throw new Error(String(res.status));
    const data = await res.json();
    // Fresh values win — including explicit nulls (an expired invite now returns sign_in_url: null, which
    // must clear the stored link or a dead link renders as live) — except that a null/empty never hides
    // what the join itself returned for fields the lookup does not carry.
    const merged = { ...(stored() || {}) };
    Object.entries(data || {}).forEach(([key, value]) => {
      if (key === "sign_in_url") merged[key] = value || "";
      else if (value !== null && value !== undefined && value !== "") merged[key] = value;
    });
    render(merged);
  } catch (_) {
    const local = stored();
    if (local) render(local);
    else show("error");
  }
}

function start() {
  const code = root.dataset.code || new URLSearchParams(location.search).get("code") || "";
  if (code) {
    lookup(code);
    return;
  }
  const local = stored();
  if (local) render(local);
  else show("empty");
}

if (root) {
  root.querySelector("[data-thanks-retry]")?.addEventListener("click", start);
  start();
}
