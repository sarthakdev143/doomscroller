# The home page, short (direction E)

The home page (`saas/web/templates/redesign/e.html`, data from `saas/web/redesign.py` `e_context`) says one thing:
**Shorts in Hindi and 12 more Indian languages, from your long videos, for ₹0.30 a minute** (the count and the price
are data). Then it proves it and gets out of the way. The review behind this cut is `docs/saas/ux-review.md`.

## The arc

1. **Hero: the position.** "For Indian creators", the H1 (Hindi plus the other Indian languages, from the registry),
   one line on what comes out and the price per minute, Google's button and "or join with email", and beside them
   the free tier and, while signup needs an invite, that the waitlist opens in batches. The real Short plays.
2. **The trailer card.** Landing D's film in the shared modal.
3. **Proof** (`proof`): the three real Shorts the pipeline cut, then the app's own screenshots (the editor and a
   finished, scored Short).
4. **Outcomes** (`outcomes`, `#features`): four things a generic clipper does not own, two by two, each one line and a
   link to its content page: Indian languages (the chips are the registry), translated captions (only while the job
   options have them), long highlights (only while the job options have them), and Autopilot ("Coming" until a plan on
   sale has it and YouTube posting is on). One "Also" line names the rest.
5. **The price** (`compare`): Opus Clip on four rows (price, free, Hindi, captions) and every tool's lowest price per
   minute, each linked to its source; "the lowest here" only while the data says so. The rest is on /alternatives/.
6. **Pricing**, **six questions**, **the way in** (the same Google button and the waitlist form).

## Flags

- `highlights` in the job options' `output`, `caption_languages` in the job options: their outcome shows only then.
- `SAAS_AUTOPILOT_ON_SALE` (default off): the Autopilot plan is listed on the home page, /pricing and the content pages
  only when it is on. Read once, in `saas/web/policy.on_sale`; the deploy script sets it.
- Autopilot reads "Coming as each platform approves us" until `SAAS_PUBLISH_YOUTUBE` is `on`.

## Rules

No stock filler, no testimonials, no counters, no logos of others. Every figure is the catalog's, config's, code's or a
source's (tests/saas/test_web_redesign_e.py, tests/saas/test_web_home_story.py).
