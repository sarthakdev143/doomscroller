"""The dashboard must at least load. Twice it crashed on start with nothing catching it:
a fragment writing to the sidebar, and code newer than the pinned Streamlit.

Runs in its own process because the dashboard rewires sys.modules on import, which
would leave later tests patching a different copy of the settings than the app uses.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECK = """
import json
from streamlit.testing.v1 import AppTest
from app.db import init_db, session_scope
from app.models import Video, VideoStatus
init_db()
%s
page = AppTest.from_file("dashboard/app.py", default_timeout=60).run()
print("RESULT" + json.dumps({
    "exceptions": [str(e.value) for e in page.exception],
    "tabs": [tab.label for tab in page.tabs],
    "inputs": [box.label for box in page.text_input],
    "text": [block.value for block in [*page.info, *page.caption, *page.markdown]]
    + [bar.proto.text for bar in page.get("progress")] + [m.delta for m in page.metric if m.delta],
    "buttons": [button.label for button in page.button],
}))
"""
ONE_PENDING = """
with session_scope() as db:
    db.add(Video(source="local", source_id="a", source_url="a.mp4", title="A clip", status=VideoStatus.PENDING))
"""


def _load(tmp_path, seed: str = "", **env_vars) -> dict:
    env = {**os.environ, "USE_MOCK": "true", "DATABASE_URL": f"sqlite:///{tmp_path}/d.db",
           "CONTENT_DIR": str(tmp_path / "content"), "PYTHONPATH": str(ROOT), **env_vars}
    proc = subprocess.run([sys.executable, "-c", CHECK % seed], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT")), None)
    assert line, proc.stderr[-2000:]
    return json.loads(line[len("RESULT"):])


def test_dashboard_loads_with_the_clip_tab(tmp_path):
    page = _load(tmp_path)
    assert not page["exceptions"], page["exceptions"]
    assert "✂️ Clip" in page["tabs"]
    assert "Video link or local file" in page["inputs"]


def test_dashboard_does_not_promise_a_scraper_that_is_off(tmp_path):
    page = _load(tmp_path, ENABLE_SCRAPE="false", AUTO_PUBLISH="false")
    assert not page["exceptions"], page["exceptions"]
    text = " ".join(page["text"])
    assert "auto-fills" not in text and "Snapchat →" not in text
    assert "/day" not in text and "±" not in text and "`manual`" not in text
    assert "✂️ Clip" in text
    assert "🧹 Scrape now (fill to 20)" not in page["buttons"]


def test_a_pending_clip_is_not_shown_as_progress_towards_a_scrape_target(tmp_path):
    page = _load(tmp_path, seed=ONE_PENDING, ENABLE_SCRAPE="false")
    assert not page["exceptions"], page["exceptions"]
    text = " ".join(page["text"])
    assert "/20" not in text and "scraper fills" not in text


def test_dashboard_describes_scraping_when_it_is_on(tmp_path):
    page = _load(tmp_path, ENABLE_SCRAPE="true", AUTO_PUBLISH="true")
    assert not page["exceptions"], page["exceptions"]
    text = " ".join(page["text"])
    assert "auto-fills" in text and "Snapchat →" in text and "every 3h" in text
    assert "8/day ±45m" in text and "3h ±45m" in text and "`manual`" in text
    assert "🧹 Scrape now (fill to 20)" in page["buttons"]


def test_a_scraping_channel_still_sees_its_target(tmp_path):
    page = _load(tmp_path, seed=ONE_PENDING, ENABLE_SCRAPE="true")
    assert not page["exceptions"], page["exceptions"]
    text = " ".join(page["text"])
    assert "1/20" in text and "scraper fills" in text


PUBLISH_CHECK = """
import json, os, httpx
from streamlit.testing.v1 import AppTest
from app.db import init_db, session_scope
from app.models import Video, VideoStatus
init_db()
path = os.path.join(os.environ["CONTENT_DIR"], "ready.mp4")
os.makedirs(os.environ["CONTENT_DIR"], exist_ok=True)
open(path, "wb").write(b"not really a video")
with session_scope() as db:
    db.add(Video(source="local", source_id="a", source_url="a.mp4", title="A clip", status=VideoStatus.TRANSFORMED,
                 local_path=path, transformed_path=path, meta={"clip_rendered": True}, error=%(error)r))
