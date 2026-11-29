// /app/settings, "Connected accounts": the YouTube channels, Instagram accounts and TikTok accounts this account can
// post to (saas/publish). Loaded only when a platform is switched on. Disconnecting revokes our access at the
// platform where it can, deletes the token here and cancels whatever was waiting to go out.
import { api, busy, dateTime, el, fail } from "./api.js";
import { announceConnect } from "./app-publish-common.js";
import { toast } from "./site.js";

const root = document.querySelector("[data-connections]");

const STATUS = {
  active: ["Connected", "badge--ok"],
  needs_reconnect: ["Connect again", "badge--danger"],
  mismatch: ["Different account", "badge--danger"],
};

function item(conn) {
  const [label, tone] = STATUS[conn.status] || [conn.status, ""];
  const who = el("div", { class: "sessions__who" },
    el("p", { class: "sessions__device" },
      el("strong", { text: conn.account.name || conn.account.handle || conn.label }),
      conn.account.handle && conn.account.name ? el("span", { class: "mono small", text: ` ${conn.account.handle}` }) : null),
    el("p", { class: "sessions__meta" },
      el("span", { text: conn.label }),
      el("span", { class: `badge ${tone}`, text: label }),
      conn.last_used_at ? el("span", { text: `Last post ${dateTime(conn.last_used_at)}` }) : null));
  const action = el("div", { class: "sessions__action cluster" });
  if (conn.needs_reconnect) {
    action.append(el("a", { class: "btn btn--sm", href: `${conn.reconnect_url}?next=${encodeURIComponent("/app/settings#connections")}`,
      "data-track": `connections-reconnect-${conn.platform}`, text: "Connect again" }));
  }
  const off = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": `connections-disconnect-${conn.platform}`,
    "aria-label": `Disconnect ${conn.account.name || conn.label}`, text: "Disconnect" });
  off.addEventListener("click", async () => {
    if (!window.confirm(`Disconnect ${conn.account.name || conn.label}? Posts waiting to go out to it are canceled.`)) return;
    await busy(off, async () => {
      try {
        const res = await api(`/api/publish/connections/${encodeURIComponent(conn.id)}`, { method: "DELETE" });
        toast(res.canceled_posts ? `Disconnected. ${res.canceled_posts} waiting post(s) canceled.` : "Disconnected.");
        load();
      } catch (err) {
        fail(err);
      }
    });
  });
  action.append(off);
  return el("li", { class: "sessions__item" }, who, action);
}

async function load() {
  const list = root.querySelector("[data-connection-list]");
  const buttons = root.querySelector("[data-connect-buttons]");
  let data;
  try {
    data = await api("/api/publish/connections");
  } catch (err) {
    list.textContent = "";
    list.append(el("li", { class: "sessions__item error-text", text: err.message }));
    return;
  }
  list.textContent = "";
  (data.connections || []).forEach((c) => list.append(item(c)));
  if (!(data.connections || []).length) {
    list.append(el("li", { class: "sessions__item" }, el("p", { class: "hint", text: "Nothing connected yet." })));
  }
  buttons.textContent = "";
  Object.entries(data.platforms || {}).forEach(([key, p]) => {
    if (!p.configured) return;
    buttons.append(el("a", { class: "btn btn--sm", href: `${p.connect_url}?next=${encodeURIComponent("/app/settings#connections")}`,
      "data-track": `connections-connect-${key}`, text: `Connect ${p.label.replace(/ (Shorts|Reels)$/, "")}` }));
  });
}

if (root) {
  announceConnect();
  load();
}
