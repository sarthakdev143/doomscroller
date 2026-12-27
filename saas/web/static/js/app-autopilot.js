// /app/autopilot: the watched channels (on or off, pace, posting times, job defaults), the channel brain's status in
// plain words, and the queue by day with skip, edit and post now. Every rule is the server's (/api/autopilot).
import { api, busy, el, fail, plural } from "./api.js";
import "./app-shell.js";
import { clampDaily } from "./autopilot-plan.js";

const $ = (sel, root = document) => root.querySelector(sel);
const tpl = $("[data-ap-channel-tpl]");
const BOOLS = ["captions", "broll", "memes", "sfx", "music", "logo", "custom_memes"];
const LABEL = { queued: "Planned", posting: "Posting", posted: "Posted", held: "Yours to post", skipped: "Skipped", failed: "Didn’t post" };
const BADGE = { posting: "badge--live", posted: "badge--ok", failed: "badge--danger", held: "badge--accent" };
let overview = null;

const reveal = (node, on) => { node.hidden = !on; };

function upsellText(plans) {
  if (!plans.length) return "Autopilot comes with plans that include it.";
  const each = (p) => `${p.name} (${p.price} a month: ${plural(p.channels, "channel", "channels")}, up to ${p.daily_posts} Shorts a day${p.channels > 1 ? " each" : ""})`;
  return `It comes with ${plans.map(each).join(" or ")}.`;
}

function timesOf(text) {
  return String(text || "").split(/[\s,]+/).map((t) => t.trim()).filter(Boolean);
}

function fill(form, ch) {
  const f = form.elements;
  const o = ch.options || {};
  f.enabled.checked = !!ch.enabled;
  const daily = clampDaily(ch.daily_posts, overview.plan.daily_posts);
  f.daily_posts.textContent = "";
  for (let n = 1; n <= daily.max; n += 1) {
    f.daily_posts.append(el("option", { value: n, text: plural(n, "Short", "Shorts") }));
  }
  f.daily_posts.value = String(daily.value);
  const dailyNotice = $("[data-ap-daily-notice]", form);
  dailyNotice.textContent = daily.over
    ? `Saved at ${plural(daily.wanted, "Short", "Shorts")} a day, but your plan allows ${plural(daily.max, "Short", "Shorts")}. Saving keeps ${plural(daily.value, "Short", "Shorts")} a day.`
    : "";
  reveal(dailyNotice, daily.over);
  f.post_times.value = (ch.post_times || []).join(", ");
  f.clips.value = o.clips === "auto" ? "" : o.clips;
  f.clips.placeholder = "As many as the video holds";
  f.max_clip_seconds.value = o.max_clip_seconds;
  f.language.value = o.language || "auto";
  f.caption_style.value = o.caption_style || "bold";
  f.layout.value = o.layout || "framed";
  BOOLS.forEach((k) => { f[k].checked = !!o[k]; });
  f.made_for_kids.checked = !!ch.made_for_kids;
}

function channelCard(ch) {
  const node = tpl.content.firstElementChild.cloneNode(true);
  node.querySelectorAll("[data-ap-id]").forEach((input) => { input.id = `ap-${ch.id}-${input.dataset.apId}`; });
  node.querySelectorAll("[data-ap-for]").forEach((label) => { label.htmlFor = `ap-${ch.id}-${label.dataset.apFor}`; });
  const heading = `ap-${ch.id}-title`;
  node.setAttribute("aria-labelledby", heading);
  const name = $("[data-ap-name]", node);
  name.id = heading;
  name.append(el("a", { href: ch.url, target: "_blank", rel: "noopener", text: ch.title || ch.channel_id, "data-track": "autopilot-channel-link" }));
  $("[data-ap-status]", node).textContent = ch.status;
  const notice = $("[data-ap-notice]", node);
  notice.textContent = ch.notice || "";
  reveal(notice, !!ch.notice);
  const memory = $("[data-ap-memory]", node);
  const lines = [...(ch.memory.works || []).map((w) => `Worked: ${w}`), ...(ch.memory.fails || []).map((w) => `Didn’t work: ${w}`)];
  if (ch.memory.skipped_times?.length) lines.push(`Skipping ${ch.memory.skipped_times.join(", ")}: those times did worst.`);
  lines.forEach((t) => memory.append(el("li", { text: t })));
  reveal(memory, lines.length > 0);
  $("[data-ap-daily-hint]", node).textContent = `Your plan allows up to ${overview.plan.daily_posts}. The channel brain may post fewer while it learns or when views drop.`;

  const resume = $("[data-ap-resume]", node);
  reveal(resume, ch.brain?.state === "flatlined");
  resume.addEventListener("click", () => busy(resume, () => save(ch, { resume: true }, node)));

  const remove = $("[data-ap-remove]", node);
  remove.addEventListener("click", () => busy(remove, async () => {
    if (!window.confirm(`Stop Autopilot on ${ch.title || "this channel"} and clear its queue? Shorts already made stay in your clips.`)) return;
    try {
      await api(`/api/autopilot/channels/${encodeURIComponent(ch.id)}`, { method: "DELETE" });
      await load();
    } catch (err) {
      fail(err);
    }
  }));

  const form = $("[data-ap-form]", node);
  fill(form, ch);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = form.elements;
    const options = { ...ch.options, clips: f.clips.value ? Number(f.clips.value) : "auto",
      max_clip_seconds: Number(f.max_clip_seconds.value), language: f.language.value,
      caption_style: f.caption_style.value, layout: f.layout.value };
    BOOLS.forEach((k) => { options[k] = f[k].checked; });
    const body = { enabled: f.enabled.checked, daily_posts: Number(f.daily_posts.value),
      post_times: timesOf(f.post_times.value), made_for_kids: f.made_for_kids.checked, options };
    busy(form.querySelector("[type=submit]"), () => save(ch, body, node));
  });
  return node;
}

