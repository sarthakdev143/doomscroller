"""The site deploy's wrong-project guard and post-deploy smoke (#121).

scripts/deploy_site.ps1 must refuse a mismatched app project before exporting and must check both origins answer 200
after the deploy; docs/saas/go-live.md records the December 2026 wrong-project incident and the recovery command.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_deploy_asserts_the_app_project_and_smoke_checks_both_origins():
    ps = (ROOT / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    # refuses to deploy when app-origin.json names any other Pages project, before exporting anything
    check = 'if ($appProject -ne "doomscroller-app") { throw'
    assert check in ps
    assert ps.index(check) < ps.index("saas_export_static.py") < ps.index("wrangler pages deploy")
    # Assert-Status throws a loud error when an origin does not answer the expected code
    assert "function Assert-Status([string]$Url, [int]$Want)" in ps
    assert 'throw "deploy smoke failed: $Url answered $code, expected $Want"' in ps
    deploy = ps.index("npx --no-install wrangler pages deploy public --project-name doomscroller-studio")
    for call in ('Assert-Status "https://doomscroller-studio.pages.dev/" 200',
                 'Assert-Status "$env:SAAS_APP_URL/healthz" 200',
                 'Assert-Status "$env:SAAS_APP_URL/signup" 200'):
        assert ps.index(call) > deploy, call


def test_go_live_documents_the_wrong_project_incident_and_recovery():
    doc = (ROOT / "docs" / "saas" / "go-live.md").read_text(encoding="utf-8")
    assert "Wrong-project guard (December 2026 incident)" in doc
    assert "doomscroller-app.pages.dev" in doc and "doomscroller-app" in doc
    assert "npx wrangler pages deploy public --project-name doomscroller-app --branch main" in doc
    assert "never interchangeable" in doc
    assert "smoke-checks studio `/` plus app `/healthz` and `/signup`" in doc


def test_go_live_records_the_clarity_masking_decision():
    doc = (ROOT / "docs" / "saas" / "go-live.md").read_text(encoding="utf-8")
    assert "Microsoft Clarity form masking" in doc and "#134" in doc
    assert "no code change" in doc and "data-track-mask" in doc
