# Goal

## Objective
Production-readiness audit (A-Z) of Doomscroller SaaS + control panel + edge sites, documented in `CRITIQUE.md`, then fix every confirmed defect autonomously until launch-ready.

## Definition of done
- `CRITIQUE.md` exists with every confirmed finding (file:line + concrete failure case), severity-ranked, checkboxes updated as fixed.
- All Must-fix/Should-fix findings fixed at root cause; Nice-to-have fixed where cheap.
- Regression gate green (or honestly reported): `pytest -q -m "not slow"` (+ saas suite in `.venv-saas`), `python scripts/doctor.py`, `python scripts/final_audit.py --offline`, `node --check` on `app.review_ui.PAGE` inline JS.
- Fresh independent reviewer subagent pass on the final diff; real findings fixed and checks re-run.
- No push/deploy/commit without user ask (permission guardrail).

## Constraints
- Work in `doomscroller-live` checkout on branch `live` @ ffd2a9a (217 commits ahead of `master`; `doomscroller-code` is stale `master`).
- Preserve 85 dirty files (generated `edge/public/**`) + untracked `*.ps1` scripts — never overwrite/revert them. Do not read secret-named files (`bmc-secret.ps1`, `set-dashboard-password.ps1`, root `client_secret_*.json`, `.env*` values).
- Owner laptop rule (live AGENTS.md): prefer targeted tests locally; heavy tiers via CI only if user asks to push.
- Hard invariants (CONTRIBUTING.md): no numpy on idle import, no cv2 in shots.py, `_guard(request)` on every non-root review route, subprocess stdin/kwargs rules, zero secret leaks.
- Ponytail: smallest complete fix, no new abstractions/deps for a few lines, add tiny test for non-trivial logic.

## Plan
- Files/dirs: `saas/**` (auth, billing, security, jobs, publish, render, webhooks, web), `app/**` (review panel, clipper, growth), `edge/`, `edge-app/` (Workers), `scripts/`, `.github/workflows/`, configs/requirements.
- Approach: recon + baseline gate → 3 read-only specialist audit lanes + own grep sweeps → consolidate into `CRITIQUE.md` → verify each finding with concrete repro → fix root-cause, targeted tests RED/GREEN → regression gate → fresh reviewer → update CRITIQUE checkboxes.
- Acceptance check: commands in Definition of done above, run before+after, output cited.
- Main risk: huge repo (~150+ py modules, 200+ test files) — coverage must be honest about what was/wasn't checked; dirty generated `edge/public` may mask source/export drift.

## Current state
- 2026-12-25 DEPLOYED. Committed 483ac9c (+ merge 963cfec) to `live` AND `master` (identical tips);
  D1 migrations applied (edge 0004, edge-app 0001); Worker doomscroller-app-edge deployed
  (59d3383a); Pages doomscroller-app + marketing doomscroller-studio deployed; laptop app
  restarted on new code; verified https://doomscroller-app.pages.dev/api/me (unauthenticated),
  /healthz ok, /login 200. Boot task reinstalled (-AtLogOn; S4U/startup returns 0x80070005 on
  this machine) — Running with 5-min watchdog. CRITIQUE.md: 72 findings fixed.
- Final gates (all on final code): core fast **2,925 passed** (== baseline), SaaS fast
  **1,494 passed** (+30 net new), edge **43/43**, edge-app **75/75**, panel/qa2/hygiene
  **148 passed**, final_audit OK, node --check OK, compileall OK.
  doctor.py exit 1 on this unbootstrapped checkout BY DESIGN (C10) — `--fix` bootstraps.
- Fresh independent reviewer DONE: 1 HIGH + 9 MEDIUM + 9 LOW, all fixed + verified.

## Next 3 tasks
- [ ] Owner: phone check (Google sign-in → /app, start a job) — step 13 of docs/saas/go-live.md
- [ ] Watch CI run 51791076628 (first full green check on pushed code, incl. Windows SaaS leg C15)
- [ ] Optional later: L1 legal-page improvements, C23 miniflare stable, B-M3 Postgres row-lock path

## Blocked on
- none

## Handoff
- Next: owner phone check + watch CI 51791076628; redeploy via deploy_site.ps1 / wrangler on future changes
- Evidence: commit 483ac9c (merge 963cfec), CRITIQUE.md fix log, Cloudflare deployment IDs in session, gate totals above
- Open: C15 Windows CI verdict (run in flight); C23 miniflare beta; B-M3 Postgres row-lock path (prod SQLite exact today); L1/L4 accepted-risk notes
- Dirty files: clean tree on live (edge/public contents ignored by design; root *.ps1 ignored; .claude/settings.json untracked)
