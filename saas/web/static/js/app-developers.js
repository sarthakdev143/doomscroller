// /app/developers: list, create (shown once), rotate and revoke API keys.
import { api, busy, dateTime, el, fail } from "./api.js";
import "./app-shell.js";

const $ = (sel) => document.querySelector(sel);
const isExpired = (k) => typeof k.expired === "boolean" ? k.expired : Boolean(k.expires_at) && Date.parse(k.expires_at) <= Date.now();

function expiryText(k) {
  if (!k.expires_at) return "Never";
  return isExpired(k) ? `Expired ${dateTime(k.expires_at)}` : dateTime(k.expires_at);
}

function showKeySecret(secret, name, action) {
  $("[data-key-new-title]").textContent = action === "rotated"
    ? `Key “${name}” rotated. The old key stops working now; copy the new one: it is shown once.`
    : `Key “${name}” created. Copy it now: it is shown once.`;
  $("[data-key-value]").value = secret;
  $("[data-key-new]").hidden = false;
  $("[data-key-value]").select();
}

async function loadKeys() {
  const body = $("[data-keys]");
  try {
    const { keys } = await api("/api/keys");
    body.textContent = "";
    const live = keys.filter((k) => !k.revoked);
    if (!live.length) {
      body.append(el("tr", {}, el("td", { colspan: "6", class: "muted", text: "No keys yet." })));
      return;
    }
    live.forEach((k) => {
      const expired = isExpired(k);
      const revoke = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": "dev-key-revoke", text: "Revoke" });
      revoke.addEventListener("click", async () => {
        if (!window.confirm(`Revoke “${k.name}”? Anything using it stops working at once.`)) return;
        await busy(revoke, async () => {
          try {
            await api(`/api/keys/${encodeURIComponent(k.id)}`, { method: "DELETE" });
            loadKeys();
          } catch (err) {
            fail(err);
          }
        });
      });
      const actions = el("td", { class: "actions t-actions" });
      if (!expired) {
        const rotate = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": "dev-key-rotate", text: "Rotate" });
        rotate.addEventListener("click", () => busy(rotate, async () => {
          if (!window.confirm(`Rotate the key “${k.name}”? The old key stops working at once.`)) return;
          try {
            const res = await api(`/api/keys/${encodeURIComponent(k.id)}/rotate`, { method: "POST" });
            showKeySecret(res.key, res.name || k.name, "rotated");
            loadKeys();
          } catch (err) {
            fail(err);
          }
        }));
        actions.append(rotate);
      }
      actions.append(revoke);
      body.append(el("tr", {},
        el("td", { class: "t-name", text: k.name }),
        el("td", { class: "mono t-key", text: `${String(k.prefix || "").replace(/…$/, "")}…` }), // the API already ends it with one
        el("td", { class: "mono small t-scopes", text: (k.scopes || []).join(" ") }),
        el("td", { class: "t-used", "data-label": "Last used", text: k.last_used_at ? dateTime(k.last_used_at) : "Never" }),
        el("td", { class: `t-expires${expired ? " muted" : ""}`, "data-label": "Expires", text: expiryText(k) }),
        actions));
    });
  } catch (err) {
    body.textContent = "";
    body.append(el("tr", {}, el("td", { colspan: "6", class: "error-text", text: err.message })));
  }
}

$("[data-key-form]").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const out = $("[data-key-error]");
  out.hidden = true;
  const name = form.elements.name.value.trim() || "API key";
  const scopes = [...form.querySelectorAll('[name="scopes"]:checked')].map((c) => c.value);
  if (!scopes.length) {
    out.textContent = "Give the key at least one scope.";
    out.hidden = false;
    return;
  }
  const days = form.elements.expires_in_days.value;
  await busy(form.querySelector("button[type=submit]"), async () => {
    try {
      const body = { name, scopes };
      if (days) body.expires_in_days = Number(days);
      const res = await api("/api/keys", { method: "POST", body });
      showKeySecret(res.key, res.name || name, "created");
      form.reset();
      form.querySelectorAll('[name="scopes"]').forEach((c) => {
        c.checked = !c.value.startsWith("publish:") && !c.value.startsWith("webhooks:"); // opt-in every time
      });
      loadKeys();
    } catch (err) {
      out.textContent = "";
      if (err.code === "plan_required") {
        out.append(`${err.message} `, el("a", { href: "/app/billing", "data-track": "dev-upgrade", text: "See plans" }));
      } else {
        out.textContent = err.message;
      }
      out.hidden = false;
    }
  });
});

