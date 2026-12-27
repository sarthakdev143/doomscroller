"""Autopilot's daily pace against the plan cap (saas/web/static/js/autopilot-plan.js) and page wiring (#126, #133).

The select must never offer more Shorts a day than the plan allows; a channel saved above a downgraded plan's cap
opens clamped with a visible notice. The queue table's action column gets a screen-reader heading like the other tables.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
TEMPLATES = ROOT / "saas" / "web" / "templates" / "app"
NODE = shutil.which("node")

SPEC = r'''
import assert from "node:assert/strict";
import { clampDaily } from "./autopilot-plan.js";

// inside the plan's cap: unchanged, no notice
assert.deepEqual(clampDaily(2, 3), { value: 2, over: false, wanted: 2, max: 3 });
assert.deepEqual(clampDaily(3, 3), { value: 3, over: false, wanted: 3, max: 3 });
// saved above a downgraded plan's cap: clamped to the cap, notice needed
assert.deepEqual(clampDaily(5, 3), { value: 3, over: true, wanted: 5, max: 3 });
assert.deepEqual(clampDaily(12, 1), { value: 1, over: true, wanted: 12, max: 1 });
// junk still yields a usable choice (never zero options, never above the cap)
assert.deepEqual(clampDaily(undefined, 3), { value: 1, over: false, wanted: 1, max: 3 });
assert.deepEqual(clampDaily(0, 3), { value: 1, over: false, wanted: 1, max: 3 });
assert.deepEqual(clampDaily(4, "2"), { value: 2, over: true, wanted: 4, max: 2 });
assert.deepEqual(clampDaily(4, 0), { value: 1, over: true, wanted: 4, max: 1 });

console.log("ok");
'''


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_clamp_daily_caps_at_the_plan_max(tmp_path):
    shutil.copyfile(JS / "autopilot-plan.js", tmp_path / "autopilot-plan.js")
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, encoding="utf-8",
                       cwd=tmp_path, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_channel_template_has_a_daily_notice_and_the_script_uses_the_clamp():
    html = (TEMPLATES / "autopilot.html").read_text(encoding="utf-8")
    tpl = html[html.index("<template data-ap-channel-tpl>"):]
    tpl = tpl[:tpl.index("</template>")]
    assert '<p class="notice" data-ap-daily-notice hidden></p>' in tpl
    js = (JS / "app-autopilot.js").read_text(encoding="utf-8")
    assert 'import { clampDaily } from "./autopilot-plan.js";' in js
    assert "const daily = clampDaily(ch.daily_posts, overview.plan.daily_posts);" in js
    assert "for (let n = 1; n <= daily.max; n += 1)" in js, "options never extend past the plan cap"
    assert "Saved at ${plural(daily.wanted" in js and "but your plan allows" in js
    assert "reveal(dailyNotice, daily.over);" in js


def test_queue_actions_column_has_a_heading_for_screen_readers():
    js = (JS / "app-autopilot.js").read_text(encoding="utf-8")
    assert 'el("th", { scope: "col", class: "actions" }, el("span", { class: "visually-hidden", text: "Actions" }))' in js
    assert 'el("th", { scope: "col", text: "" })' not in js
