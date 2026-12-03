// Posting a clip from its publish package (saas/publish). Loaded on /app/jobs/{id} only when a platform is switched
// on for this account; app-job.js fires "ds:package" after it draws a clip's package, and each platform's tab gets
// its own posting form, its connected accounts and the clip's posts there (with status, cancel and retry).
//
// TikTok's form follows TikTok's content-sharing guidelines, which its audit checks: the creator's nickname, a
// privacy choice from their own options with nothing preselected, interactions off unless turned on (and greyed out
// where the creator has them off), the commercial-content disclosure, and the music-usage consent line.
import { api, busy, dateTime, el, fail } from "./api.js";
import { NAMES, announceConnect } from "./app-publish-common.js";
import { toast } from "./site.js";

const PKG = { youtube_shorts: "youtube", instagram_reels: "instagram", tiktok: "tiktok" };
const WORKING = ["uploading", "processing", "checking"];
const STATE = {
  scheduled: "Scheduled", uploading: "Uploading", processing: "Processing", checking: "Checking",
  published: "Posted", failed: "Didn’t go out", canceled: "Canceled",
};
const TT_PRIVACY = {
  PUBLIC_TO_EVERYONE: "Everyone", MUTUAL_FOLLOW_FRIENDS: "Friends", FOLLOWER_OF_CREATOR: "Followers", SELF_ONLY: "Only me",
};
const TT_MUSIC = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en";
const TT_BRANDED = "https://www.tiktok.com/legal/page/global/bc-policy/en";
const timers = new Map();
let uid = 0;

document.addEventListener("ds:package", (e) => {
  const { clip, box, data } = e.detail || {};
  if (clip && box) draw(clip, box, data);
});
announceConnect();

async function draw(clip, box, pkg) {
  let view;
  try {
    view = await api(`/api/publish/clips/${encodeURIComponent(clip.id)}`);
  } catch (_) {
    return; // posting off for this account, or the clip is gone: the package stays as it was
  }
  if (!view.enabled) return;
  box.querySelectorAll('[role="tabpanel"][data-platform]').forEach((panel) => {
    const platform = PKG[panel.dataset.platform];
    if (!view.platforms[platform]) return;
    const suggested = pkg?.platforms?.[panel.dataset.platform]?.suggested_times || [];
    const redraw = async () => {
      try {
        const fresh = await api(`/api/publish/clips/${encodeURIComponent(clip.id)}`);
        if (fresh.platforms[platform]) mount(panel, clip, platform, fresh, suggested, redraw);
      } catch (err) {
        fail(err);
      }
    };
    mount(panel, clip, platform, view, suggested, redraw);
  });
}

function mount(panel, clip, platform, view, suggested, redraw) {
  panel.querySelector(`[data-publish="${platform}"]`)?.remove();
  const p = view.platforms[platform];
  const posts = (view.posts || []).filter((x) => x.platform === platform);
  const wrap = el("div", { class: "stack", "data-publish": platform });
  wrap.append(el("p", { class: "label package__times-label", text: `Post it to ${NAMES[platform]} from here` }));
  if (posts.length) {
    wrap.append(el("ul", { class: "sessions", "aria-label": `${NAMES[platform]} posts of this clip` },
      posts.map((post) => postRow(post, redraw))));
  }
  if (!p.configured) {
    wrap.append(el("p", { class: "hint", text: `Posting to ${NAMES[platform]} isn’t set up yet.` }));
    panel.append(wrap);
    return;
  }
  const back = `${window.location.pathname}${window.location.search}`;
  const connect = (text, cls = "btn btn--sm") => el("a", { class: cls, href: `${p.connect_url}?next=${encodeURIComponent(back)}`,
    "data-track": `publish-connect-${platform}`, text });
  if (!p.connections.length) {
    wrap.append(el("p", { class: "cluster" }, connect(`Connect ${NAMES[platform]}`)),
      el("p", { class: "hint", text: connectHint(platform) }));
    panel.append(wrap);
    return;
  }
  p.connections.filter((c) => c.needs_reconnect).forEach((c) => {
    wrap.append(el("p", { class: "notice" }, `${c.account.name || NAMES[platform]} needs connecting again. `,
      el("a", { href: `${c.reconnect_url}?next=${encodeURIComponent(back)}`, "data-track": `publish-reconnect-${platform}`,
        text: "Connect again" })));
  });
  const accounts = p.connections.filter((c) => c.status === "active");
  if (accounts.length) wrap.append(postForm(clip, platform, p, accounts, suggested, view.duration_s, redraw));
  wrap.append(el("p", { class: "hint" }, connect("Connect another account", "btn btn--ghost btn--sm")));
  panel.append(wrap);
}

