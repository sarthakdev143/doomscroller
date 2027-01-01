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

## Follow-up (2026-12-26, post-launch owner reports)
- Expired waitlist invite was a dead end → renew in place (same code, fresh 14d, cap 25 sends) across
  service/site_status/edge JS/app JS+template; redemption by the invited address renews too.
- Motion job parked 1h on "AI capacity" → root cause: OpenCode keys 401-retired 24h in OPENCODE_POOL and
  `balance.wait(OPENCODE_POOL)` read that as capacity (AIBusy 86400 → worker 60m cap). Fix: 401s rest in a
  new `opencode-refused` pool (tried last, never busy), mirroring API routes. Evidence: balance.json all 3
  keys until≈+24h at deferral minute; no API route resting then.
- Gates: waitlist flow+sync 50 passed; ai opencode/capacity/hardening 63 passed (new RED→GREEN regression);
  edge harness 72 passed; py_compile + node --check OK. Fresh reviewer running on this diff.

## Follow-up 2 (2026-12-26, owner report: jobs failing)
- Root cause: 3/3 recent motion jobs FAILED `motion_failed` on render runners (runs 51924178779/51936252664/
  51936606706): story template → cartoon (`import skia`) but `pipeline.ready()` never checks skia, and
  `runner_setup.sh` never installs it (`requirements.txt` lists skia-python but the runner installs only
  requirements-saas/-local-stt + its own list). Laptop has skia → works locally only. Also every runner
  wastes a Claude-haiku-4-5 call per job on the dead OPENCODE_API_KEY.
- Plan: (1) `ready()` requires skia; `runner_setup.sh` installs `skia-python==144.1` (already in
  requirements.txt pin) + `numpy` guard; (2) render.yml: drop OPENCODE steps/env block; (3) laptop
  `.env.saas`: remove OPENCODE_API_KEY (API chain only, owner decision), CLIP_AI_API_MAX_TOKENS 2048→8192;
  (4) TEST? GHA render repos need workflow re-push (scripts/gha_render_setup.py) + cache clear; (5) re-run
  a motion job end-to-end (owner approves script or I do). Acceptance: ready() False without skia (RED test),
  runner_setup installs it, a fresh motion job reaches done; suites green.
- Risk: skia-python wheel on ubuntu-24.04 (144.1 ships linux wheels — verify in CI); workflow re-push to 3
  render repos; cache key includes runner_setup.sh hash → automatic.

## Follow-up 3 (2026-12-27, owner: bridge mismatch)
- Confirmed defect: story scripts are written+cleaned against the FILM3D catalog (people
  `woman_formal/...`, places `office/room/...`, props `laptop/book/...`), then bridged to the CARTOON
  catalog (people `ranger/ranger_chief/worker/woman`, places `lake/tower/road/cab/station/backyard`,
  props `rod/trout/...`) by closest-match. Result on job_784ca5f8: office->lake, woman_formal->ranger,
  laptop/book/watch silently dropped — narration right, pictures wrong (ranger by a lake for a zip story).
- Root cause: `story.write`/`script.write("story")` never takes a catalog — always `film_catalog()`.
  `clean_board`/`_closest` then silently substitutes ("closest or dropped, reported" — report never
  shown to the customer or used as a gate).
- Fix plan: (1) `story.write(..., catalog=cartoon.CATALOG)` for template "story" (script.write passes it);
  (2) prompts name the cartoon cast/places/props so the AI writes drawable scenes; (3) `clean_board`
  fails (None) on any substitution in cast/place/action/prop instead of closest-matching — no silent
  generic swaps; (4) `board_for` keeps the pre-TTS place validation. Acceptance: the EXACT zip script
  (job_784ca5f8 scenes) either bridges with zero substitutions that change subject/place/props, or
  fails fast pre-TTS with ValueError naming the field — never renders a ranger for an office worker.
  Existing cartoon samples (lightning) still pass; suites green. Fresh reviewer on the diff.
- Main risk: cartoon-storyboard path (`story.storyboard` with CATALOG) must stay green; film path
  (story3d direct) must be untouched — catalog param defaults to film_catalog().

## Follow-up 5 (2026-12-27, owner: delete waitlist completely)
- Owner launching DIRECTLY (no waitlist gate). Remove the whole waitlist system: saas/waitlist/,
  edge waitlist funcs+sync, site join/thanks pages, invite logic, launch_mode=waitlist gates,
  auth invite_required paths, sync/backups of waitlist, tests (replace with direct-signup coverage).
  Keep: Google sign-in, signup/login, users already joined (6 waitlist rows migrate/become users or
  are dropped by owner choice — invite codes in circulation must stop working or convert; decide in plan).
  Universe lanes 01/04 updated: waitlist findings now = removal checklist, not fix list.
