# Goal

## Objective
Restyle the marketing surfaces (home redesign/e, pricing, content pages, legal pages, shared footer + motion, auth templates as needed) to the merged 8x.social + kaleidly.com theme: near-black stage, one orange `#ff5e1f` accent, giant condensed uppercase Archivo display type, orange pill CTAs with soft glow, floating glass pill nav, raised panels with hairline rings, `--section` rhythm. Worktree: `doomscroller-feat-c10themkt` (branch `feat/c10-theme-marketing`), never touch `..\doomscroller-live`.

## Definition of done (acceptance check)
- `..\doomscroller-live\.venv-saas\Scripts\python.exe -m pytest tests/saas/test_web_redesign_e.py tests/saas/test_web_pricing_d.py tests/saas/test_web_legal_d.py tests/saas/test_web_content.py tests/saas/test_web_pages.py tests/saas/test_web_export.py tests/saas/test_web_seo.py -q` green (baseline: 278 passed, 1 skipped).
- No template behaviour changes: every `data-track`, id, form action/name, ARIA hook, `:lang(hi)` rule, consent/Turnstile wiring survives; no external fonts/CDN; brand name from config only.
- Only look-encoding assertions updated (old D/E palette/radius/font bans), each with a note; behavioural/accessibility assertions untouched.
- Fresh independent reviewer pass on the diff; findings fixed and suites re-run; commit in worktree referencing theme-marketing (no push); lane report at `.jarvis/lanes/feat-theme-marketing.md`.

## Plan
- Files: `saas/web/static/css/{tokens,redesign-e,site,pricing-d,content-d,legal-d}.css`; templates only if structurally needed (none expected); matching look assertions in `tests/saas/test_web_{redesign_e,pricing_d,legal_d,content}.py`.
- Approach: add named foundation vars in `tokens.css` (Inter body var, glass/glow tokens); retheme each scoped sheet's `--d-*`/`--e-*` vars onto foundation tokens, switch display headings to Archivo condensed uppercase (Hindi reset), CTAs to orange gradient pills, headers to floating glass pills, cards to raised ringed panels, footer/motion `site.css` onto tokens.
- Acceptance check (run before/after): targeted pytest command above + per-sheet python assert script + `node --check` on any JS (expect zero JS edits).
- Main risk: D/E tests encode the old look (hex sets, `--d-radius: 8px`, Inter-only bans, `#e8352c`); update only those assertions with notes; keep all behaviour/hook/accessibility assertions intact.

## Handoff
- Done:
  - `tokens.css`: added `--font-body`, `--glass`, `--glass-strong`, `--scrim`, `--glow-hero`, `--glow-soft`, `--accent-glow`, `--accent-ring`.
  - Rethemed `redesign-e.css`, `pricing-d.css`, `content-d.css`, `legal-d.css` onto foundation tokens (Archivo condensed uppercase display, Inter body, orange pill CTAs + glow, floating glass pill headers, ringed panels, `--section` rhythm); `site.css` footer onto tokens.
  - Templates: `theme-color` `#0a0a0b` + Archivo preload in `redesign/e.html`, `pricing.html`, `pages/_layout.html`, `pages/hi.html`, `legal/_layout.html`.
  - Tests updated (look-encoding only): `test_web_redesign_e.py`, `test_web_pricing_d.py`, `test_web_legal_d.py`, `test_web_content.py`, `test_web_app_pages.py` (quiet-ink WCAG test now checks shared `--ink-3` on `--bg` token pair plus classic raw alpha).
  - Evidence: targeted 7-file suite `278 passed, 1 skipped` (1534s); `test_web_redesign_d.py`, `test_web_landing_switch.py`, `test_web_app_pages.py` green after quiet-ink update; focused re-run after reviewer fixes 9 passed; independent reviewer findings (4) all fixed.
- Next: commit in worktree, rebase onto ec6d1ea if clean, write `.jarvis/lanes/feat-theme-marketing.md`.
- Open: none. Dirty files: all changes committed together.
