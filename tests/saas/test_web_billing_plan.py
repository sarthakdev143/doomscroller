"""The plan line on /app/billing (saas/web/static/js/billing-plan.js), tested in node (#122, #123).

planLine is pure so the branch order is asserted directly: past_due first, cancel_at_period_end before
manual_renewal, canceled/incomplete honest, and only a live auto-renewing plan says "renews".
"""
from __future__ import annotations

import json
import re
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
import { planLine } from "./billing-plan.js";

const end = "30 Sep 2026";
const grace = "14 Oct 2026";
const base = { status: "active", amount: "$15", interval: "month", label: "Monthly",
  cancel_at_period_end: false, manual_renewal: false };

// nothing to say without a subscription
assert.deepEqual(planLine(null), { text: "", cancel: false, help: false });
assert.deepEqual(planLine(undefined), { text: "", cancel: false, help: false });

// a live plan says when it renews and when it ends
let r = planLine(base, { end });
assert.equal(r.text, "$15 a month · renews 30 Sep 2026");
assert.equal(r.cancel, false); assert.equal(r.help, false);
r = planLine({ ...base, interval: "year" }, { end });
assert.equal(r.text, "$15 a year · renews 30 Sep 2026");

// a manual pass says it renews by hand and can still be cancelled
r = planLine({ ...base, manual_renewal: true, label: "30-day pass" }, { end });
assert.equal(r.text, "30-day pass, ends 30 Sep 2026. Renews manually: we’ll email you 3 days before it ends.");
assert.equal(r.cancel, false); assert.equal(r.help, false);

// #122: cancel_at_period_end wins over manual_renewal, so a cancelled pass never says it renews
r = planLine({ ...base, manual_renewal: true, cancel_at_period_end: true, label: "30-day pass" }, { end });
assert.equal(r.text, "Ends 30 Sep 2026. You keep the minutes already added.");
assert.equal(r.cancel, true);
assert.ok(!/renews/i.test(r.text));
r = planLine({ ...base, cancel_at_period_end: true }, { end });
assert.equal(r.text, "Ends 30 Sep 2026. You keep the minutes already added.");
assert.equal(r.cancel, true);

// #123: past_due names the date the plan ends unless it clears, and never "renews <past date>"
r = planLine({ ...base, status: "past_due", cancel_at_period_end: true, manual_renewal: true },
  { end: "1 Sep 2026", grace });
assert.equal(r.text, "Your last payment didn’t go through — your plan ends 14 Oct 2026 unless it clears.");
assert.equal(r.cancel, true); assert.equal(r.help, true);
assert.ok(!/renews/i.test(r.text));
// no grace date sent: falls back to the period end; no dates at all: plain words, never invented
r = planLine({ ...base, status: "past_due" }, { end });
assert.equal(r.text, `Your last payment didn’t go through — your plan ends ${end} unless it clears.`);
r = planLine({ ...base, status: "past_due" }, {});
assert.equal(r.text, "Your last payment didn’t go through — your plan will end soon unless it clears.");

// canceled and incomplete say what happened, offer support when the payment needs it, never claim a renewal
r = planLine({ ...base, status: "canceled", manual_renewal: true, cancel_at_period_end: true }, { end });
assert.equal(r.text, "Your plan has ended. You keep the minutes already added.");
assert.equal(r.cancel, true); assert.equal(r.help, false);
assert.ok(!/renews/i.test(r.text));
r = planLine({ ...base, status: "incomplete" }, { end });
assert.equal(r.text, "Your payment didn’t finish, so your plan isn’t active yet.");
assert.equal(r.cancel, true); assert.equal(r.help, true);
assert.ok(!/renews/i.test(r.text));

// #191: a subscription with no current_period_end (BMC) omits the date clause instead of rendering "Ends ."
r = planLine({ ...base, cancel_at_period_end: true }, {});
assert.equal(r.text, "Ends at the end of this period. You keep the minutes already added.");
assert.equal(r.cancel, true);
assert.ok(!r.text.includes("Ends ."));
r = planLine({ ...base, manual_renewal: true, label: "30-day pass" }, {});
assert.equal(r.text, "30-day pass. Renews manually: we’ll email you 3 days before it ends.");
r = planLine(base, {});
assert.equal(r.text, "$15 a month · renews automatically");