function connectHint(platform) {
  if (platform === "youtube") return "You’ll pick the channel on Google’s screen. We only ask to upload videos and see which channel it is.";
  if (platform === "instagram") return "Needs an Instagram professional account (Creator or Business). We only ask to post and see the account name.";
  return "You’ll sign in on TikTok. We only ask to post videos and see your display name.";
}

/* ---- posts -------------------------------------------------------------------------------------------------- */

function postRow(post, redraw) {
  const account = post.connection?.account?.name || NAMES[post.platform];
  const tone = post.status === "published" ? "badge--ok" : post.status === "failed" ? "badge--danger"
    : post.status === "canceled" ? "" : "badge--live";
  const when = post.scheduled_for ? dateTime(post.scheduled_for) : "";
  const meta = el("p", { class: "sessions__meta" }, el("span", { class: `badge ${tone}`, text: STATE[post.status] || post.status }),
    el("span", { text: account }),
    when && ["scheduled", "published"].includes(post.status) ? el("span", { text: post.status === "published" && !post.native_schedule ? dateTime(post.published_at || post.scheduled_for) : `for ${when}` }) : null);
  const lines = [meta];
  const message = post.status === "failed" ? post.error?.message : post.notice;
  if (message) lines.push(el("p", { class: post.status === "failed" ? "error-text small" : "hint", text: message }));
  const action = el("div", { class: "sessions__action cluster" });
  if (post.remote_url) {
    action.append(el("a", { class: "btn btn--sm", href: post.remote_url, target: "_blank", rel: "noopener",
      "data-track": `publish-open-${post.platform}`, text: "Open" }));
  }
  if (post.can_cancel) {
    const b = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": `publish-cancel-${post.platform}`, text: "Cancel" });
    b.addEventListener("click", () => busy(b, async () => {
      try {
        await api(`/api/publish/posts/${encodeURIComponent(post.id)}/cancel`, { method: "POST" });
        toast("Canceled.");
        redraw();
      } catch (err) {
        fail(err);
        redraw();
      }
    }));
    action.append(b);
  }
  if (post.can_retry) {
    const b = el("button", { class: "btn btn--sm", type: "button", "data-track": `publish-retry-${post.platform}`, text: "Try again now" });
    b.addEventListener("click", () => {
      if (post.error?.code === "unknown_outcome"
        && !window.confirm("We couldn’t tell whether it went out. Check the account first: sending it again could post it twice. Send it again?")) return;
      busy(b, async () => {
        try {
          await api(`/api/publish/posts/${encodeURIComponent(post.id)}/retry`, { method: "POST", body: {} });
          toast("Trying again.");
          redraw();
        } catch (err) {
          fail(err);
        }
      });
    });
    action.append(b);
  }
  watch(post, redraw);
  return el("li", { class: "sessions__item" }, el("div", { class: "sessions__who" }, ...lines), action);
}

/** Follow a post that is on its way, and redraw when its status changes. */
function watch(post, redraw) {
  clearTimeout(timers.get(post.id));
  const soon = post.status === "scheduled" && (post.native_schedule
    || (post.scheduled_for && new Date(post.scheduled_for).getTime() - Date.now() < 120000));
  if (!WORKING.includes(post.status) && !soon) return;
  timers.set(post.id, setTimeout(async () => {
    try {
      const now = await api(`/api/publish/posts/${encodeURIComponent(post.id)}`);
      if (now.status !== post.status || now.notice !== post.notice) redraw();
      else watch(now, redraw);
    } catch (_) {
      /* stop following; the next visit shows the result */
    }
  }, 6000));
}

/* ---- the form ----------------------------------------------------------------------------------------------- */

function field(label, control, hint) {
  const id = control.id || `pub-${++uid}`;
  control.id = id;
  return el("div", { class: "field" }, el("label", { class: "label", for: id, text: label }), control,
    hint ? el("p", { class: "hint", text: hint }) : null);
}

