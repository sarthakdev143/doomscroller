# UX and conversion review: the site and the signed-in app (2026-12-03)

Owner's brief: "too much text all around, and it's not convincing enough to make me buy the subscription or even try
the tool", and "it's just another clipping tool; the clipping trend is gone". Goal: a visitor tries it (the first 10
Shorts are free), then pays. Less text, a sharper position, the same honesty rules (no fake testimonials, counters or
claims; anything not live is "coming"; every number comes from the data).

How it was looked at: the site exported with `scripts/saas_export_static.py` and the deploy script's settings, served
from `edge/public`; the app run locally on `scripts/app_preview/seed.py`'s demo data with the mock engine. Every screen
captured with reduced motion at 1366x768 and 390x844 (home, pricing, sign-in, empty dashboard, dashboard, new job,
waiting job, finished job, failed job, editor, billing for a paid and a fresh account), before and after. References
(Inspo, one `recommend`): burb.co, novu.co, vimcal.com: dark creator and SaaS pages where one lead idea gets the big
tile and the rest are short supporting tiles. The project's own look (direction E) was kept.

## The position

**The one sentence a creator remembers:**

> Shorts in Hindi and 12 more Indian languages, from your long videos, for ₹0.30 a minute.

Why this and not "the last clipping tool you'll need": the old H1 used the very word ("clipping tool") the market is
tired of and made a claim nobody can check. The new one names who it is for (Indian creators), what no generic clipper
owns (the Indian languages, picked from the speech itself; Opus Clip lists Hindi as not supported, OP9 on the
comparison), and the hardest proof on the page (the price, which the comparison bars back with sources). Every number is
data: the 13 Indian languages are the registry's languages with an India locale (`redesign.language_facts()["indian"]`),
the price is the cheapest pack's minute.

**Hero, as shipped:**

- Label: For Indian creators
- H1: Shorts in Hindi and 12 more Indian languages.
- Line: From your podcasts, streams and matches: cut on the sentence, captioned, ready to post. English too. ₹0.30 a
  minute of video.