// #191 follow-up: a BMC membership keeps billing on BMC's portal, so the line never claims it ends here
r = planLine({ ...base, provider: "bmc", cancel_at_period_end: true }, { end });
assert.equal(r.text, "Cancellation is handled at Buy Me a Coffee. You keep the minutes already added.");
assert.equal(r.cancel, true);
assert.ok(!r.text.includes("Ends "));

// #212: an ACTIVE BMC membership never offers the in-app cancel button; the line routes to BMC's portal
r = planLine({ ...base, provider: "bmc" }, { end });
assert.equal(r.text, "$15 a month · billed at Buy Me a Coffee, renews 30 Sep 2026. Cancel there to stop future billing.");
assert.equal(r.cancel, true); assert.equal(r.help, false);
r = planLine({ ...base, provider: "bmc" }, {});
assert.equal(r.text, "$15 a month · billed at Buy Me a Coffee. Cancel there to stop future billing.");
assert.equal(r.cancel, true); assert.equal(r.help, false);
// a paused (past_due) BMC membership points at BMC to fix the payment, never offers the local cancel
r = planLine({ ...base, provider: "bmc", status: "past_due" }, { end: "1 Sep 2026", grace });
assert.equal(r.text, "Your last payment at Buy Me a Coffee didn’t go through — update it there before 14 Oct 2026 to keep your plan.");
assert.equal(r.cancel, true); assert.equal(r.help, false);
assert.ok(!/renews/i.test(r.text));
r = planLine({ ...base, provider: "bmc", status: "past_due" }, {});
assert.equal(r.text, "Your last payment at Buy Me a Coffee didn’t go through — update your payment there to keep your plan.");
assert.equal(r.cancel, true); assert.equal(r.help, false);
// canceled/incomplete BMC memberships keep the generic honest lines
r = planLine({ ...base, provider: "bmc", status: "canceled" }, { end });
assert.equal(r.text, "Your plan has ended. You keep the minutes already added.");

console.log("ok");
'''


@pytest.mark.skipif(NODE is None, reason="node not installed")
def test_plan_line_branches(tmp_path):
    shutil.copyfile(JS / "billing-plan.js", tmp_path / "billing-plan.js")
    (tmp_path / "package.json").write_text(json.dumps({"type": "module"}), encoding="utf-8")
    (tmp_path / "spec.js").write_text(SPEC, encoding="utf-8")
    r = subprocess.run([NODE, str(tmp_path / "spec.js")], capture_output=True, text=True, encoding="utf-8",
                       cwd=tmp_path, stdin=subprocess.DEVNULL, timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr or r.stdout


def test_app_billing_uses_the_plan_line_and_grace_date():
    js = (JS / "app-billing.js").read_text(encoding="utf-8")
    assert 'from "./billing-plan.js"' in js and "planLine(subscription" in js
    assert "grace_ends_at" in js
    # the support mailto is shown for the states planLine marks as needing help, hidden otherwise
    assert '[data-bill-help]' in js
    assert "help.hidden = !line.help" in js and "help.hidden = true" in js
    # #212: the in-app cancel is hidden whenever planLine says so, and a BMC membership always says so
    assert "cancel.hidden = line.cancel" in js


def test_app_billing_offers_the_bmc_portal_instead_of_faking_a_cancel():
    """#191: a BMC cancel response carries portal_url + message; the page shows them and never toasts success.

    The GET subscription response carries the same portal fields, so a reload keeps the portal link (#191 review)."""
    js = (JS / "app-billing.js").read_text(encoding="utf-8")
    html = (TEMPLATES / "billing.html").read_text(encoding="utf-8")
    assert re.search(
        r'if \(res\.portal_url\) \{[\s\S]*?portal = portalOf\(res\)[\s\S]*?\} else \{[\s\S]*?toast\("Your plan ends at the end of this period\."\)',
        js), "portal_url branch must show the portal and the success toast must stay on the non-BMC branch"
    assert "function portalOf(res)" in js and "res.portal_url" in js and "res.message" in js
    assert "portal = sub.status === \"fulfilled\" ? portalOf(sub.value) : null" in js
    assert "if (portal && subscription)" in js  # an active BMC load from GET shows the portal box
    assert "[data-bill-portal]" in js and "[data-bill-portal-link]" in js and "[data-bill-portal-message]" in js
    assert "link.href = portal.url" in js or ".href = portal.url" in js
    assert 'data-bill-portal hidden' in html
    assert 'data-bill-portal-link' in html and 'data-track="billing-cancel-portal"' in html
    assert 'target="_blank"' in html and 'rel="noopener"' in html
    assert "Cancel at Buy Me a Coffee" in html