function seg(name, label, choices, checked) {
  const head = `pub-${++uid}`;
  return el("div", { class: "field" }, el("span", { class: "label", id: head, text: label }),
    el("div", { class: "seg", role: "radiogroup", "aria-labelledby": head }, choices.map(([value, text]) =>
      el("label", { "data-track": `publish-${name}-${value}` },
        el("input", { type: "radio", name, value, checked: value === checked, required: true }), el("span", { text })))));
}

function toggle(name, title, detail, { checked = false, disabled = false } = {}) {
  return el("label", { class: "switch" }, el("span", { class: "switch__text" }, el("strong", { text: title }),
    detail ? el("span", { text: detail }) : null),
  el("input", { type: "checkbox", name, checked, disabled, "data-track": `publish-${name}` }));
}

function localInput(date) {
  const pad = (n) => String(n).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function whenFields(form, suggested, submit) {
  const box = el("div", { class: "stack" });
  const choice = seg("when", "When", [["now", "Now"], ["later", "Later"]], "now");
  const input = el("input", { class: "input", type: "datetime-local", name: "at", min: localInput(new Date()) });
  const later = el("div", { class: "stack", hidden: true }, field("Date and time", input, "In your browser’s time zone."));
  if (suggested.length) {
    later.append(el("p", { class: "cluster" }, suggested.map((t) => {
      const b = el("button", { class: "btn btn--ghost btn--sm", type: "button", "data-track": "publish-suggested-time",
        text: `${String(t.local).slice(11, 16)} ${t.day || ""}`.trim() });
      b.addEventListener("click", () => { input.value = localInput(new Date(t.utc)); });
      return b;
    })));
  }
  choice.addEventListener("change", () => {
    const isLater = form.elements.when.value === "later";
    later.hidden = !isLater;
    submit.lastChild.textContent = isLater ? "Schedule" : "Post now";
  });
  box.append(choice, later);
  return box;
}

function postForm(clip, platform, p, accounts, suggested, duration, redraw) {
  const form = el("form", { class: "stack-form", novalidate: true, "data-track-mask": "" });
  const out = el("p", { class: "save-state", role: "status" });
  const submit = el("button", { class: "btn btn--accent btn--sm", type: "submit", "data-track": `publish-submit-${platform}` },
    el("span", { class: "spinner", "aria-hidden": "true" }), el("span", { text: "Post now" }));

  if (accounts.length > 1) {
    form.append(field("Account", el("select", { class: "select", name: "account" },
      accounts.map((a) => el("option", { value: a.id, text: a.account.name || a.account.handle || a.label })))));
  } else {
    form.append(el("p", { class: "hint" }, "Posting as ", el("strong", { text: accounts[0].account.name || accounts[0].account.handle || NAMES[platform] })));
  }
  const d = p.defaults || {};
  if (platform === "youtube") {
    form.append(field("Title", el("input", { class: "input", name: "title", maxlength: "100", dir: "auto", value: d.title || "" })),
      field("Description", el("textarea", { class: "textarea", name: "caption", rows: "4", maxlength: "5000", dir: "auto" }, d.caption || "")));
  } else {
    form.append(field("Caption", el("textarea", { class: "textarea", name: "caption", rows: "4", maxlength: "2200", dir: "auto" }, d.caption || "")));
  }

  let tiktok = null;
  if (platform === "youtube") youtubeFields(form, p);
  else if (platform === "instagram") form.append(el("div", { class: "switches" }, toggle("share_to_feed", "Also show it in your feed", "Reels always appear in the Reels tab", { checked: true })));
  else tiktok = tiktokFields(form, accounts, duration, submit);

  form.append(whenFields(form, suggested, submit));
  form.append(el("div", { class: "cluster" }, submit, out));

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    out.textContent = "";
    const account = form.elements.account ? form.elements.account.value : accounts[0].id;
    const body = { clip_id: clip.id, connection_id: account, caption: form.elements.caption.value, options: {} };
    if (form.elements.title) body.title = form.elements.title.value.trim();
    if (form.elements.when.value === "later") {
      if (!form.elements.at.value) {
        out.textContent = "Pick a date and time.";
        return;
      }
      body.at = new Date(form.elements.at.value).toISOString();
    }
    if (platform === "youtube") {
      if (!form.elements.privacy.value || !form.elements.kids.value) {
        out.textContent = "Choose who can see it and whether it’s made for kids.";
        return;
      }
      if (!form.elements.guidelines.checked) {
        out.textContent = "Confirm it follows YouTube’s Community Guidelines.";
        return;
      }
      body.options = { privacy: form.elements.privacy.value, made_for_kids: form.elements.kids.value === "yes",
        synthetic_media: form.elements.synthetic_media.checked, paid_promotion: form.elements.paid_promotion.checked,
        guidelines: true };
    } else if (platform === "instagram") {
      body.options = { share_to_feed: form.elements.share_to_feed.checked };
    } else {
      const problem = tiktok.check();
      if (problem) {
        out.textContent = problem;
        return;
      }
      Object.assign(body, tiktok.body());
    }
    await busy(submit, async () => {
      try {
        const post = await api("/api/publish/posts", { method: "POST", body });
        toast(post.scheduled_for && body.at ? `Scheduled for ${dateTime(post.scheduled_for)}.` : `On its way to ${NAMES[platform]}.`);
        redraw();
      } catch (err) {
        out.textContent = err.message;
      }
    });
  });
  return form;
}