- Button: Continue with Google (Google's wording, kept), or join with email
- Under it: Your first 10 Shorts are free. We let people in from the waitlist in batches. (the second sentence only
  while `launch_mode` is `waitlist`)

## The 5-second test

| Screen | What a visitor understands in 5 seconds | What they're unsure about |
|---|---|---|
| Home, before | A clipping tool; English and Hindi; ₹0.30 a minute; a MrBeast Short plays. | Why this one over the clippers they know; that "Continue with Google" puts them on a waitlist (said only at the very bottom). |
| Home, after | Shorts in Hindi and other Indian languages, from long videos, ₹0.30 a minute, 10 free, waitlist. | Whether the Hindi output looks good: the only real Shorts are English (see problem 3). |
| Pricing | Packs and plans in rupees. | Which one to pick for a first purchase (no "start here"). Not changed in this pass. |
| Sign-in | Google sign-in. | Nothing major. |
| Dashboard, empty (before) | "Long video in." and a link field. | That it is free right now. |
| Dashboard, empty (after) | "Make your first Short free." and a link field; 10 free Shorts left. | Nothing major. |
| New job | Paste a link, then many options. | Where to start: before, the first card was "What to make", not the link. Now the link comes first. |
| Job waiting | A counter, stages, the source's picture. | How long, and whether to stay: the time line sat under the fold at 1366. Now shorter; still under the fold on a laptop. |
| Job done | Scored, titled Shorts, ready to download. | Why there is a watermark and how to lose it (the note had no way to act). Now it links to billing. |
| Billing | Packs and plans with Buy buttons. | What buying changes besides minutes. Now: "Any purchase takes the watermark off your next jobs." |

## Where the text was cut (words on screen, answers to closed questions not counted)

Home page, by section (counted from the exported page, before = origin/master's export):

| Section | Before | After | What happened |
|---|---:|---:|---|
| Hero (with the Short's caption) | 87 | 76 | New position; "Every claim below comes with its proof" cut. |
| At a glance | 33 | 0 | Cut: the hero and the price say it. |
| How it works | 99 | 0 | Cut: the trailer shows it, the app's empty state says it. |
| Chapter index | 62 | 0 | Cut with the chapters. |
| Moments + editor (2 chapters) | 257 | 81 | Merged into one Proof section: the real Shorts and the app's screenshots. |
| Finishing touches | 239 | 0 | One "Also" line in Outcomes; detail stays on /youtube-shorts-maker/ and /pricing. |
| Languages, highlights, Autopilot, API (4 chapters) | 569 | 188 | Four outcome cards, one line each, with links to their content pages; API to the "Also" line and /docs/. |
| The price (comparison) | 359 | 211 | Opus Clip rows cut from 7 to 4 (price, free, Hindi, captions); the bars and every source kept; full table at /alternatives/opus-clip/. |
| Pricing | 138 | 123 | Autopilot line shortened. |
| Questions | 53 (9) | 38 (6) | Kept: links, how many, how long, failed jobs, rights, Google data (Google's OAuth review wants it on the home page). Moved: languages, editing, API (answered on the content pages and /pricing). |
| Trailer card, the way in | 40 | 40 | Kept. |
| **Total** | **1,936** | **757** | **−61%** |

App screens (the page's main text at 1366, from the screenshot run):

| Screen | Before | After | Cuts |
|---|---:|---:|---|
| Dashboard, empty | 71 | 57 | Steps 25 → 10 words; "Leave the page if you like; jobs keep going." → "They keep going if you leave."; the email-confirmed notice now points at the first Short. |
| New job | 493 | 444 | Source list 12 names → "YouTube, Vimeo and 10 more sites" (16 → 12 words); highlights hint 45 → 18; formats hint 20 → 5; layout hint 15 → 10; translated captions hint 34 → 15; word-captions switch 15 → 13. Most of what is left is the 41-language pickers (controls, not prose). |
| Job, waiting | 62 | 55 | Time hint 28 → 20 words. |
| Job, done | 195 | 183 | Clips sub 14 → 7; watermark note 22 → 16 and now a link. |
| Billing (paid / fresh) | 290 / 177 | 281 / 168 | Promo explanation (13) and history line (5) cut; one upgrade reason added (9). |

## Top 10 conversion problems, ranked, and what changed

1. **The position is a commodity.** "The last clipping tool you'll need" sells clipping. *Changed:* the hero, title tag
   and Outcomes now sell Indian languages + the price; "clipper" appears only as the thing it is not.
2. **Too long to reach a decision.** 1,936 words, 8 numbered chapters and an index before the price. *Changed:* 757
   words; the price is the third section after the hero.
3. **Proof doesn't match the promise.** The only real Shorts are English (a MrBeast video); the page now promises Hindi
   first. *Changed:* three Hindi Shorts cut by the pipeline from a Sourav Joshi Vlogs video (used with his
   permission; docs/saas/landing-d-sources.md) are in `static/media/d/shorts.json` with `"language": "hi"`; the home
   page's hero and proof show them first, then the English ones.
4. **The waitlist is a surprise.** The hero said "Your first 10 Shorts are free" and "Continue with Google"; only the
   last section said "Join the waitlist". *Changed:* the hero says it under the button while `launch_mode=waitlist`.
5. **Differentiators were buried as chapters 3, 4 and 6** behind "finds the moments" and "finishes every Short", which
   every clipper claims. *Changed:* they are the four Outcome cards, each with its link.
6. **The free-to-paid moment had no handle.** The finished job's watermark note said it "goes once you buy" with no link;
   billing never said what buying changes. *Changed:* the note links to billing; billing says any purchase takes the
   watermark off the next jobs (true: `catalog.features_for` turns it off once `first_paid_at` is set).
7. **First run didn't say "free, now".** The empty dashboard said "Long video in." *Changed:* "Make your first Short
   free." while free Shorts are left and no job has run (`app-dashboard.js`).
8. **New job led with a choice, not the link.** "What to make" (Shorts / Long highlights) came before the video.
   *Changed:* the video comes first; the hints are cut to one line each.
9. **Waiting felt open-ended.** The time estimate was 28 words under the fold, and nothing says the job will notify you.
   *Changed:* "About 20 to 30 minutes for a typical video. Close the tab if you like: your Shorts will be here."
   *Not changed:* there is no "your Shorts are ready" email; adding one is the next best lever for activation.
10. **Comparison table too long to scan** (7 rows, the refunds and posting rows working against us). *Changed:* 4 rows
    that carry the position (price, free tier, Hindi, captions); the bars stay; the full table is one link away.

## First-run app path

- **Empty states.** The empty dashboard is good (one field, the sample Shorts, the balance). It now leads with the free
  Short. The three steps were cut to three short lines.
- **Waiting.** The stage strip and the counter are honest and lively. Gaps: no email when done (above); on a
  1366x768 laptop the time hint is under the fold beside the counter.
- **What "done" feels like.** Strong: "2 clips, ready to post.", a big score with its parts, the post time. The
  watermark note was the only dead end; it now leads to billing.
- **The upgrade moment.** It happens at three points: the job done (watermark), the balance running low (header and
  dashboard "Buy minutes"), and billing. Billing now gives the reason to buy in one line. Not done: a "start here" pick
  for a first purchase (the ₹99 pack is the natural one) and a short note on /pricing for the same.

## Left out on purpose

- No new sections, badges, counters or testimonials. No changes to /pricing, the content pages or the editor.
- Hindi Shorts as proof (problem 3) and a done-email (problem 9) need the owner's footage and a product change.