async function save(ch, body, node) {
  const out = $("[data-ap-form-error]", node);
  out.textContent = "";
  try {
    await api(`/api/autopilot/channels/${encodeURIComponent(ch.id)}`, { method: "PATCH", body });
    await load();
  } catch (err) {
    fail(err, out);
  }
}

/* ---- the queue ------------------------------------------------------------------------------------------------- */

function dayKey(iso) {
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" });
}

function timeOf(iso) {
  return iso ? new Date(iso).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
}

function localInput(iso) {
  const d = iso ? new Date(iso) : new Date(Date.now() + 3600e3);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

async function act(button, path, opts) {
  await busy(button, async () => {
    try {
      await api(path, opts);
      await load();
    } catch (err) {
      fail(err);
    }
  });
}

function itemRow(item) {
  const actions = el("td", { class: "actions" });
  const base = `/api/autopilot/queue/${encodeURIComponent(item.id)}`;
  actions.append(el("a", { class: "btn btn--ghost btn--sm", href: item.download_url, download: "", "data-track": "autopilot-download", text: "Download" }));
  if (item.remote_url) actions.append(el("a", { class: "btn btn--ghost btn--sm", href: item.remote_url, target: "_blank", rel: "noopener", "data-track": "autopilot-open-post", text: "Open" }));
  const row = el("tr", {},
    el("td", { class: "num", text: item.status === "queued" ? (timeOf(item.slot_at) || "Paused") : timeOf(item.posted_at || item.slot_at) }),
    el("td", {}, el("strong", { text: item.title || "Short" }),
      item.message ? el("span", { class: "table__note", text: item.message }) : null,
      item.views != null ? el("span", { class: "table__note", text: plural(item.views, "view", "views") }) : null),
    el("td", {}, el("span", { class: `badge ${BADGE[item.status] || ""}`, text: LABEL[item.status] || item.status })),
    actions);
  if (item.can_post_now) {
    const now = el("button", { class: "btn btn--sm", type: "button", "data-track": "autopilot-post-now", text: "Post now" });
    now.addEventListener("click", () => act(now, `${base}/post-now`, { method: "POST" }));
    actions.append(now);
  }
  if (item.can_edit) {
    const edit = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": "autopilot-edit", text: "Edit" });
    edit.addEventListener("click", () => {
      const editor = editRow(item, base);
      row.after(editor);
      edit.disabled = true;
      $("input", editor).focus();
    });
    actions.append(edit);
  }
  if (item.can_skip) {
    const skip = el("button", { class: "link-btn small", type: "button", "data-track": "autopilot-skip", text: "Skip" });
    skip.addEventListener("click", () => act(skip, `${base}/skip`, { method: "POST" }));
    actions.append(skip);
  }
  return row;
}

function editRow(item, base) {
  const id = `ap-edit-${item.id}`;
  const title = el("input", { class: "input", id: `${id}-title`, maxlength: 100, value: item.title || "" });
  const when = el("input", { class: "input", id: `${id}-at`, type: "datetime-local", value: localInput(item.slot_at) });
  const error = el("p", { class: "error-text", role: "alert" });
  const save = el("button", { class: "btn btn--accent btn--sm", type: "submit", "data-track": "autopilot-edit-save", text: "Save" });
  const form = el("form", { class: "stack-form", novalidate: true },
    el("div", { class: "field" }, el("label", { class: "label", for: title.id, text: "Title" }), title),
    el("div", { class: "field" }, el("label", { class: "label", for: when.id, text: "Post at" }), when),
    el("div", { class: "cluster" }, save), error);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const body = { title: title.value };
    if (when.value) body.at = new Date(when.value).toISOString();
    busy(save, async () => {
      try {
        await api(base, { method: "PATCH", body });
        await load();
      } catch (err) {
        fail(err, error);
      }
    });
  });
  return el("tr", {}, el("td", { colspan: 4 }, form));
}

