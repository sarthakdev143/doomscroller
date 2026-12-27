"""#166: the studio deploy can never target the app project, and both origins are smoke-checked."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_deploy_site_refuses_the_app_project_and_smokes_both_origins():
    script = (ROOT / "scripts" / "deploy_site.ps1").read_text(encoding="utf-8")
    assert '$studioProject = "doomscroller-studio"' in script
    assert '$appProject -ne "doomscroller-app"' in script, "the app origin config must name the app project"
    guard = re.search(r"if\s*\([^)]*\$appProject\s*-eq\s*\$studioProject[^)]*\)\s*\{\s*throw", script, re.S)
    assert guard, "the script must refuse when app-origin.json names the studio project"
    deploy_at = script.index("wrangler pages deploy")
    assert guard.start() < deploy_at
    assert "--project-name $studioProject" in script
    # Post-deploy smoke: studio home, app liveness and app signup each must answer 200.
    for url in ('"https://$studioProject.pages.dev/"', '"$env:SAAS_APP_URL/healthz"',
                '"$env:SAAS_APP_URL/signup"'):
        assert url in script, url
    smoke_at = script.index('"$env:SAAS_APP_URL/healthz"')
    assert deploy_at < smoke_at
    assert "function Assert-Status" in script and "curl.exe" in script


def test_go_live_records_the_wrong_project_incident_and_checklist():
    doc = (ROOT / "docs" / "saas" / "go-live.md").read_text(encoding="utf-8")
    step8 = doc[doc.index("## Step 8"):doc.index("## Step 9")]
    step11 = doc[doc.index("## Step 11"):]
    assert "doomscroller-app" in step8 and "/healthz" in step8 and "/signup" in step8
    assert "incident" in step11.lower() and "302" in step11 and "doomscroller-app" in step11
    assert "/healthz" in step11 and "/signup" in step11
    assert "never deploy from the wrong directory" in step11.lower()
    assert "- [ ]" in step11
    deploy_cmd = step11.index("-File scripts\\deploy_site.ps1")
    assert step11.index("- [ ]") < deploy_cmd
    assert deploy_cmd < step11.index('$A = "https://doomscroller-app.pages.dev"')
