"""#264: autopilot queue times are shown and edited in the account's time zone, not the browser's.

app-autopilot.js gets overview.timezone from /api/autopilot; autopilot-time.js formats each slot (day key, time,
datetime-local input) in that zone and reads a datetime-local wall clock back as that zone's instant.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
NODE = shutil.which("node")

SPEC = r'''
import assert from "node:assert/strict";
import { slotDate, slotDay, slotInput, slotTime } from "./autopilot-time.js";

const iso = "2026-12-28T01:30:00Z";
// account zone UTC while the browser here is America/New_York (TZ env): Monday 28 Dec, 01:30
const utcDay = slotDay(iso, "UTC");
assert.ok(utcDay.includes("Monday") && utcDay.includes("28"), utcDay);
assert.ok(!utcDay.includes("Sunday"), utcDay);
const opts = { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: "UTC" };
assert.equal(slotTime(iso, "UTC"), new Intl.DateTimeFormat(undefined, opts).format(new Date(iso)));
assert.equal(slotTime(iso, "UTC"), "01:30"); // #285: 24-hour copy, even under an en-US (12-hour) default locale
assert.equal(slotInput(iso, "UTC"), "2026-12-28T01:30");
// the browser zone would have said Sunday 27 Dec, 20:30; the account zone wins
const ny = { ...opts, timeZone: "America/New_York" };
assert.equal(slotTime(iso, "America/New_York"), new Intl.DateTimeFormat(undefined, ny).format(new Date(iso)));
assert.equal(slotTime(iso, "America/New_York"), "20:30");
assert.equal(slotInput(iso, "America/New_York"), "2026-12-27T20:30");
// an empty slot defaults to about an hour from now, in the account zone
assert.match(slotInput("", "Asia/Kolkata"), /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/);
assert.equal(slotTime("", "UTC"), "");

// a wall-clock edit is read as the account zone: UTC keeps the time, New York in December is UTC-5
assert.equal(slotDate("2026-12-28T01:30", "UTC").toISOString(), "2026-12-28T01:30:00.000Z");
assert.equal(slotDate("2026-12-27T20:30", "America/New_York").toISOString(), "2026-12-28T01:30:00.000Z");
assert.equal(slotDate("2026-07-01T09:15", "America/New_York").toISOString(), "2026-07-01T13:15:00.000Z");
assert.equal(slotDate("2026-12-28T01:30", "Asia/Kolkata").toISOString(), "2026-12-27T20:00:00.000Z");
// edit round-trip preserves the instant
assert.equal(slotDate(slotInput(iso, "America/New_York"), "America/New_York").toISOString(), "2026-12-28T01:30:00.000Z");
assert.equal(slotDate(slotInput(iso, "Asia/Kolkata"), "Asia/Kolkata").toISOString(), "2026-12-28T01:30:00.000Z");
// #286: a nonexistent spring-gap wall time shifts FORWARD (03:30 EDT = 07:30Z), never back to 01:30 EST
assert.equal(slotDate("2026-03-08T02:30", "America/New_York").toISOString(), "2026-03-08T07:30:00.000Z");
assert.equal(slotInput(slotDate("2026-03-08T02:30", "America/New_York").toISOString(), "America/New_York"), "2026-03-08T03:30");
assert.equal(slotDate("2026-03-29T01:30", "Europe/London").toISOString(), "2026-03-29T01:30:00.000Z"); // 02:30 BST
// fall-back ambiguous 01:30 keeps its first (EDT) occurrence; normal days above are untouched
assert.equal(slotDate("2026-11-01T01:30", "America/New_York").toISOString(), "2026-11-01T05:30:00.000Z");
// no account zone yet: falls back to the browser zone instead of crashing
assert.ok(!Number.isNaN(slotDate("2026-12-28T01:30", "").getTime()));

console.log("ok");
'''


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_autopilot_times_use_the_account_time_zone(tmp_path):
    shutil.copyfile(JS / "autopilot-time.js", tmp_path / "autopilot-time.js")
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    env = {**os.environ, "TZ": "America/New_York"}
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, encoding="utf-8",
                       cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_autopilot_script_uses_the_account_zone_for_display_and_edits():
    js = (JS / "app-autopilot.js").read_text(encoding="utf-8")
    assert 'from "./autopilot-time.js"' in js
    assert 'zone = overview.timezone || ""' in js
    assert "toLocaleDateString" not in js and "toLocaleTimeString" not in js
    assert "new Date(when.value)" not in js
    assert "slotInput(item.slot_at, zone)" in js
    assert "slotDate(when.value, zone).toISOString()" in js
    # an untouched wall clock is not resent, so a DST fall-back slot keeps its exact instant
    assert "when.value !== slotInput(item.slot_at, zone)" in js
