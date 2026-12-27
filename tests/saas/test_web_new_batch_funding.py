"""#255: /app/new batch funding (saas/web/static/js/app-new.js planBatch) mirrors fundingOf and ledger.reserve.

The page's own pure funding functions are lifted out of app-new.js and run under node: a zero-balance free user's
later links start free (partially) until the free meters run out, each free-funded link holds only its start
(price.low minutes and 1 Short, as ledger.reserve does), paid links spend the balance in order, and only links that
cannot start free add to the cost range / "need more minutes" total.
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

PRELUDE = r'''
import assert from "node:assert/strict";
let clipsNow = 5;
function clipsValue() { return clipsNow; }
const form = { elements: { max_clip_seconds: { value: "60" } } };
const state = { account: null, batch: [] };
'''

ASSERTIONS = r'''
const quote = { credits_source: 5, multiplier: 3, seconds_per_short_guard: 30 };
const link = (extra = {}) => ({ url: "https://example.com/v", duration_s: 300, credits: 5, quote, ...extra });
const price = { q: quote, d: 300, len: 60, low: 5, high: 15, want: 5 };
const run = (account, batch, clips = 5, len = 60) => {
  clipsNow = clips;
  form.elements.max_clip_seconds.value = String(len);
  state.account = account;
  state.batch = batch;
  const total = planBatch();
  return { total, batch: state.batch.map((b) => ({ funding: b.funding, price: b.price })) };
};

// fundingOf keeps ledger.reserve's order: whole-job free, then paid credits, then partial free, then nothing
assert.deepEqual(fundingOf(price, { balance: 5, free: { minutes: 15, shorts: 5 } }),
  { funding: "free", covers: 5, whole: true });
assert.deepEqual(fundingOf(price, { balance: 5, free: { minutes: 10, shorts: 10 } }),
  { funding: "credits", covers: 1 });
assert.deepEqual(fundingOf(price, { balance: 0, free: { minutes: 10, shorts: 10 } }),
  { funding: "free", covers: 3 });
assert.deepEqual(fundingOf(price, { balance: 0, free: { minutes: 4, shorts: 10 } }),
  { funding: null, covers: 0 });
assert.deepEqual(fundingOf(price, { balance: 0, free: { minutes: 10, shorts: 0 } }),
  { funding: null, covers: 0 });

// the issue's case: zero-balance free user (10 min / 10 Shorts), three 300 s links, 5 Shorts each.
// Each link alone is partial-free; the batch funds the first two from the meters (low/1 held each) and only the
// third needs paid minutes.
{
  const account = { balance: 0, free: { minutes: 10, shorts: 10 } };
  const r = run(account, [link(), link(), link()], 5, 60);
  assert.deepEqual(r.batch.map((b) => b.funding), ["free", "free", null]);
  assert.deepEqual(r.batch.map((b) => ({ low: b.price.low, high: b.price.high, want: b.price.want })),
    [{ low: 5, high: 15, want: 5 }, { low: 5, high: 15, want: 5 }, { low: 5, high: 15, want: 5 }]);
  assert.deepEqual(r.total, { low: 5, high: 15 });
  assert.deepEqual(account, { balance: 0, free: { minutes: 10, shorts: 10 } }, "planning never mutates the account");
}

// "As many as possible": high 30 min is beyond the 10 free minutes, yet the job still starts free and stops there
{
  const r = run({ balance: 0, free: { minutes: 10, shorts: 10 } }, [link()], "auto", 60);
  assert.deepEqual(r.batch.map((b) => b.funding), ["free"]);
  assert.deepEqual({ low: r.batch[0].price.low, high: r.batch[0].price.high, want: r.batch[0].price.want },
    { low: 5, high: 30, want: 10 });
  assert.deepEqual(r.total, { low: 0, high: 0 });
}

// a whole-free job holds low/1, not high/want: with 49 min / 6 Shorts all three links still start free
{
  const r = run({ balance: 0, free: { minutes: 49, shorts: 6 } }, [link(), link(), link()], 5, 60);
  assert.deepEqual(r.batch.map((b) => b.funding), ["free", "free", "free"]);
  assert.deepEqual(r.total, { low: 0, high: 0 });
}

// paid links spend the balance in order, so a later link falls through to partial free; unfunded links stay counted
{
  const r = run({ balance: 5, free: { minutes: 10, shorts: 12 } }, [link(), link(), link(), link()], 5, 60);
  assert.deepEqual(r.batch.map((b) => b.funding), ["credits", "free", "free", null]);
  assert.deepEqual(r.total, { low: 10, high: 30 });
}

// before the account loads every link is priced as paid, as single-link mode does
{
  const r = run(null, [link(), link()], 5, 60);
  assert.deepEqual(r.batch.map((b) => b.funding), ["credits", "credits"]);
  assert.deepEqual(r.total, { low: 10, high: 30 });
}

// an item without a quote keeps the server estimate and still gets the funding order
{
  const r = run({ balance: 0, free: { minutes: 10, shorts: 10 } },
    [{ url: "https://example.com/x", duration_s: 0, credits: 4 }], 5, 60);
  assert.deepEqual(r.batch[0].price, { low: 4, high: 4, want: 1 });
  assert.equal(r.batch[0].funding, "free");
  assert.deepEqual(r.total, { low: 0, high: 0 });
}

console.log("ok");
'''


def _plan_source() -> str:
    js = (JS / "app-new.js").read_text(encoding="utf-8")
    pure = js[js.index("/** charge_for,"):js.index("function rangeText(price)")]
    batch = js[js.index("function planBatch() {"):js.index("function drawBatch()")]
    assert "function fundingOf(" in pure and "function planBatch()" in batch
    return pure + "\n" + batch


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_batch_plan_mirrors_funding_of_and_reserve(tmp_path):
    spec = PRELUDE + "\n" + _plan_source() + "\n" + ASSERTIONS
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(spec, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, encoding="utf-8",
                       cwd=tmp_path, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_batch_plan_uses_funding_of_not_a_whole_job_check():
    js = (JS / "app-new.js").read_text(encoding="utf-8")
    block = js[js.index("function planBatch() {"):js.index("function drawBatch()")]
    assert "fundingOf(b.price" in block
    assert "const whole" not in block
    assert "free.minutes -= b.price.low" in block and "free.shorts -= 1" in block
    assert "balance -= b.price.low" in block
    assert "total.low += b.price.low" in block and "total.high += b.price.high" in block
    # the batch summary still charges the paid total and labels free-funded links "Free"
    assert 'item.funding === "free" ? "Free"' in js
    assert "const freeCount = ready.filter((b) => b.funding === \"free\").length;" in js
