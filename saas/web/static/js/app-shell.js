// The signed-in shell: the bar (the full-screen menu on phones), the balance in it, sign out, resend the
// confirmation link. Page modules import `me` from here so the account is fetched once per page.
import { api, busy, fail, plural } from "./api.js";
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

/** "241 min", the way the bar and the pages show a balance. */
export function balanceText(n) {
  return `${(Number(n) || 0).toLocaleString()} min`;
}

/**
 * The account's balance, said once and the same way on the bar, the dashboard and billing, in /pricing's words:
 * free Shorts while the free tier is what pays for the next job (both meters, "Shorts or minutes, whichever comes
 * first"), minutes once there are bought ones.
 *   figure, unit  the big number and its label: 7 "free Shorts left", or 230 "min left"
 *   short         the bar's few words: "7 free Shorts", "230 min"
 *   note          the one line that goes with it, or "": the free tier's other meter, or free Shorts beside minutes
 */
export function balanceParts(account) {
  const paid = Math.max(0, Number(account?.balance) || 0);
  const free = freeLeft(account) ? account.free : null;
  if (free && paid === 0) {
    return {
      figure: free.shorts,
      unit: free.shorts === 1 ? "free Short left" : "free Shorts left",
      short: plural(free.shorts, "free Short", "free Shorts"),
      note: `from up to ${balanceText(free.minutes)} of video`,
    };
  }
  return {
    figure: paid,
    unit: "min left",
    short: balanceText(paid),
    note: free ? `plus ${plural(free.shorts, "free Short", "free Shorts")}` : "",
  };
}

/** The free tier in one line ("7 free Shorts, from up to 2 min of video"), or "" when it pays for nothing now. */
export function freeLine(account) {
  if (!freeLeft(account)) return "";
  return `${plural(account.free.shorts, "free Short", "free Shorts")}, from up to ${balanceText(account.free.minutes)} of video`;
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
    const b = balanceParts(account);
    side.querySelector("[data-shell-minutes]").textContent = b.short;
    side.querySelector("[data-shell-free]").textContent = b.note; // shown in the phone menu only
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
        const res = await api("/auth/verify/resend", { method: "POST", body: { next: location.pathname + location.search } });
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
