// /app/billing: balance, plan and subscription, buy buttons from the catalog, promo code, the ledger.
import { api, busy, dateTime, el, fail, plural } from "./api.js";
import { balanceParts, me } from "./app-shell.js";
import { planLine, portalCopy } from "./billing-plan.js";
import { toast } from "./site.js";

const $ = (sel) => document.querySelector(sel);
let account = null;
let catalog = null;
let subscription = null;
let portal = null;
let subFailed = false;
let intervalBound = false;
let cursor = null;

/** A failed request is not an empty one: say it failed, and offer the way back. */
function retryButton(onRetry) {
  const b = el("button", { class: "link-btn", type: "button", text: "Retry", "data-track": "billing-retry" });
  b.addEventListener("click", onRetry);
  return b;
}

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
function offer({ name, price, note, button, current, renew, best, onBuy, track }) {
  // a 30-day pass is renewed by buying the next one, so its offer stays open
  const locked = current && !renew;
  const btn = el("button", { class: `btn ${current ? "btn--ghost" : "btn--accent"}`, type: "button", "data-track": track, disabled: locked },
    el("span", { class: "spinner", "aria-hidden": "true" }), locked ? "Your plan" : current ? "Renew" : button);
  btn.addEventListener("click", () => onBuy(btn));
  return el("div", { class: "price", "data-current": String(Boolean(current)), "data-best": best ? "true" : null },
    el("p", { class: "price__name" }, name, best ? el("span", { class: "price__tag", text: "Best value" }) : null),
    price, el("p", { class: "price__note", text: note }), btn);
}

/** "₹0.40 a minute": the catalog writes the price per minute (saas/billing/money.py, the rule /pricing and the home
 *  page use), so this page prints it as it is and never rounds it its own way. */
function perMinute(pack) {
  return typeof pack.per_minute === "string" && pack.per_minute ? `${pack.per_minute} a minute` : "";
}

/**
 * The catalog's words for an offer, less what its row already says: its minutes (the row's name or the line before),
 * "Best value" (the tag), "Never expires" (said once for every pack above the list). A sentence that only opens with
 * the minutes keeps the rest ("3,000 source minutes a month for small teams." -> "For small teams.").
 */
function extraNote(description, { best = false } = {}) {
  const said = [/^[\d,.]+\s+(source\s+)?minutes(\s+a\s+month)?\.?$/i, /^never expires\.?$/i];
  if (best) said.push(/^best value\.?$/i);
  // sentences by match, not a lookbehind split: Safari before 16.4 cannot parse (?<=...), and the whole module would fail
  return (String(description || "").match(/(?:[^.]|\.(?=\S))+(?:\.|$)/g) || []).map((s) => s.trim())
    .filter((s) => s && !said.some((re) => re.test(s)))
    .map((s) => s.replace(/^[\d,.]+\s+(source\s+)?minutes\s+a\s+month\s+(\S)/i, (_, _src, c) => c.toUpperCase()))
    .join(" ");
}