loadKeys();

// ---- webhooks ------------------------------------------------------------------------------------------------

const DELIVERY_LABEL = { pending: "Retrying", succeeded: "Delivered", failed: "Failed", canceled: "Not sent" };

function showSecret(secret, url, action = "created") {
  $("[data-hook-new-title]").textContent = action === "rotated"
    ? `Signing secret for ${url} rotated. The previous secret keeps working for 24 hours; copy the new one: it is shown once.`
    : `Signing secret for ${url} created. Copy it now: it is shown once.`;
  $("[data-hook-secret]").value = secret;
  $("[data-hook-new]").hidden = false;
  $("[data-hook-secret]").select();
}

function hookStatus(h) {
  return el("span", { class: `badge ${h.enabled ? "badge--ok" : "badge--danger"}`, text: h.enabled ? "On" : "Off" });
}

function lastDelivery(h) {
  if (h.last_failure_at && (!h.last_success_at || h.last_failure_at > h.last_success_at)) {
    return `Failed ${dateTime(h.last_failure_at)}${h.last_error ? ` (${h.last_error.replace(/_/g, " ")})` : ""}`;
  }
  return h.last_success_at ? `Delivered ${dateTime(h.last_success_at)}` : "None yet";
}

function deliveryRow(h, d, refresh) {
  const answer = d.response_status ? `HTTP ${d.response_status}` : d.error ? d.error.message : "";
  const resend = d.status === "pending" ? null
    : el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": "dev-hook-resend", text: "Resend" });
  if (resend) {
    resend.addEventListener("click", () => busy(resend, async () => {
      try {
        await api(`/api/webhooks/${encodeURIComponent(h.id)}/deliveries/${encodeURIComponent(d.id)}/resend`, { method: "POST" });
        refresh();
      } catch (err) {
        fail(err);
      }
    }));
  }
  const tries = d.attempts > 1 ? `, ${d.attempts} tries` : "";
  return el("li", { class: "hook-log__item" },
    el("span", { class: "mono small", text: `${d.event.type || "event"}${d.event.test ? " (test)" : ""}` }),
    el("span", { class: "small", text: `${DELIVERY_LABEL[d.status] || d.status}${tries}` }),
    el("span", { class: "small muted", text: [answer, d.created_at ? dateTime(d.created_at) : ""].filter(Boolean).join(" · ") }),
    resend);
}

function loadLog(h, item) {
  const open = item.querySelector("[data-hook-log]");
  if (open) {
    open.remove();
    return;
  }
  const list = el("ul", { class: "hook-log", role: "list", "aria-label": "Recent deliveries", "data-hook-log": "" },
    el("li", { class: "muted small", text: "Loading…" }));
  item.append(list);
  const refresh = async () => {
    try {
      const { deliveries } = await api(`/api/webhooks/${encodeURIComponent(h.id)}/deliveries?limit=20`);
      list.textContent = "";
      if (!deliveries.length) list.append(el("li", { class: "muted small", text: "Nothing sent yet. Send a test." }));
      deliveries.forEach((d) => list.append(deliveryRow(h, d, refresh)));
    } catch (err) {
      list.textContent = "";
      list.append(el("li", { class: "error-text small", text: err.message }));
    }
  };
  refresh();
}

function action(label, track, run) {
  const button = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": track, text: label });
  button.addEventListener("click", () => busy(button, async () => {
    try {
      await run(button);
    } catch (err) {
      fail(err);
    }
  }));
  return button;
}

