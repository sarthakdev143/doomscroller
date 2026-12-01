# Landing direction E: the plain product page (spec)

The owner on D (2026-12-01): the concept and the dark cinematic mood stay, but a scroll-driven film of one-liners
"doesn't feel like a website for someone doing serious business or selling seriously good software". E is the page a
buyer of serious software expects, in D's look: the near-black stage, warm off-white ink, Inter only, 8 px ways in,
the red for what is live (the logo's blade, a Short that is playing) and yellow only in the captions' own pictures.

## What is on it, in order

1. A slim translucent header: the logo, How it works, Features, Pricing, FAQ, and "Continue with Google" (Google's own button wording, owner 2026-12-01).
2. The hero: what it does and for whom, one line with the differentiators (whole sentences, captions, the publish
   package, English and Hindi, the price per minute), "Continue with Google" and "or join with email", and the product's
   own Short playing muted beside two more.
3. The facts at a glance: the price per minute, the free tier, the formats, the languages, no cap on Shorts per video,
   the number of link sources.
4. How it works, in three steps.
5. Features: caption styles (their real stills), edit by transcript, B-roll, reaction memes, API and MCP, the four
   formats, the publish package (the hero Short's real one), English and Hindi.
6. The app: screenshots of the editor and a finished job.
7. The comparison: Opus Clip row by row, and a minute of video on each tool's cheapest plan its comparison page
   shows.
8. Pricing: free, packs and monthly plans, linking to /pricing.
9. Eight questions.
10. The way in (#join): Google, or the waitlist form; then the footer with the content pages, the legal links, the
    contact address and who runs the service.

No logos of others, testimonials, ratings, user counts or invented numbers; no reassurance lines.

## Where every fact comes from

Nothing is typed into the page (saas/web/redesign.py `e_context`, beside `d_context`):

- prices, the free tier, the charge rule, packs and plans: saas/billing/seed_catalog.json and config, through
  `content.ours` and `content.price_rows` (the facts the content pages state);
- formats and languages: the job options' model (saas/jobs/service.py `JobOptions`); caption styles: `CAPTION_STYLES`
  with the picker's labels; link sources and re-renders: config; what Hindi clips get: `content.hindi_copy` (the one
  place that is decided);
- Opus Clip's rows and each tool's price per minute (the cheapest plan its comparison page charts, from the
  vendor's own page; second-hand and promotional prices stay out, as they do there): `content.RIVALS`, each figure
  held to docs/saas/competitive-analysis-2026-11.md by tests/saas/test_web_content.py; ours is the cheapest pack's
  minute, so the bar never flatters us (the monthly plans go lower);
- the Shorts: static/media/d/shorts.json (the same files as D);
- the app's screenshots (static/media/e/): the app-ui-preview workflow's run 46610036190 (team/ui-inter at 2f44fe3),
  the app on scratch seeded demo data (scripts/app_preview/seed.py, the user asha@example.com), cropped and encoded
  as WebP; never a customer's work. Re-shoot them when the app's look changes.

tests/saas/test_web_redesign_e.py checks each of these against its source, and each of the eight answers against what
it rests on.

## The way in

"Continue with Google" links to `/auth/google/start?intent=waitlist`; the export points it at the app's origin
(`SAAS_APP_URL`, else edge-app/app-origin.json), as it does every link into the app. "Or join with email" goes to the
shared waitlist form at #join (the content pages' calls to action land there too) and static/js/e.js puts the cursor in
it; a join ends on /waitlist/thanks like every other page's form.

## Shared with every marketing page (2026-12-01 polish)

- **One motion system**, static/css/site.css (loaded after each page's own sheet, and by the sign-in pages): timing
  tokens (`--motion-fast/base/slow`, `--ease-out`), the cross-fade between same-origin pages (View Transitions), the
  press and lift of controls, a modal's entrance, sections that rise in (`data-reveal`, site.js), and reduced motion
  handled once, at its end. The pages' own sheets keep no motion for the shared controls.
- **One header behaviour**: the header's way in (`data-head-cta`) shows only once the hero's (`data-hero-cta`) has
  scrolled away (site.js); without the script it stays hidden and the hero's is the way in.
- **One footer**, partials/site_footer.html; the operator's name links to `SAAS_OPERATOR_URL` everywhere a page names
  them (partials/operator.html, `operator` in routes.common_context).
- **One modal pattern**, site.js `modals()` + partials/media_modal.html: the trailer ("Watch the trailer",
  static/media/e/trailer-*, made by scripts/landing_film/trailer.py from D's frames) loads only when it opens and
  pauses when it closes; the hero Short waits meanwhile and has its own sound toggle (`aria-pressed`).
- **One wording for the billing rules**, saas/web/policy.py (`policy` in every template): prices exclude GST; money
  is never refunded; a failed or cancelled job uses no credits.
- **Parts fed by data**, partials/e_parts.html (glance, steps, questions), shared with the Hindi page (/hi/, E's look,
  no English Shorts); the coming storytelling home page extends them.

## Motion and weight

No WebGL and no loader: the first screen is server-painted text and a poster. static/js/e.js starts the hero's Short
only after the page has loaded, only while it is on screen, and never by itself under reduced motion or Save-Data (the
button plays it); the button pauses it. The side Shorts are posters, the screenshots and caption stills load lazily.

## Switching

- Preview: `/preview/e/` with `scripts/saas_export_static.py --previews` (noindex, not in the sitemap).
- Home page: `SAAS_LANDING=e` (or `--landing e`). It ships D's Shorts and stills (the content pages show them) and
  static/media/e/, never D's film. scripts/deploy_site.ps1 still says `d` until the owner approves E.
- Review: the landing-preview workflow with `page` none and `shots` `/preview/e/` (scripts/landing_preview/shots.py:
  1440x900 and 390x844, the fold, a screen at a time, an open question, and a report of overflow and errors).