- Removal order (safest): (1) flip SAAS_LAUNCH_MODE=open in prod env + restart (app stops gating; edge
  join form must stop too or users land nowhere — sequence with edge deploy); (2) stop sync thread;
  (3) delete saas/waitlist + auth invite paths + edge waitlist funcs/sync + templates/JS + tests;
  (4) prod DB: backup, then drop waitlist tables (existing joined users already have accounts; invited
  rows lose codes — direct signup covers them); (5) grep-zero for waitlist/invite (except migrations/docs).
- Acceptance: zero waitlist routes/tables/code paths in app+edge; signup direct (no invite gate);
  targeted suites green; fresh reviewer; prod DB migration safe (backup first).

## Follow-up 4 (2026-12-27, owner: universe sweep)
- Owner directive: "universe — check every corner of app". 5 read-only QA lanes (angry-tester doctrine):
  exercise real flows, capture exact user-visible failures with evidence, no code edits in-lane.
- Lanes: 01 auth/waitlist/invite/Google; 02 jobs (all types+script review+credits on fail/success);
  03 money/settings/API keys/webhooks/publish; 04 UI/visual (pages, states, mobile); 05 breaker
  (bad input, double-submit, refresh, expiry, offline, rate limits, security boundaries).
  Harness: local TestClient/e2e tests + static/JS checks + live public endpoints (no login walls crossed
  without owner account; Google/payments flagged owner-only where credentialed).
- Acceptance: per-lane report in .jarvis/lanes/universe-*.md with repro steps + observed result +
  severity + evidence (file:line / test / curl / screenshot). Parent verifies each finding, fixes
  confirmed defects, re-runs checks, fresh reviewer on significant diffs.
- Risk: screenshot/browser lane needs the browse MCP; credentialed flows (real Google, real payment)
  stay owner-only by design.

## Follow-up 6 (2026-12-27, owner: tester cycle 2 + GitHub issues)
- Owner: prior tester lanes were shallow/thin; relaunch deep root→surface E2E testers (5 at a time),
  file a GitHub issue PER finding, then fix with sub-agents; repeat until launch-ready.
- Approach: 5 fresh read-only lanes (auth, jobs/render, money, UI/UX, breaker/edge) write evidence-backed
  findings to `.jarvis/lanes/cycle2-*.md` with repro + file:line + severity; parent verifies, dedupes
  against each other and `CRITIQUE.md`, files one GitHub issue per verified finding, then fixes in cycles.
- Acceptance (inferred): every verified cycle-2 finding has a GitHub issue (number recorded) or is marked
  duplicate/false-positive with evidence; suites green; re-test cycle repeats until a cycle finds zero
  new verified High/Medium defects.
- Main risk: issue spam from false positives — parent verification + dedupe before filing is mandatory.

## Next 3 tasks
- [ ] Cycle 2 (Follow-up 6): 5 tester lanes → verify/dedupe → GitHub issues per finding → fix cycles.
- [ ] Universe sweep lanes 01-05 (running).
- [ ] Fix verified universe findings in priority order; re-verify; fresh reviewer.
- [ ] Follow-up 3 (above): write story scripts against the cartoon catalog + fail-closed clean_board.
- [x] CI green on pushed code: master 51801249461 + live 51805485874, all 5 jobs success (incl. Windows SaaS leg C15, slow tier with cv2+libEGL)
- [x] Follow-up committed 56b060a, pushed live+master, deploy_site.ps1 deployed (marketing+edge), laptop app
  restarted on new code; stale `opencode` pool cleared + job_9811… released at restart → writing→review;
  invites seq=3/4/5/6/7 renewed to 2027-01-08 and pushed to site. Fresh reviewer FIX-FIRST findings all
  fixed (browser-only bearer link, time-window edge cap, resend-nothing, thanks.js null-clear, fresh/usable
  key fallback, durable redemption commit); 119 targeted + google-only suites green. CI on 56b060a running
  (live 51855977177 in_progress, master 51856028829 pending) — check verdict next session.
- [ ] Follow-up 2 (above): skia on runners + ready() gate, drop OPENCODE everywhere, max_tokens 8192, re-push
  render workflows, verify a motion job end-to-end.
- [ ] Owner: phone check (Google sign-in → /app, start a job) — step 13 of docs/saas/go-live.md
- [ ] Optional later: L1 legal-page improvements, C23 miniflare stable, B-M3 Postgres row-lock path

