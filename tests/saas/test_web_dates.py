"""dateTime() in saas/web/static/js/api.js shows the year only when it is not the current one (#194).

All 16 call sites (ledger, sessions, key expiry, renewals, job times, publish times) inherit the helper.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "saas" / "web" / "static" / "js"
NODE = shutil.which("node")

SPEC = r'''
import assert from "node:assert/strict";
globalThis.window = { __dsSiteReady: true };
globalThis.document = {};
const { dateTime } = await import("./api.js");

const y = new Date().getFullYear();
const opts = { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };

// same calendar year: unchanged (no year churn across the app)
const same = new Date(y, 5, 15, 10, 30);
assert.equal(dateTime(same.toISOString()), same.toLocaleString(undefined, opts));

// next and previous year: the year is included so a 1-year key/renewal is not read as this year
const next = new Date(y + 1, 0, 26, 10, 30);
assert.equal(dateTime(next.toISOString()), next.toLocaleString(undefined, { ...opts, year: "numeric" }));
assert.ok(dateTime(next.toISOString()).includes(String(y + 1)));
const prev = new Date(y - 1, 11, 31, 10, 30);
assert.equal(dateTime(prev.toISOString()), prev.toLocaleString(undefined, { ...opts, year: "numeric" }));
assert.ok(dateTime(prev.toISOString()).includes(String(y - 1)));

// junk still yields an empty string
assert.equal(dateTime("not a date"), "");
assert.equal(dateTime(""), "");

console.log("ok");
'''


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_date_time_includes_the_year_when_not_current(tmp_path):
    for name in ("api.js", "site.js"):
        shutil.copyfile(JS / name, tmp_path / name)
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, encoding="utf-8",
                       cwd=tmp_path, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout
