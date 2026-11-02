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