function renderCatalog() {
  const packs = $("[data-packs]");
  const plans = $("[data-plans]");
  packs.textContent = "";
  plans.textContent = "";
  if (!catalog) {
    const line = (what) => el("p", { class: "error-text price__note", role: "alert" }, `Couldn’t load ${what}. `, retryButton(load));
    packs.append(line("prices"));
    plans.append(line("plans"));
    return;
  }
  // the pack with the lowest price a minute, when there is a clear one
  const rates = (catalog.packs || []).map((p) => Number(p.per_credit_minor)).filter(Number.isFinite);
  const lowest = rates.length > 1 ? Math.min(...rates) : NaN;
  (catalog.packs || []).forEach((p) => {
    const best = Number(p.per_credit_minor) === lowest && rates.filter((r) => r === lowest).length === 1;
    packs.append(offer({
      best,
      name: p.credits ? plural(p.credits, "minute", "minutes") : p.name,
      price: el("p", { class: "price__amount" }, p.price?.display || ""),
      note: [perMinute(p), extraNote(p.description, { best })].filter(Boolean).join(". "),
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
  // "pass": plans are 30-day passes renewed by hand (SAAS_PLAN_BILLING=pass); the words come from the catalog
  const draw = () => {
    plans.textContent = "";
    const per = interval();
    const pass = catalog.plan_billing === "pass";
    const label = catalog.plan_label || "monthly";
    (catalog.plans || []).forEach((p) => {
      const price = p.prices?.[per] || p.prices?.month;
      if (!price) return;
      const current = account?.plan?.slug === p.slug && subscription && subscription.status !== "canceled";
      const every = pass ? `with each ${label}` : "every month";
      plans.append(offer({
        name: p.name,
        price: el("p", { class: "price__amount" }, price.display,
          el("small", { text: pass ? label : per === "year" ? "a year" : "a month" })),
        note: `${plural(p.monthly_credits, "minute", "minutes")} ${every}. ${extraNote(p.description)}`.trim(),
        button: pass ? `Buy ${label}` : "Subscribe",
        current,
        renew: pass && subscription?.manual_renewal,
        track: `billing-subscribe-${p.slug}`,
        onBuy: (btn) => checkout(btn, "plan", p.slug, per),
      }));
    });
    if (!plans.children.length) plans.append(el("p", { class: "muted price__note", text: "No plans right now." }));
  };
  if (!intervalBound) {
    intervalBound = true;
    document.querySelectorAll('[name="interval"]').forEach((r) => r.addEventListener("change", draw));
  }
  draw();

  const note = $("[data-pay-note]");
  if (catalog.provider === "bmc" && account) {
    note.textContent = `Use ${account.email} at checkout, so the minutes land in this account.`;
    note.hidden = false;
  }
}

/** "from up to 2 min of video" -> "From up to 2 min of video." */
function sentence(s) {
  return s ? `${s[0].toUpperCase()}${s.slice(1)}.` : "";
}

/** The headline and the line under it: the balance said once (balanceParts), then how the account pays. */
function renderBalance() {
  const out = $("[data-bill-balance]");
  const left = $("[data-bill-left]");
  if (!account) {
    // the account is one shared fetch per page, so a reload is the only real retry
    out.textContent = "Couldn’t load your balance. ";
    out.append(retryButton(() => location.reload()));
    left.hidden = true;
    return;
  }
  left.hidden = false;
  const b = balanceParts(account);
  const freeOnly = b.unit.startsWith("free");
  out.textContent = freeOnly ? b.short : plural(b.figure, "minute", "minutes");
  $("[data-bill-free]").textContent = sentence(b.note);
}

function portalOf(res) {
  return res && res.portal_url ? { url: res.portal_url } : null;
}

function renderPortal() {
  const box = $("[data-bill-portal]");
  if (!box) return;
  // #243: copy and label come from the same membership state planLine uses, so the two never contradict
  const grace = subscription?.grace_ends_at ? dateTime(subscription.grace_ends_at) : "";
  const copy = portal && subscription ? portalCopy(subscription, { grace }) : null;
  if (copy && copy.show) {
    $("[data-bill-portal-message]").textContent = copy.message;
    const link = $("[data-bill-portal-link]");
    link.href = portal.url;
    link.textContent = copy.label;
    box.hidden = false;
  } else {
    box.hidden = true;
  }
}

function renderPlan() {
  const subLine = $("[data-bill-sub]");
  const cancel = $("[data-bill-cancel]");
  const help = $("[data-bill-help]");
  renderPortal();
  if (subFailed) {
    $("[data-bill-plan]").textContent = "";
    subLine.textContent = "Couldn’t load your plan. ";
    subLine.append(retryButton(load));
    cancel.hidden = true;
    help.hidden = true;
    return;
  }
  const freeOnly = account ? balanceParts(account).unit.startsWith("free") : false;
  $("[data-bill-plan]").textContent = subscription ? `${account?.plan?.name || "Your"} plan.` : "";
  if (!subscription) {
    subLine.textContent = freeOnly ? "" : "Pay as you go.";
    cancel.hidden = true;
    help.hidden = true;
    return;
  }
  const end = subscription.current_period_end ? dateTime(subscription.current_period_end) : "";
  const grace = subscription.grace_ends_at ? dateTime(subscription.grace_ends_at) : "";
  const line = planLine(subscription, { end, grace });
  subLine.textContent = line.text;
  cancel.hidden = line.cancel;
  help.hidden = !line.help;
}

$("[data-bill-cancel]").addEventListener("click", async (e) => {
  if (!window.confirm("Cancel at the end of this period? You keep the minutes already added.")) return;
  await busy(e.currentTarget, async () => {
    try {
      const res = await api("/api/billing/subscription/cancel", { method: "POST" });
      subscription = res.subscription || subscription;
      if (res.portal_url) {
        portal = portalOf(res);
        renderPlan();
      } else {
        renderPlan();
        toast("Your plan ends at the end of this period.");
      }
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
        account.balance = res.balance ?? (account.balance + res.credits_granted);
        renderBalance();
        renderPlan();
        cursor = null;
        loadLedger(true);
      } else if (res.percent_off) {
        toast(res.message || `${res.percent_off}% off a credit pack at checkout.`);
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

/** A ledger row's note in the app's words (minutes: one credit is one minute), or "" when it only repeats the
 *  row's label ("Job finished" under "Job finished", "Reserved for a clip job" under "Set aside for a job"). */
function ledgerNote(note, label) {
  const text = String(note || "").replace(/\bcredits\b/gi, "minutes").replace(/\bcredit\b/gi, "minute");
  const bare = (s) => s.toLowerCase().replace(/[^a-z]/g, "");
  if (!text || bare(text) === bare(label) || /^reserved for a (clip )?job$/i.test(text)) return "";
  return text;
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
      const label = KIND[e.kind] || e.kind.replace(/_/g, " ");
      const what = el("td", { class: "t-what" }, label);
      const note = ledgerNote(e.note, label);
      if (note) what.append(el("span", { class: "table__note", text: note }));
      // the job link on a line of its own, whether or not a note sits above it ("Set aside for a job Job" otherwise)
      if (e.job_id) what.append(el("span", { class: "table__note" }, el("a", { href: `/app/jobs/${encodeURIComponent(e.job_id)}`, "data-track": "billing-ledger-job", class: "small", text: "Job" })));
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

/** Fetch the three, each on its own: a failed one is said as failed, never drawn as empty. */
function load() {
  return Promise.allSettled([
    me,
    api("/api/billing/catalog"),
    api("/api/billing/subscription"),
  ]).then(([acct, cat, sub]) => {
    account = acct.status === "fulfilled" ? acct.value : null;
    catalog = cat.status === "fulfilled" ? cat.value : null;
    subFailed = sub.status === "rejected";
    subscription = sub.status === "fulfilled" ? sub.value.subscription : null;
    portal = sub.status === "fulfilled" ? portalOf(sub.value) : null;
    renderBalance();
    renderPlan();
    renderCatalog();
  });
}
load();
loadLedger(true);
