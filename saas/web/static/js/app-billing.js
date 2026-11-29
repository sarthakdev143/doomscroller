// /app/billing: balance, plan and subscription, buy buttons from the catalog, promo code, the ledger.
import { api, busy, dateTime, el, fail, plural } from "./api.js";
import { freeLine, me } from "./app-shell.js";
import { toast } from "./site.js";

const $ = (sel) => document.querySelector(sel);
let account = null;
let catalog = null;
let subscription = null;
let cursor = null;

const KIND = {
  grant: "Added", purchase: "Bought", pack: "Bought", plan: "Monthly minutes", subscription_grant: "Monthly minutes",
  reserve: "Set aside for a job", settle: "Job finished", release: "Returned from a job", refund: "Refunded",
  chargeback: "Reversed", promo: "Promo code", admin_adjust: "Adjusted by support", free_grant: "Free tier",
  referral: "Referral", expire: "Expired",
};

async function checkout(button, kind, slug, interval) {
  await busy(button, async () => {
    try {
      const body = { kind, slug };
      if (interval) body.interval = interval;
      const res = await api("/api/billing/checkout", { method: "POST", body });
      location.assign(res.redirect_url);
    } catch (err) {
      fail(err);
    }
  });
}

/** A row of the price list: what you get, what it costs, what that comes to, the button. */
function offer({ name, price, note, button, current, best, onBuy, track }) {
  const btn = el("button", { class: `btn ${current ? "btn--ghost" : "btn--accent"}`, type: "button", "data-track": track, disabled: current },
    el("span", { class: "spinner", "aria-hidden": "true" }), current ? "Your plan" : button);
  btn.addEventListener("click", () => onBuy(btn));
  return el("div", { class: "price", "data-current": String(Boolean(current)), "data-best": best ? "true" : null },
    el("p", { class: "price__name" }, name, best ? el("span", { class: "price__tag", text: "Best value" }) : null),
    price, el("p", { class: "price__note", text: note }), btn);
}

/** "₹0.40 a minute", from the pack's own paise per credit. */
function perMinute(pack) {
  const minor = Number(pack.per_credit_minor);
  if (!Number.isFinite(minor) || !pack.price?.currency) return "";
  try {
    const fmt = new Intl.NumberFormat(undefined, { style: "currency", currency: pack.price.currency, minimumFractionDigits: 2 });
    return `${fmt.format(minor / 100)} a minute`;
  } catch (_) {
    return "";
  }
}

function renderCatalog() {
  const packs = $("[data-packs]");
  const plans = $("[data-plans]");
  packs.textContent = "";
  plans.textContent = "";
  // the pack with the lowest price a minute, when there is a clear one
  const rates = (catalog.packs || []).map((p) => Number(p.per_credit_minor)).filter(Number.isFinite);
  const lowest = rates.length > 1 ? Math.min(...rates) : NaN;
  (catalog.packs || []).forEach((p) => {
    packs.append(offer({
      best: Number(p.per_credit_minor) === lowest && rates.filter((r) => r === lowest).length === 1,
      name: p.credits ? plural(p.credits, "minute", "minutes") : p.name,
      price: el("p", { class: "price__amount" }, p.price?.display || ""),
      note: [perMinute(p), p.description].filter(Boolean).join(". "),
      button: "Buy",
      track: `billing-buy-${p.slug}`,
      onBuy: (btn) => checkout(btn, "pack", p.slug),
    }));
  });
  if (!(catalog.packs || []).length) packs.append(el("p", { class: "muted price__note", text: "Nothing to buy right now." }));

  const interval = () => document.querySelector('[name="interval"]:checked')?.value || "month";
  const hasYear = (catalog.plans || []).some((p) => p.prices?.year);
  $("[data-interval]").hidden = !hasYear;
  // "Yearly, 2 months free" only when the prices say so: twelve months against the yearly price.
  // Every plan priced both ways has to agree, or the label says only "Yearly".
  const saved = (catalog.plans || []).filter((p) => p.prices?.year?.amount_minor && p.prices?.month?.amount_minor)
    .map((p) => Math.round(12 - p.prices.year.amount_minor / p.prices.month.amount_minor));
  if (saved.length && saved.every((n) => n === saved[0]) && saved[0] >= 1) {
    $("[data-year-label]").textContent = `Yearly, ${plural(saved[0], "month", "months")} free`;
  }
  const draw = () => {
    plans.textContent = "";
    const per = interval();
    (catalog.plans || []).forEach((p) => {
      const price = p.prices?.[per] || p.prices?.month;
      if (!price) return;
      const current = account?.plan?.slug === p.slug && subscription && subscription.status !== "canceled";
      plans.append(offer({
        name: p.name,
        price: el("p", { class: "price__amount" }, price.display, el("small", { text: per === "year" ? "a year" : "a month" })),
        note: `${plural(p.monthly_credits, "minute", "minutes")} every month. ${p.description || ""}`.trim(),
        button: "Subscribe",
        current,
        track: `billing-subscribe-${p.slug}`,
        onBuy: (btn) => checkout(btn, "plan", p.slug, per),
      }));
    });
    if (!plans.children.length) plans.append(el("p", { class: "muted price__note", text: "No monthly plans right now." }));
  };
  document.querySelectorAll('[name="interval"]').forEach((r) => r.addEventListener("change", draw));
  draw();

  const note = $("[data-pay-note]");
  if (catalog.provider === "bmc" && account) {
    note.textContent = `You pay on our payment page. Use ${account.email} there, so the payment reaches this account.`;
    note.hidden = false;
  }
}