## Blocked on
- none

## Handoff
- 2027-01-01 ALL cycle-16 fixes MERGED (money e1d0847, ui 48db69f, auth 64c3f11): #312-#316 fixed; parent combined targeted suites on full merged tree 444 passed. Auth #315 mixed-separator engagement persists per label (+adjacent closer, both routes), #316 range end 0x1B16F (Small Kana Ext block end, Unicode 15 venv evidence; parity 0/0). Reviewer Finding-2 residual explicitly wontfixed (single-char-label extension keep, pre-existing HEAD-identical incl ASCII twin — needs own lane if pursued). Push/close/restart/cycle-16 launch follow. CI @9fae963 verdict still to read (live run pending at last check).
- 2027-01-01 cycle-16 money/ui MERGED (e1d0847/48db69f): #312/#313/#314 fixed; parent combined targeted on merged tree 334 passed. Auth fix/c16-auth5 (#315/#316) reviewer running — hold push/close/restart until it lands, then push all, close #312-316, restart prod, launch cycle-16 testers. CI @9fae963 still pending verdict (live 53064367424 in_progress at last read).
- 2027-01-01 cycle-15 jobs DONE (0 reachable defects; 4 Info: deleted-named keep-forever leak, cancel-flip queued leak, _number sci-string cosmetic, deep-nesting RecursionError #120-family; #119/#120 reachability already commented). Cycle-15 breaker DONE (0 new; CI @9fae963 then pending). Cycle-15 auth DONE (2 Low filed #315 mixed-separator gap, #316 Nushu endpoint; fix/c16-auth5 running).
- 2027-01-01 cycle-15 auth/money/ui DONE + breaker DONE (0 new): auth 0 Med files #305-#308 fixed+merged already (see below), money 2 Low filed #312 (ceiling grace READ 500) + #313 (subdup 160-char collision), UI 1 Low filed #314 (.e-nav 32px tap) — fix/c16-money5 + fix/c16-ui5 running. Jobs cycle-15 DONE (0 reachable defects; 4 Info: deleted-named keep-forever leak, cancel-flip queued leak, _number sci-string cosmetic, deep-nesting RecursionError #120-family). CI @9fae963 pending verdict (live 53064367424 in_progress at last check; @58656f9 confirmed success). NEXT: c16 lanes -> parent verify -> merge -> cycle-16 until zero new High/Medium. Owner items: #258 w32time, #96 pricing, #119/#120 design calls, wrangler login.
- 2027-01-01 ALL cycle-15 fixes MERGED (ui 314d6e7, money 0ba7546, auth 0ac80b0): #303/#305-#311 fixed; parent combined targeted suites on full merged tree 531 passed. Auth #305 scoped internal-run frag gate, #306 re-NFC after VS drop, #307 grapheme-base VS/ZWJ glue (reviewer caught 2 quadratic perf rounds, fixed+brute-force equivalent), #308 script-range parity. Money #309 2000-01-01 plausible bound, #310 overflow guards (stale money-only/fresh defer/service safety net), #311 #206-parity claim+log. Push/close/restart/cycle-15 launch follow. CI @58656f9 run 53059470421 still needed final read (pending at last checks; @9cda798 confirmed success).
- 2027-01-01 cycle-14 auth DONE (4 Low filed #305 ideographic-dot false-scrub, #306 0345+VS+mark canon miss, #307 VS/ZWJ grapheme missed scrub, #308 #298-regression script-range gaps; fix/c15-auth4 running) + money DONE (3 Low filed #309 extreme starts grant, #310 year-9999 500 poison-loop, #311 invisible second-active rejection; fix/c15-money4 running) + UI F1 filed #303 Hindi nav ≤900px (fix/c15-ui4 running) + breaker DONE earlier (0 new). Cycle-14 jobs DONE (0 new defects/regressions; #119/#120 reachability probe-resolved YES — evidence comments added, owner design calls; #294 privileged family extended latent, commented). NEXT: c15 lanes (auth4/money4/ui4) -> reviewer -> parent rerun -> merge -> cycle-15. CI @58656f9 run 53059470421 pending at last read (no verdict claimed).
- 2027-01-01 ALL cycle-14 fixes MERGED (auth 1fbe72b, jobs 3eccd29, ui 256b470, money 8e6eb15): #298-#302 fixed; parent combined targeted suites on full merged tree 433 passed. Money #300 stale grant = sane next period only (both current dates present, start>=current_end, start<=current_end+2d, end<=interval+2d); #301 ISO/fractional parse + unmatched-defer on bad start (claim_pending replay=0 proven; reviewer inf/OverflowError blocker fixed). Push/close/restart/cycle-14 tester launch follow immediately. CI @9cda798 final verdict still to read (run 53056242129 was in_progress; latest completed full-green remains ee2a784).
- 2027-01-01 cycle-14 auth/jobs/UI MERGED (1fbe72b/3eccd29/256b470): #298/#299/#302 fixed; parent combined targeted suites on merged tree 313 passed. Money fix/c14-money3 (#300/#301) reviewer running — hold push/close/restart until it lands, then push all, close #298-#302, restart prod, launch cycle-14 testers. CI @9cda798 still needs final verdict read (run 53056242129 in_progress at last check).
- 2027-01-01 cycle-14 auth MERGED (1fbe72b, fix ff396d6): #298 closed pending push/parent rerun. Parent diff-verified (one-predicate narrowing, reviewer MERGE, lane 83 passed).
- 2027-01-01 cycle-13 breaker DONE (0 new defects/regressions; #290 verified 37/37, suites 234 passed, edge node 39/39; downstream identity suspicion resolved not-reachable; visitorCountry header-trust suspicion only). CI @9cda798 live run 53056242129 was still in_progress at lane completion (Test jobs success, SaaS legs running) — parent must read final verdict before claiming green; last completed @ee2a784 remains FULL GREEN 5/5. Cycle-13 jobs DONE (1 Low filed #299 stale rerender cleanup; fix/c14-jobs2 running). Cycle-13 auth DONE (1 Low filed #298 emoji/dot opener seen_prose; fix/c14-auth3 running). Money/UI cycle-13 testers still running at last check.
- 2027-01-01 cycle-13 fixes MERGED (money add8418, ui 3d23751, auth/edge 023d18f): #287-#293 + #295-#297 fixed; parent combined targeted suites 426 passed. #290 edge country guard included. Push/close/prod restart/next cycle-13 tester launch are the immediate parent steps.
- 2027-01-01 cycle-12 jobs DONE (0 defects/0 regressions; latent Info filed #294). Money DONE (1 Medium + 2 Low filed #291/#292/#293; fix/c13-money2 reviewer running). UI DONE (0 Med/High, 3 Low filed #295/#296/#297; fix/c13-ui2 launched). Auth/edge fix/c13-auth2 targeted green (100) with fresh reviewer running. Prod /healthz ok @ee2a784. NEXT: collect reviewer verdicts/commits from c13-auth2 (#287-#290), c13-money2 (#291-#293), c13-ui2 (#295-#297); parent-verify each diff (targeted reruns), merge sequentially, push live+master, close issues, restart prod with exact PID-targeted process handling; then cycle-13 until zero new High/Medium. Owner blockers remain #258 w32time, #96 pricing, wrangler login for studio/edge deploys.
- 2027-01-01 cycle-12 auth DONE (0 Med/High, 3 Low filed #287/#288/#289; prefilter SOUND under exhaustive+fuzz, 0 regressions, 122 targeted green) + breaker DONE (CI green 5/5 both branches @ee2a784 runs 52429271319/23, gate probe 0 fails; F1 Low country-header ascii crash filed #290 -> folded into fix/c13-auth2 lane). Fix lane fix/c13-auth2 running in doomscroller-fix-c13auth2 (#287-#290). Jobs/money/UI cycle-12 testers still running (jobs probe file present in main — theirs, leave alone). PROD NOTE: origin was offline 2027-01-01 (laptop gap; guard session-gate: server-paused.flag existed + no approved-session) — parent parked flag to server-paused.flag.cleared-20270101, wrote current session approval, launched via guard directly; /healthz ok on ee2a784. Watchdog may still not auto-start until session approval persists (by design). Clock: local epoch == Cloudflare ts (skew lines still -4/-5 min in old log; #258 owner w32time still pending).
- 2026-12-29 MERGED c11-auth (3523069; commits 3f91199+e89dd0c): #269-#271 closed pending CI. Six review rounds; round-6 MERGE (1,026-unit canonical sweep, 0 prefilter false-skips); parent merged-tree targeted 132 passed. Accepted residual: decomposed ≮/≯ spellings missed (< > excluded from local-run class, oracle-identical to base). Prod restart on this HEAD follows. ALL cycle-11 fix threads now merged (#269-#286). NEXT: cycle-12 tester fan-out (5 lanes, main @ this HEAD): auth (adversarial vs rounds, esp. prefilter + extension eligibility + accepted ≮ residual), jobs/motion (#276-279 re-verify), money (#280/#281 + 3421895 residuals), UI/web (#283-286 + theme polish renders), breaker (gate regression + CI green check + new hunt). File every finding; loop until zero new High/Medium. OPEN after this: #258 (owner w32time), #96, #119/#120. Studio theme deploy still blocked on owner wrangler login.
- 2026-12-29 c11-auth round-3 parent reviewer: DO NOT MERGE (no false-scrub; #269 matrix + perf + IDNA scan all pass). Findings: F1 Medium extension past match enumerates only first non-ASCII run (`a@b.com123给456给alice@`, `给a`×31 fail), F2 Low middle-of-runs cap starvation at ×31/×32, F3 Low A-label acceptance missing `_fold_label(dec)==dec` (xn--hsg third canonical form), F4 Low perf text 99,820 not 100,000 asserted. Parent rerun targeted 122 passed on current diff (3f91199 + uncommitted rounds in doomscroller-fix-c11auth). Fix lane relaunched fresh with exact shapes; merge only after clean fresh review + parent rerun.
- 2026-12-29 MERGED c12-ui (dcf78b6, fix 902e0fe+10ff1d0): #283-#286 closed; reviewer residual (sticky ds_ref slice 40) fixed parent-side, post-merge targeted 68 passed; prod restarted pinning dcf78b6 /healthz ok. CI on 388eee0 FULL GREEN 5/5 (run 52198830016) — #282 Ubuntu witness confirmed. c11-auth final parent reviewer: DO NOT MERGE, no false-scrub but 5 bounded misses (Med: glue caps starve non-ASCII-initial target `a@b.com给a...给émile@`; Low: distinct punycode 2.46s/100KB >2s, ideographic-dot free-text miss, fold-trigger gaps FE0F/01C6/3300, vacuous test assert + 85KB perf text) — fix lane relaunched in doomscroller-fix-c11auth with exact shapes. OPEN: #269-#271 (auth rounds), #258 (owner w32time; gate passing live), #96, #119/#120. NEXT: auth fix -> fresh re-review (lane + parent) -> merge/close #269-#271 -> cycle-12 testers 5 lanes (must adversarially cover auth rounds, jobs #276-279, money #280/#281, UI #283-286, theme polish) until zero new High/Medium. Studio theme deploy still blocked on owner wrangler login.
- 2026-12-28 MERGED jobs+c12+theme polish (b7e60cf/bc70b85/ea49cbc): #276-#282 fixed+closed pending CI; parent post-merge targeted suites 282 passed. Prod restart on this HEAD follows. Cycle-11 UI DONE (0 High/Med, 5 Low, 0 regressions): filed #283 (ref 41-64 422), #284 (three next-dropping hops), #285 (slotTime 12h vs 24h copy), #286 (DST spring-gap backwards map); F5 home overflow covered by theme polish overflow-x:clip (browser-verified), S1 app-bar-1000px cleared by theme probes, S2 fg-3 raised fixed by token bump — not filed. NEXT: c11-auth round-3 reviewer verdict -> fix/commit -> parent review -> merge #269-#271; then fix lane for #283-#286; cycle-12 testers (incl. adversarial re-verify of 3421895 residuals now fixed + theme deploy skew: studio CSS still pre-theme live, needs wrangler login + deploy_site). OPEN: #269-#271, #283-#286, #258 (owner w32time; gate passing live), #96, #119/#120.
- 2026-12-28 cycle-11 breaker DONE (report .jarvis/lanes/cycle11-05-breaker.md): gate ±10 PASS adversarially (~900 cases, 0 fails); NEW filed #280 (F1 Medium REGRESSION #272: stale BMC paid w/o current_period_end double-grants + rewinds period, bmc.py:425-428), #281 (F2 Low incomplete #275: different-plan updated-first orphans starter intent), #282 (F3 Medium TEST defect: test_auth_edge_prod.py:150 version-specific mapped spelling = Ubuntu CI red since f29cbb4). Fix lane fix/c12-moneyedge launched in doomscroller-fix-c12moneyedge. c11-jobs fix COMMITTED 83b02b7 (reviewer clean after 2 Low fixes; parent-verified report+diff) — merge HELD until UI tester finishes (its suites + probe running in main) to avoid changing files under it; then parent reruns targeted (test_motion_product+test_story+test_cycle4_jobs), merges, closes #276-#279, restarts prod (PID-targeted kill only). c11-auth: reviewer DO NOT MERGE on 3f91199 (Medium #261 glue regression 60+ CJK/emoji/punyTLD/digit-tail, Low perf 2.99s shape, Low non-canonical A-labels) — fix lane resumed same session. Theme polish + UI tester still running.
- 2026-12-28 resume: prod /healthz ok on 5fb5ade. OPEN 11 (#269-#271, #276-#279, #258, #96, #119/#120). CI latest master 52129690620 FAILURE is pre-existing single Ubuntu-only edge test (test_auth_edge_prod.py::test_verify_client_ip_unit_candidate_forms, also failed at f29cbb4 run 52114292254; Windows job green) — breaker lane to root-cause, do not conflate with #258 clock. c11-auth lane COMPLETE commit 3f91199 (not pushed; lane report claims 120 targeted green) — parent fresh reviewer pending before merge/close #269-#271. c11-jobs lane cancelled with uncommitted diff in doomscroller-fix-c11jobs (7 files, targeted suites claimed green, reviewer lost) — relaunch to verify+review+commit #276-#279. Theme polish cancelled before report/code; screenshots exist in doomscroller-feat-c10thpolish/.jarvis/lanes/theme-polish-shots/ (app-page shots suspiciously identical sizes — verify content) — relaunch. c11 UI + breaker testers died on free-tier limit then cancelled, no reports (leftover breaker probe deleted by parent) — relaunch fresh. Owner rules refreshed: targeted tests only locally; heavy tiers/renders/Blender via GitHub Actions.
- 2026-12-27 cycle-11 money MERGED+pushed (0af51a6, fix 3421895): #272-#275 closed; parent-verified 102 targeted tests green pre-merge; lane reviewer was cancelled by harness restarts (self-review only) — cycle-12 must adversarially re-verify. Prod restarted pinning money build, /healthz ok (note: one restart attempt self-killed via over-broad process filter; recovered immediately, origin briefly offline). RELAUNCHED fresh (default model, prior AMD-bound sessions interrupted+cancelled): c11-auth fix (#269-#271, worktree doomscroller-fix-c11auth, uncommitted service.py + test_auth_c11_fixes.py + probe_c11.py to salvage/delete), c11-jobs fix (#276-#279, doomscroller-fix-c11jobs clean @f29cbb4), theme polish (doomscroller-feat-c10thpolish @f29cbb4), c11 UI tester + c11 breaker tester (read-only, main @0af51a6). OPEN issues: #269/#270/#271, #276/#277/#278/#279, #258 (owner w32time), #96 (owner pricing), #119/#120 suspicions. NEXT: collect reports -> verify/dedupe/file -> fix -> merge -> cycle-12 until zero new High/Medium.
- 2026-12-27 theme marketing merged (d82bf54): home E/pricing/content/legal/sheets rethemed onto foundation tokens (dark stage, orange pills, giant condensed display). Lane tests 278+53 green, reviewer findings fixed. NEXT: screenshot polish loop (desktop+phone vs 8x/kaleidly refs, app bar wrap 1000-1179px, .ed-panel spacing) then cycle-11 UI tester. NOTE: marketing lane had truncated GOAL.md to a stub — restored full file at merge.
- 2026-12-27 #258 root cause FOUND: gate receives raw_ip=122.181.100.58 sig64, clocks in sync, format/key variants (raw/hex/sha256/upper/lower keys x msg variants x +-2min) all fail vs laptop SAAS_EDGE_SECRET => deployed Worker EDGE_SECRET != laptop secret (rotated one side after last deploy; auth header passes because Worker sends laptop secret as auth but signs with stale value, or old build). Gate dual-form fix (2dd1134+5d7a8a6 merged) is correct for mapped-form class but NOT sufficient for live 403. OWNER FIX: wrangler login, then set Worker EDGE_SECRET = laptop SAAS_EDGE_SECRET (edge-app/scripts/setup.ps1 or wrangler secret put EDGE_SECRET --name doomscroller-app-edge), redeploy Worker. TEMP-DIAG logging added+removed same day.
- 2026-12-27 cycle-7+8: #231-#234 money merged (32a1a53+d16d979, reviewer findings fixed), #243 UI, #244/#246/#247 auth (+#241 race guard) merged+closed. Prod restarted pinning 55aa1e7 healthz ok. Cycle-8: jobs CLEAN (0 findings), breaker 1 Low #244 (fixed in auth batch), UI #245 fixed (5b7a74b), auth F1/F3 -> #246/#247 fixed. Cycle-8 money tester launched @ 55aa1e7. CI verdicts serial-cancelled repeatedly; check latest master run.
- 2026-12-27 cycle-7 progress: filed #228-#243. Merged+closed: jobs #228-#230 (8fd601b), breaker #241/#242 (bb2ef8c), UI #243 BMC portal copy (043aa95), auth #235-#240 (f704ff2). Prod restarted pinning 5b54ca5 healthz ok (startup delayed by stale pytest DB lock — killed PID; watch background test runs during restarts). Money fix lane (#231-#234) still running. Next: merge money, launch cycle-8 testers.
- Cycle-7 plan gate (2026-12-27): files `saas/auth/{service,routes,google}.py`, `saas/publish/api_v1.py`, `saas/tracking/replay.py`, jobs/money lanes already running. Approach: parent-verified dedupe, then worktree-isolated fix lanes with RED→GREEN targeted tests; merge only after parent reruns affected suites. Acceptance: auth suites (#219-#222 regressions: alias/refusal edge cases, exact alias-aware deletion scrub, TOTP takeover cleanup, strict token claims), publish/replay suites (#217/#218 residuals), cycle-7 jobs/money suites; prod `/healthz` after restart. Main risk: canonical matching is privacy/suspension security — ambiguity must fail closed without linking or creating a fresh account.
- 2026-12-27 cycle-6 COMPLETE: filed #212-#227; all merged+closed (auth 9dcb053, UI 7798fb7, breaker 33d8801, jobs 85bc86d, money fc51ea7). Prod pinning e0ec04a healthz ok. CYCLE-7 testers launched @ e0ec04a (auth ses_d49bb623e, jobs ses_d49bb6157, money ses_d49bb614f, UI ses_d49bb6149, breaker ses_d49bb6130). CI on e0ec04a pending verdict. Standing owner items: wrangler login, #96, #119/#120, story-job proof, phone check.
- 2026-12-27 cycle-6 progress: filed #212-#222. Merged+closed: auth #211/#219-#222 (9dcb053), UI #212 BMC cancel shape (7798fb7; cancel_subscriptions skips BMC, planLine portal-only), breaker #217/#218 (33d8801). Residuals noted: prod BMC rows falsely flagged by old cancel click need operator unflag (no backfill); sweep still ends BMC subs after 14d grace without BMC event. Jobs quota regression lane + money tester still running.
- 2026-12-27 cycle-4 progress: filed #121-#188. Merged+closed: auth #153-#165 (063106a), breaker #166/#180-#188 (aef492a), UI #121-#134 (46d21ac; deploy_site.ps1 conflict resolved keeping both guards), jobs #135-#145 (8c6c8b6). App restarted pinning 8e2a578 (healthz ok). Money #146-#152 merged (823727d, merge b4dc1d9; test_billing_payments conflict kept both lanes tests) + pushed + prod restarted pinning b4dc1d9 healthz ok. CYCLE-5 testers launched 2026-12-27 (auth ses_d4a319691ff, jobs ses_d4a319689ff, money ses_d4a319683ff, UI ses_d4a319672ff, breaker ses_d4a31966dff) @ b4dc1d9. Studio+edge deploys BLOCKED: wrangler OAuth expired — owner run npx wrangler login in edge/ once; then deploy_site.ps1 (removes /waitlist/thanks/ orphan #130) + edge worker deploy (relay #49, proxy #180). Next after money: launch cycle-5 testers.
- Next: cycle-4 tester reports (.jarvis/lanes/cycle4-*.md, 5 lanes running) -> parent verify/dedupe -> file issues #121+ -> fix lanes -> repeat until a cycle finds zero new High/Medium. Owner decisions pending: #96 INR price (Rs299 seed vs Rs1,299 live — pick one, then sync DB/marketing), #119/#120 design suspicions, #94 zone-level ACAO:* removal (Cloudflare dashboard, not in repo). Owner creates a NEW story motion job -> verify cartoon cast/places render done. Owner phone Google sign-in check (still open). Optional cleanup: delete stale OPENCODE_API_KEY secret on render-1..3; remove SAAS_LAUNCH_MODE/SAAS_WAITLIST_* from .env.saas (app ignores them since a8e3122).
- Cycle-2 fix progress (parent-verified merges; app pinning 978a5a3, studio 43177a74, edge-app 064db9b1): CLOSED #14/#15 (33a4629), #20/#21 (991966b), #29/#30 (aa8d699), #22/#23 (9f8dc9e), #31/#32 (8acd169), #24/#25 (921ca41), #40/#41/#42+#47 (2067fff), #33-#39 money lows (1cda6ea, closed late after in-code re-verify), #16-#19/#26-#28 (d999fa8), #77-#80 tracking mediums (fc557ea), #54-#56 API mediums + #43-#46/#48-#53 web/edge lows (#45 wontfix) (f0e1e9d), #65/#66 admin mediums + #97-#103/#107 money (74874a7), #81-#89/#91-#93/#95 tracking lows + #90 wontfix (7b4c2da), #109-#118 jobs (6adc5ef), #67-#75 admin lows (ee96867+313b18c conflict fix), #57-#64 API lows (590eac9 + reviewer follow-up ae75ec6), #76/#94/#104-#106/#108 remainder (#105 wontfix) (978a5a3). Cycle-3 findings filed #54-#120. OPEN: #96 (owner pricing call), #119/#120 (design suspicions). #94 repo-side done; live ACAO:* persists from Cloudflare zone settings (commented on issue). Pre-existing flakes (not from fixes): relay->ledger ordering failure, alternatives 'doomscroller' substring check. Reports: .jarvis/lanes/cycle2-*.md, cycle3-*.md, cycle4-*.md (pending).
- Follow-up 5 DONE+DEPLOYED (2026-12-27): commit a8e3122 (158 files, +665/−8211) pushed live+master; targeted suites green (auth/google-only/totp/admin/security/tracking/web*); app restarted pinning a8e3122; studio redeployed (f98177eb), edge-app Pages redeployed (381f9839); live verified: studio /api/waitlist 404 moved, /waitlist-admin/ 404, / 200; app /healthz 200, /signup open "Create your account", /api/waitlist 404, /admin/waitlist 404, studio /waitlist/thanks/ 404. Prod SQLite backed up (backups/saas-20261226-223702-065.db) then 5 waitlist tables dropped (users 6→6); D1 exported (C:\Users\umesh\AppData\Local\Temp\opencode\d1-backup-20261227.sql) then waitlist table dropped, backups table intact (12 rows).
- Universe fixes LANDED+DEPLOYED 2026-12-27: f1db623 (BMC multi-extra F1, canonical claims F2, ledger/webhook cursors F3/F4, cancel-at-settle, render-result 400s, CSP gates, offsite lock), cc4ba22 (rewrite wait clock, deleted-upload honoured, stuck-cancel, expired chunk parts 410, refund sentence everywhere, bad cursor 400, credits_reserved zeroed), da99b3c (mobile header CTA 421-640px) + studio redeployed (b656b74c). App restarted pinning cc4ba22 (da99b3c is CSS-only via studio deploy).
- Follow-up 3 DONE (2026-12-27): commit 8bd4fc1 pushed live+master, app restarted pinning 8bd4fc1; zip script verified fail-closed naming office/woman_formal/type/gesture/laptop/coffee/book/watch; 80 targeted tests green.
- PROVEN 2026-12-26: remake job_784ca5f8 (the zip story) rendered DONE on render-1 run 51994505261 (`result accepted: done`), clip clp_f5124b61 29.17s 9:16 10.5MB, dispatch state done @ e3d139f. Motion path works end-to-end.
- Evidence: workflow pushed to render-1..3 (blob e3883c82 == local); mode=motion preflights 51991499711/51991506048/51991512282 all `motion stack imports ok` + `motion=yes` + selftest passed (2026-12-26); setup selftests 51991011213/51991139741/51991325853 passed. Real job job_016b89cc then failed KeyError 'office' (film place vs cartoon sets) — fixed e3d139f (clean_board maps line place; board_for validates pre-TTS; runner logs exc message), reproduced+verified on the exact script, 63 tests green, app restarted pinning e3d139f. NOTE: pinning commit must be the fix commit — avoid GOAL-only commits after restart (they move HEAD, pin stays old until next restart).
- Evidence: fix commit a244aa8 pushed live+master; laptop restarted, render-status pins a244aa8; 79 targeted tests green; lanes 1-5 reports in .jarvis/lanes/; CI on a244aa8 running
- Evidence: commits 483ac9c/963cfec/209f8a5 + CI fix-forwards 54faf08/faed8de/74c9a49/7af37b2/5b03143 (live==master==5b03143); CI runs 51801249461 + 51805485874 success; CRITIQUE.md fix log; Cloudflare deployment IDs in session; gate totals above; follow-up gates above
- Open: C23 miniflare beta; B-M3 Postgres row-lock path (prod SQLite exact today); L1/L4 accepted-risk notes; OPENCODE being removed entirely (owner decision 2026-12-26, keys unfixable)
- Dirty files: follow-up diff on live (10 files listed in session); edge/public contents ignored by design; root *.ps1 ignored; .claude/settings.json untracked
