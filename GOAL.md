# Goal — Cycle-4 UI lane (`fix/c4-ui`)

## Objective
Fix GitHub issues #121–#133 (decide #134) in worktree `doomscroller-fix-c4ui` on branch `fix/c4-ui` @ `978a5a3`. Commit there referencing issue numbers; do not push.

## Acceptance check (runnable)
From worktree root with `PYTHONPATH=.`:
```
"D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller\doomscroller-live\.venv-saas\Scripts\python.exe" -m pytest tests/saas/test_web_pages.py tests/saas/test_web_editor.py tests/saas/test_web_app_pages.py tests/saas/test_web_export.py tests/saas/test_billing_payments.py tests/saas/test_billing_dodo.py tests/saas/test_api_v1_keys.py tests/saas/test_autopilot.py tests/saas/test_web_home_story.py tests/saas/test_web_billing_plan.py tests/saas/test_web_autopilot_plan.py tests/saas/test_deploy_site.py -q
```
plus `node --check` on touched JS, plus new regression tests RED-first for #122/#123/#124/#125/#126/#127/#129/#130/#131/#132/#133.

Result (2026-12-27): **263 passed, 1 skipped** (symlink-privilege test on Windows), exit 0; `node --check` clean on all six touched JS files.

## Plan
- #121: `scripts/deploy_site.ps1` pre-deploy project-name assert + post-deploy smoke checks (studio `/`, app `/healthz`, `/signup` 200); document incident + rule in `docs/saas/go-live.md` step 11 + Day to day.
- #122/#123: `app-billing.js` `renderPlan()` status-aware pure helper (past_due > cancel_at_period_end > manual_renewal > active; canceled/incomplete honest); support mailto in `billing.html`; node branch test.
- #124/#131: `developers.html` expiry select + Expires column + Rotate; `app-developers.js` sends `expires_in_days`, shows expired state, rotate with confirm/showSecret named endpoint/key; context-specific secret headings; CSS grid update.
- #125: `errors._wants_html` treats missing/`*/*` Accept as HTML; test missing clip renders HTML 404.
- #126: `app-autopilot.js` clamp saved daily_posts to plan max + notice element in `autopilot.html`; test.
- #127: `billing/routes.py` `unmatched` status when payment_id not found; `billing.html` notice + support mailto; `app_pages.py` allowlist; test.
- #128/#129: editor Retry button + focus heading in `unavailable()`; source-gone notice when `preview.url` null (`editor.html`, `main.js`, `player.js`).
- #130: `saas_export_static.py` remove known legacy waitlist thanks path; test foreign files kept.
- #132: `settings.html` delete copy aligns with privacy retention.
- #133: `app-autopilot.js` visually-hidden Actions th.
- #134: document Clarity default-masking decision (wontfix unless cheap explicit config needed).

## Constraints
- Do not edit main checkout `doomscroller-live` (read-only; only its `.venv-saas` python is used).
- Preserve tracking attributes (`data-track`, `data-track-section`, `data-track-mask`) and Hindi labels; no `!` in editor page copy.
- Ponytail: smallest complete fix, no new deps; tests for non-trivial logic.

## Handoff
- State: done — #121–#133 fixed, #134 documented as no code change (`docs/saas/go-live.md`). Acceptance gate green (263 passed, 1 skipped; `node --check` clean). Fresh read-only reviewer found no blocking issues; 3 of 4 small findings fixed (#125 q=0, #128 permanent 409 / focus after retry, #130 symlink unlink) and re-tested. #123 canceled/incomplete stay helper-only: `/api/billing/subscription` deliberately returns only live (`active`/`past_due`) subscriptions, and canceled subscriptions must not lock the re-subscribe button.
- Next: commit on `fix/c4-ui` (no push) and write `.jarvis/lanes/fix-c4-ui.md`.
- Dirty files: committed together; `.jarvis/` is git-excluded.