function renderPlan() {
  $("[data-bill-plan]").textContent = `${account?.plan?.name || "Free"} plan.`;
  const subLine = $("[data-bill-sub]");
  const cancel = $("[data-bill-cancel]");
  if (!subscription) {
    subLine.textContent = "You pay as you go.";
    cancel.hidden = true;
    return;
  }
  const end = subscription.current_period_end ? dateTime(subscription.current_period_end) : "";
  subLine.textContent = subscription.cancel_at_period_end
    ? `Ends ${end}. You keep the minutes already added.`
    : `${subscription.amount} a ${subscription.interval === "year" ? "year" : "month"} · renews ${end}`;
  cancel.hidden = subscription.cancel_at_period_end || subscription.status === "canceled";
}

$("[data-bill-cancel]").addEventListener("click", async (e) => {
  if (!window.confirm("Cancel at the end of this period? You keep the minutes already added.")) return;
  await busy(e.currentTarget, async () => {
    try {
      const res = await api("/api/billing/subscription/cancel", { method: "POST" });
      subscription = res.subscription || subscription;
      renderPlan();
      toast("Your plan ends at the end of this period.");
    } catch (err) {
      fail(err);
    }
  });
});

$("[data-promo-form]").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const out = $("[data-promo-error]");
  out.textContent = "";
  const code = form.elements.code.value.trim();
  if (!code) {
    out.textContent = "Enter a code.";
    return;
  }
  await busy(form.querySelector("button"), async () => {
    try {
      const res = await api("/api/billing/promo", { method: "POST", body: { code } });
      form.reset();
      if (res.credits_granted) {
        toast(`${plural(res.credits_granted, "minute", "minutes")} added.`);
        $("[data-bill-balance]").textContent = plural(res.balance ?? (account.balance + res.credits_granted), "minute", "minutes");
        cursor = null;
        loadLedger(true);
      } else if (res.percent_off) {
        toast(`${res.percent_off}% off your next checkout.`);
      }
    } catch (err) {
      out.textContent = err.message;
    }
  });
});

function signed(n) {
  const v = Number(n) || 0;
  return v > 0 ? `+${v}` : String(v);
}

async function loadLedger(reset = false) {
  const body = $("[data-ledger]");
  const query = new URLSearchParams({ limit: "25" });
  if (cursor && !reset) query.set("before", cursor);
  try {
    const res = await api(`/api/billing/ledger?${query}`);
    if (reset || !cursor) body.textContent = "";
    if (!res.entries.length && !body.children.length) {
      body.append(el("tr", {}, el("td", { colspan: "5", class: "muted", text: "Nothing yet. Purchases, jobs and returns show up here." })));
    }
    res.entries.forEach((e) => {
      const what = el("td", { class: "t-what" }, KIND[e.kind] || e.kind.replace(/_/g, " "));
      if (e.note) what.append(el("span", { class: "table__note", text: e.note }));
      if (e.job_id) what.append(" ", el("a", { href: `/app/jobs/${encodeURIComponent(e.job_id)}`, "data-track": "billing-ledger-job", class: "small", text: "Job" }));
      const free = [e.free_shorts ? `${signed(e.free_shorts)} Shorts` : "", e.free_minutes ? `${signed(e.free_minutes)} min` : ""].filter(Boolean).join(" · ");
      body.append(el("tr", {},
        el("td", { class: "t-when", text: dateTime(e.created_at) }), what,
        el("td", { class: `num t-amount ${e.amount > 0 ? "amount-pos" : e.amount < 0 ? "amount-neg" : ""}`, "data-label": "Minutes",
          text: e.amount ? signed(e.amount) : "" }),
        el("td", { class: "num t-free", "data-label": free ? "Free" : null, text: free }),
        el("td", { class: "num t-balance", "data-label": "Balance", text: e.balance_after ?? "" })));
    });
    cursor = res.next;
    $("[data-ledger-more]").hidden = !res.next || res.entries.length < 25;
  } catch (err) {
    body.textContent = "";
    body.append(el("tr", {}, el("td", { colspan: "5", class: "error-text", text: err.message })));
  }
}

$("[data-ledger-more]").addEventListener("click", (e) => busy(e.currentTarget, () => loadLedger()));

Promise.all([
  me,
  api("/api/billing/catalog").catch(() => ({ plans: [], packs: [] })),
  api("/api/billing/subscription").catch(() => ({ subscription: null })),
]).then(([acct, cat, sub]) => {
  account = acct;
  catalog = cat;
  subscription = sub.subscription;
  if (account) {
    $("[data-bill-balance]").textContent = plural(account.balance, "minute", "minutes");
    const free = freeLine(account);
    $("[data-bill-free]").textContent = free && free !== "Free tier used" ? `${free}.` : "";
  }
  renderPlan();
  renderCatalog();
});
loadLedger(true);