function youtubeFields(form, p) {
  form.append(seg("privacy", "Who can see it", [["public", "Public"], ["unlisted", "Unlisted"], ["private", "Private"]], ""));
  form.append(seg("kids", "Is it made for kids?", [["no", "No, it’s not"], ["yes", "Yes, it’s made for kids"]], ""));
  form.append(el("div", { class: "switches" },
    toggle("synthetic_media", "Altered or synthetic content", "Realistic footage made or changed with AI. YouTube asks you to say so."),
    toggle("paid_promotion", "Includes paid promotion", "A sponsor, product placement or endorsement")));
  form.append(el("label", { class: "check" }, el("input", { type: "checkbox", name: "guidelines", required: true, "data-track": "publish-youtube-guidelines" }),
    el("span", {}, "It follows YouTube’s ", el("a", { href: "https://www.youtube.com/howyoutubeworks/policies/community-guidelines/", target: "_blank", rel: "noopener", text: "Community Guidelines" }))));
  form.append(el("p", { class: "hint" }, "Posting uses YouTube’s API, so YouTube’s ",
    el("a", { href: "https://www.youtube.com/t/terms", target: "_blank", rel: "noopener", text: "Terms of Service" }), " apply."));
  const q = p.quota;
  if (q && q.limit && q.used >= q.limit) {
    form.append(el("p", { class: "hint", text: "Today’s YouTube uploads for our app are used up. A post for now goes out after midnight Pacific time, if that’s within a few hours." }));
  }
}