answer = %(answer)r
def request(self, method, url, **_):
    if url.endswith("/publish"):
        if answer is None:
            raise httpx.ReadTimeout("slow upload")
        return httpx.Response(200, json=answer)
    return httpx.Response(200, json={})
httpx.Client.request = request
page = AppTest.from_file("dashboard/app.py", default_timeout=60).run()
warnings = [block.value for block in page.warning]
next(b for b in page.button if b.label == "📤 Publish").click()
toasts = []
import streamlit
real_toast = streamlit.toast
streamlit.toast = lambda body, **kw: (toasts.append((body, kw.get("icon"))), real_toast(body, **kw))[1]
page = page.run()
print("RESULT" + json.dumps({"exceptions": [str(e.value) for e in page.exception], "warnings": warnings, "toasts": toasts}))
"""


def _press_publish(tmp_path, answer, error=None) -> dict:
    env = {**os.environ, "USE_MOCK": "false", "DATABASE_URL": f"sqlite:///{tmp_path}/d.db",
           "CONTENT_DIR": str(tmp_path / "content"), "PYTHONPATH": str(ROOT)}
    code = PUBLISH_CHECK % {"answer": answer, "error": error}
    proc = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT")), None)
    assert line, proc.stderr[-2000:]
    page = json.loads(line[len("RESULT"):])
    assert not page["exceptions"], page["exceptions"]
    return page


def test_a_failed_publish_says_why(tmp_path):
    reason = "YouTube OAuth not configured. Run: python scripts/youtube_oauth.py"
    page = _press_publish(tmp_path, {"sync": True, "result": {"ok": False, "error": reason}})
    assert any(reason in body and icon == "❌" for body, icon in page["toasts"]), page["toasts"]


def test_a_successful_publish_looks_like_one(tmp_path):
    page = _press_publish(tmp_path, {"sync": True, "result": {"ok": True, "youtube_id": "abc"}})
    assert ["Published!", "🚀"] in page["toasts"], page["toasts"]


def test_no_answer_from_the_api_does_not_claim_the_upload_failed(tmp_path):
    # The upload runs inside the request, so a timeout here can mean it is still going.
    page = _press_publish(tmp_path, None)
    assert any("still be running" in body for body, _ in page["toasts"]), page["toasts"]


def test_a_ready_card_keeps_showing_why_its_last_publish_failed(tmp_path):
    reason = "publish: YouTube token missing or unusable"
    page = _press_publish(tmp_path, {"sync": True, "result": {"ok": True}}, error=reason)
    assert reason in page["warnings"]


TOKEN = json.dumps({"token": "t", "refresh_token": "r", "client_id": "x", "client_secret": "y",
                    "token_uri": "https://oauth2.googleapis.com/token", "scopes": []})


def test_mock_mode_says_so(tmp_path):
    page = _load(tmp_path, USE_MOCK="true")
    assert "MOCK MODE" in " ".join(page["text"])


def test_an_unconnected_channel_is_told_how_to_connect(tmp_path):
    page = _load(tmp_path, USE_MOCK="false", YOUTUBE_TOKEN_PATH=str(tmp_path / "absent.json"))
    text = " ".join(page["text"])
    assert "not connected" in text and "scripts/youtube_oauth.py" in text
    assert "MOCK MODE" not in text


def test_an_unusable_token_does_not_read_as_connected(tmp_path):
    token = tmp_path / "token.json"
    token.write_text("")
    page = _load(tmp_path, USE_MOCK="false", YOUTUBE_TOKEN_PATH=str(token))
    assert "not connected" in " ".join(page["text"])


def test_a_connected_channel_says_so(tmp_path):
    token = tmp_path / "token.json"
    token.write_text(TOKEN)
    page = _load(tmp_path, USE_MOCK="false", YOUTUBE_TOKEN_PATH=str(token))
    text = " ".join(page["text"])
    assert "YouTube connected" in text and "not connected" not in text