function table(items) {
  return el("div", { class: "table-wrap" }, el("table", { class: "table" },
    el("thead", {}, el("tr", {}, el("th", { scope: "col", class: "num", text: "Time" }), el("th", { scope: "col", text: "Short" }),
      el("th", { scope: "col", text: "Status" }),
      el("th", { scope: "col", class: "actions" }, el("span", { class: "visually-hidden", text: "Actions" })))),
    el("tbody", {}, items.map(itemRow))));
}

function renderQueue(items) {
  const box = $("[data-ap-queue]");
  box.textContent = "";
  const upcoming = items.filter((i) => i.status === "queued");
  const done = items.filter((i) => i.status !== "queued");
  const days = new Map();
  upcoming.forEach((i) => {
    const key = i.slot_at ? dayKey(i.slot_at) : "Not planned yet";
    if (!days.has(key)) days.set(key, []);
    days.get(key).push(i);
  });
  if (!items.length) box.append(el("p", { class: "muted", text: "Nothing yet. Shorts from your next upload show up here with the time each one goes out." }));
  days.forEach((rows, key) => box.append(el("h3", { class: "title", text: key }), table(rows)));
  if (done.length) box.append(el("h3", { class: "title", text: "Recent" }), table(done.slice(0, 30)));
}

/* ---- the page -------------------------------------------------------------------------------------------------- */

async function load() {
  const error = $("[data-ap-error]");
  reveal(error, false);
  try {
    overview = await api("/api/autopilot");
  } catch (err) {
    error.textContent = err.message;
    reveal(error, true);
    return;
  }
  const included = overview.plan.included;
  reveal($("[data-ap-upsell]"), !included);
  $("[data-ap-upsell-text]").textContent = upsellText(overview.upsell || []);
  const posting = $("[data-ap-posting]");
  posting.textContent = overview.posting.message;
  posting.className = `notice notice--wide${overview.posting.on ? " notice--ok" : ""}`;
  reveal(posting, included);
  const channels = overview.channels || [];
  reveal($("[data-ap-add]"), included && channels.length < overview.plan.channels);
  // Only the customer's own channel: one they connected in Settings (the server refuses any other).
  const yt = overview.youtube;
  const added = new Set(channels.map((c) => c.channel_id));
  const own = (yt.channels || []).filter((c) => !added.has(c.channel_id));
  const form = $("[data-ap-add-form]");
  reveal(form, yt.connectable && own.length > 0);
  reveal($("[data-ap-connect]"), yt.connectable && own.length === 0);
  if (!yt.connectable || !own.length) $("[data-ap-add-note]").textContent = yt.message;
  if (own.length && !form.elements.channel.value) form.elements.channel.value = own[0].channel_id;
  const list = $("[data-ap-channels]");
  list.textContent = "";
  channels.forEach((ch) => list.append(channelCard(ch)));
  $("[data-ap-tz]").textContent = overview.timezone;
  reveal($("[data-ap-queue-section]"), channels.length > 0);
  if (channels.length) {
    try {
      renderQueue((await api("/api/autopilot/queue")).items || []);
    } catch (err) {
      fail(err, $("[data-ap-queue]"));
    }
  }
}

$("[data-ap-add-form]").addEventListener("submit", (e) => {
  e.preventDefault();
  const form = e.currentTarget;
  const out = $("[data-ap-add-error]");
  out.textContent = "";
  busy(form.querySelector("[type=submit]"), async () => {
    try {
      await api("/api/autopilot/channels", { method: "POST", body: { channel: form.elements.channel.value.trim() } });
      form.reset();
      await load();
    } catch (err) {
      fail(err, out);
    }
  });
});

load();