function tiktokFields(form, accounts, duration, submit) {
  const box = el("div", { class: "stack" }, el("p", { class: "hint", text: "Loading your TikTok settings…" }));
  form.append(box);
  let info = null;
  const inboxOnly = (id) => !((accounts.find((a) => a.id === id) || accounts[0]).scopes || []).includes("video.publish");
  const load = async () => {
    const account = form.elements.account ? form.elements.account.value : accounts[0].id;
    box.textContent = "";
    if (inboxOnly(account)) {
      info = { inboxOnly: true };
      submit.disabled = false;
      box.append(el("input", { type: "hidden", name: "mode", value: "inbox" }),
        el("p", { class: "hint", text: "It goes to your TikTok inbox. Open the notification in the TikTok app to finish editing and post it." }));
      return;
    }
    box.append(el("p", { class: "hint", text: "Loading your TikTok settings…" }));
    try {
      info = (await api(`/api/publish/connections/${encodeURIComponent(account)}/creator`)).creator;
    } catch (err) {
      box.textContent = "";
      box.append(el("p", { class: "notice notice--error", text: err.message }));
      submit.disabled = true;
      return;
    }
    submit.disabled = false;
    box.textContent = "";
    const inbox = el("div", { class: "seg", role: "radiogroup", "aria-label": "How to post" },
      [["direct", "Post it"], ["inbox", "Send to my TikTok inbox"]].map(([v, t]) =>
        el("label", { "data-track": `publish-tiktok-mode-${v}` }, el("input", { type: "radio", name: "mode", value: v, checked: v === "direct" }), el("span", { text: t }))));
    const privacy = el("select", { class: "select", name: "privacy_level", required: true },
      el("option", { value: "", selected: true, disabled: true, text: "Choose who can see it" }),
      (info.privacy_level_options || []).map((o) => el("option", { value: o, text: TT_PRIVACY[o] || o })));
    const off = (flag) => (flag ? { disabled: true } : {});
    const interactions = el("div", { class: "switches" },
      toggle("allow_comment", "Allow comments", info.comment_disabled ? "Turned off in your TikTok settings" : "", off(info.comment_disabled)),
      toggle("allow_duet", "Allow Duet", info.duet_disabled ? "Turned off in your TikTok settings" : "", off(info.duet_disabled)),
      toggle("allow_stitch", "Allow Stitch", info.stitch_disabled ? "Turned off in your TikTok settings" : "", off(info.stitch_disabled)));
    const disclose = toggle("disclose", "Disclose commercial content", "Say so if this promotes yourself, a brand, a product or a service");
    const kinds = el("div", { class: "switches", hidden: true },
      toggle("brand_organic", "Your brand", "You’re promoting yourself or your own business. TikTok labels it “Promotional content”."),
      toggle("brand_content", "Branded content", "You’re promoting another brand or a third party. TikTok labels it “Paid partnership”."));
    const aigc = toggle("is_aigc", "Made with AI", "TikTok labels it AI-generated");
    const consent = el("p", { class: "hint" });
    const direct = el("div", { class: "stack" }, field("Who can see it", privacy), interactions,
      el("div", { class: "switches" }, disclose, aigc), kinds);
    const tooLong = info.max_video_post_duration_sec && duration > info.max_video_post_duration_sec;
    box.append(el("p", { class: "hint" }, "Posting to ", el("strong", { text: info.nickname || info.username || "your TikTok account" })));
    if (tooLong) box.append(el("p", { class: "notice notice--error", text: `This account can post videos up to ${info.max_video_post_duration_sec} seconds.` }));
    box.append(inbox, direct, consent,
      el("p", { class: "hint", text: "After you post, it can take a few minutes to appear on your profile." }));
    const sync = () => {
      const isDirect = form.elements.mode.value !== "inbox";
      direct.hidden = !isDirect;
      kinds.hidden = !form.elements.disclose.checked;
      const branded = form.elements.disclose.checked && form.elements.brand_content.checked;
      const own = [...privacy.options].find((o) => o.value === "SELF_ONLY");
      if (own) {
        own.disabled = branded;
        own.textContent = branded ? "Only me (not for branded content)" : TT_PRIVACY.SELF_ONLY;
        if (branded && privacy.value === "SELF_ONLY") privacy.value = "";
      }
      consent.textContent = "";
      if (!isDirect) {
        consent.append("It goes to your TikTok inbox. Open the notification in the TikTok app to finish editing and post it.");
      } else if (branded) {
        consent.append("By posting, you agree to TikTok’s ", el("a", { href: TT_BRANDED, target: "_blank", rel: "noopener", text: "Branded Content Policy" }),
          " and ", el("a", { href: TT_MUSIC, target: "_blank", rel: "noopener", text: "Music Usage Confirmation" }), ".");
      } else {
        consent.append("By posting, you agree to TikTok’s ", el("a", { href: TT_MUSIC, target: "_blank", rel: "noopener", text: "Music Usage Confirmation" }), ".");
      }
      submit.disabled = Boolean(tooLong && isDirect);
    };
    form.addEventListener("change", sync);
    sync();
  };
  if (form.elements.account) form.elements.account.addEventListener("change", load);
  load();
  return {
    check() {
      if (!info) return "Your TikTok settings haven’t loaded yet.";
      if (info.inboxOnly || form.elements.mode.value === "inbox") return "";
      if (!form.elements.privacy_level.value) return "Choose who can see it.";
      if (form.elements.disclose.checked && !form.elements.brand_organic.checked && !form.elements.brand_content.checked) {
        return "Choose Your brand, Branded content, or both, or turn off the disclosure.";
      }
      return "";
    },
    body() {
      if (info.inboxOnly || form.elements.mode.value === "inbox") return { mode: "inbox", options: {} };
      const disclose = form.elements.disclose.checked;
      return {
        mode: "direct",
        options: {
          privacy_level: form.elements.privacy_level.value,
          allow_comment: form.elements.allow_comment.checked,
          allow_duet: form.elements.allow_duet.checked,
          allow_stitch: form.elements.allow_stitch.checked,
          brand_organic: disclose && form.elements.brand_organic.checked,
          brand_content: disclose && form.elements.brand_content.checked,
          is_aigc: form.elements.is_aigc.checked,
          consent: true, // the person pressed Post under the consent line above
        },
      };
    },
  };
}
