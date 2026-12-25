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
- 2026-12-25 AUDIT + FIXES COMPLETE. CRITIQUE.md: 72 code findings fixed incl. C4 (all Actions
  SHA-pinned, 115 refs, YAML verified) (2 migrations created: edge 0004 dedupe+unique index,
  edge-app 0001 counters; both wired via migrations_dir). Only owner blockers L1-L4 remain.
- Final gates (all on final code): core fast **2,925 passed** (== baseline), SaaS fast
  **1,494 passed** (+30 net new), edge **43/43**, edge-app **75/75**, panel/qa2/hygiene
  **148 passed**, final_audit OK, node --check OK, compileall OK.
  doctor.py exit 1 on this unbootstrapped checkout BY DESIGN (C10) — `--fix` bootstraps.
- Fresh independent reviewer DONE: 1 HIGH + 9 MEDIUM + 9 LOW, all fixed + verified.

## Next 3 tasks
- [ ] Owner: commit decision (nothing committed/pushed yet — guardrail)
- [ ] Owner: go-live runbook with own accounts (Cloudflare/Google/BMC); L1/L4 are accepted-risk notes, not gates
- [ ] Pre-deploy: first Windows CI run (C15), prod DB/topology confirm (B-M3 row-lock path, A-M5 PG)

## Blocked on
- none

## Handoff
- Next: owner reviews diff (git diff HEAD --stat) and decides commit/push; then L1-L4 + go-live runbook
- Evidence: CRITIQUE.md (baseline, 71 findings, fix log incl. reviewer pass), tests/saas/test_audit_wave1.py, gate totals above
- Open: L3 go-live with owner accounts (L1 accepted-risk notes, L2 resolved in code, L4 housekeeping); C15 first Windows CI run; C23 miniflare beta; B-M3 Postgres row-lock upgrade path (prod is SQLite single-box today, where caps are exact)
- Dirty files: audit fixes across saas/app/scripts/edge/edge-app/.github (uncommitted); edge/public contents ignored (224 staged untrack, files intact on disk; _headers/_routes.json re-included); .claude/settings.json untracked; pre-existing dirty edge/public regenerations + untracked ps1s untouched
