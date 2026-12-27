// /app/billing: the line under the plan name for a subscription from GET /api/billing/subscription.
// Pure (no DOM) so the branch order is tested in node (tests/saas/test_web_billing_plan.py).

/**
 * { text, cancel, help } for the subscription. `end` is the formatted current_period_end, `grace` the
 * formatted end of the past-due grace (service.PAST_DUE_GRACE, sent as grace_ends_at).
 * Order matters: a failed payment (past_due) is said first, then an ending plan (cancel_at_period_end wins
 * over manual_renewal, so a canceled pass never says it renews), then canceled/incomplete, then renewal.
 */
export function planLine(sub, { end = "", grace = "" } = {}) {
  if (!sub) return { text: "", cancel: false, help: false };
  const status = sub.status || "active";
  if (status === "past_due") {
    const until = grace || end;
    return {
      text: `Your last payment didn’t go through — ${until ? `your plan ends ${until}` : "your plan will end soon"} unless it clears.`,
      cancel: true,
      help: true,
    };
  }
  if (status === "canceled") {
    return { text: "Your plan has ended. You keep the minutes already added.", cancel: true, help: false };
  }
  if (status === "incomplete") {
    return { text: "Your payment didn’t finish, so your plan isn’t active yet.", cancel: true, help: true };
  }
  if (sub.cancel_at_period_end) {
    // a BMC membership keeps billing until it is cancelled on BMC's portal, so never claim it ends here
    if (sub.provider === "bmc") {
      return { text: "Cancellation is handled at Buy Me a Coffee. You keep the minutes already added.", cancel: true, help: false };
    }
    return {
      text: end ? `Ends ${end}. You keep the minutes already added.`
        : "Ends at the end of this period. You keep the minutes already added.",
      cancel: true,
      help: false,
    };
  }
  if (sub.manual_renewal) {
    return {
      text: `${sub.label}${end ? `, ends ${end}` : ""}. Renews manually: we’ll email you 3 days before it ends.`,
      cancel: false,
      help: false,
    };
  }
  return {
    text: `${sub.amount} a ${sub.interval === "year" ? "year" : "month"} · renews ${end || "automatically"}`,
    cancel: false,
    help: false,
  };
}