async function loadHooks() {
  const body = $("[data-hooks]");
  const off = $("[data-hooks-off]");
  try {
    const { endpoints } = await api("/api/webhooks");
    body.textContent = "";
    const stopped = endpoints.filter((h) => h.disabled_reason === "failing");
    off.hidden = !stopped.length;
    off.textContent = stopped.length === 1
      ? "An endpoint was turned off after failing again and again. Its events are waiting: fix it, send a test, then turn it back on."
      : stopped.length
        ? `${stopped.length} endpoints were turned off after failing again and again. Their events are waiting: fix them, send a test, then turn them back on.`
        : "";
    if (!endpoints.length) {
      body.append(el("li", { class: "hook muted", text: "No endpoints yet." }));
      return;
    }
    endpoints.forEach((h) => {
      const item = el("li", { class: "hook" });
      const test = action("Send test", "dev-hook-test", async () => {
        const { delivery } = await api(`/api/webhooks/${encodeURIComponent(h.id)}/test`, { method: "POST", body: { type: "job.completed" } });
        window.alert(delivery.status === "succeeded"
          ? `Delivered: HTTP ${delivery.response_status} in ${delivery.duration_ms} ms.`
          : `Not delivered: ${delivery.error ? delivery.error.message : delivery.status}`);
        loadHooks();
      });
      const toggle = action(h.enabled ? "Turn off" : "Turn on", h.enabled ? "dev-hook-off" : "dev-hook-on", async () => {
        await api(`/api/webhooks/${encodeURIComponent(h.id)}`, { method: "PATCH", body: { enabled: !h.enabled } });
        loadHooks();
      });
      const log = action("Log", "dev-hook-log", async () => loadLog(h, item));
      const rotate = action("Rotate secret", "dev-hook-rotate", async () => {
        if (!window.confirm("Make a new signing secret? The current one keeps working for 24 hours.")) return;
        const res = await api(`/api/webhooks/${encodeURIComponent(h.id)}/rotate`, { method: "POST", body: { expire_previous_after_hours: 24 } });
        showSecret(res.secret, h.url, "rotated");
        loadHooks();
      });
      const remove = action("Delete", "dev-hook-delete", async () => {
        if (!window.confirm(`Delete the endpoint ${h.url}? Its events stop at once.`)) return;
        await api(`/api/webhooks/${encodeURIComponent(h.id)}`, { method: "DELETE" });
        loadHooks();
      });
      // Native append() writes null as the text "null": the optional parts are left out instead.
      item.append(...[
        el("div", { class: "hook__head" }, el("span", { class: "mono hook__url", text: h.url }), hookStatus(h)),
        el("p", { class: "hook__meta small" },
          h.description ? el("span", { text: h.description }) : null,
          el("span", { class: "mono", text: (h.events || []).join(" ") }),
          el("span", { class: "muted", text: lastDelivery(h) })),
        h.notice ? el("p", { class: "error-text small", text: h.notice }) : null,
        el("div", { class: "cluster hook__actions" }, test, log, toggle, rotate, remove),
      ].filter(Boolean));
      body.append(item);
    });
  } catch (err) {
    body.textContent = "";
    body.append(el("li", { class: "hook error-text", text: err.message }));
  }
}

$("[data-hook-form]").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const out = $("[data-hook-error]");
  out.hidden = true;
  const url = form.elements.url.value.trim();
  const description = form.elements.description.value.trim();
  const events = [...form.querySelectorAll('[name="events"]:checked')].map((c) => c.value);
  if (!url || !events.length) {
    out.textContent = url ? "Choose at least one event." : "Enter the endpoint’s https:// URL.";
    out.hidden = false;
    return;
  }
  await busy(form.querySelector("button[type=submit]"), async () => {
    try {
      const res = await api("/api/webhooks", { method: "POST", body: { url, description, events } });
      showSecret(res.secret, res.endpoint?.url || url, "created");
      form.reset();
      loadHooks();
    } catch (err) {
      out.textContent = "";
      if (err.code === "plan_required") {
        out.append(`${err.message} `, el("a", { href: "/app/billing", "data-track": "dev-hook-upgrade", text: "See plans" }));
      } else {
        out.textContent = err.message;
      }
      out.hidden = false;
    }
  });
});

loadHooks();
