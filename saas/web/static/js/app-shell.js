// The signed-in shell: the bar (the full-screen menu on phones), the balance in it, sign out, resend the
// confirmation link. Page modules import `me` from here so the account is fetched once per page.
import { api, busy, fail } from "./api.js";
import { toast } from "./site.js";

export const me = api("/api/me").catch((err) => {
  if (err.status !== 401) fail(err);
  return null;
});

/** The free-tier grant (totals), written into the page by the server. */
export function freeGrant() {
  const side = document.querySelector("[data-app-side]");
  return {
    minutes: Number(side?.dataset.freeMinutes || 0),
    shorts: Number(side?.dataset.freeShorts || 0),
  };
}

/** Whether the free tier still funds a job: both meters above zero. */
export function freeLeft(account) {
  if (!account || !account.free || !account.free_credits_granted) return false;
  return account.free.minutes > 0 && account.free.shorts > 0;
}

export function freeLine(account) {
  if (!account || !account.free) return "";
  const { minutes: m, shorts: s } = account.free;
  if (!account.free_credits_granted) return account.email_verified ? "" : "Free tier unlocks when you confirm your email";
  if (m <= 0 || s <= 0) return "Free tier used";
  const grant = freeGrant();
  return `Free: ${s} of ${grant.shorts || s} Shorts · ${m} of ${grant.minutes || m} min left`;
}

/** "241 min", the way the bar and the pages show a balance. */
export function balanceText(n) {
  return `${(Number(n) || 0).toLocaleString()} min`;
}

const side = document.querySelector("[data-app-side]");
if (side && !window.__dsShellReady) {
  window.__dsShellReady = true;
  const toggle = side.querySelector("[data-app-menu]");
  const label = side.querySelector("[data-menu-label]");
  const setOpen = (open) => {
    toggle.setAttribute("aria-expanded", String(open));
    side.setAttribute("data-menu", open ? "open" : "closed");
    document.documentElement.classList.toggle("is-sheet-open", open);
    if (label) label.textContent = open ? "Close" : "Menu";
    // The page behind the sheet is out of reach while it is open: Tab stays in the menu.
    document.querySelectorAll("main, .toasts").forEach((n) => {
      n.inert = open;
    });
  };
  toggle?.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
  side.querySelectorAll(".bar__wrap a").forEach((a) => a.addEventListener("click", () => setOpen(false)));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && toggle?.getAttribute("aria-expanded") === "true") {
      setOpen(false);
      toggle.focus();
    }
  });
  window.matchMedia("(min-width: 1000px)").addEventListener("change", (e) => e.matches && setOpen(false));

  me.then((account) => {
    if (!account) return;
    side.querySelector("[data-shell-minutes]").textContent = balanceText(account.balance);
    side.querySelector("[data-shell-free]").textContent = freeLeft(account) ? freeLine(account).replace(/^Free: /, "Free ") : "";
  });

  side.querySelector("[data-sign-out]")?.addEventListener("click", async (e) => {
    await busy(e.currentTarget, async () => {
      try {
        await api("/auth/logout", { method: "POST" });
      } catch (_) {
        /* signed out either way below */
      }
      location.assign("/login");
    });
  });

  document.querySelector("[data-resend-verify]")?.addEventListener("click", async (e) => {
    const button = e.currentTarget;
    await busy(button, async () => {
      try {
        const res = await api("/auth/verify/resend", { method: "POST" });
        if (res.already_verified) {
          location.reload();
          return;
        }
        toast("Sent. Check your inbox.");
      } catch (err) {
        fail(err);
      }
    });
  });
}
