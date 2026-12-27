// /app/billing: the line under the plan name for a subscription from GET /api/billing/subscription, and the
// account after a credit promo. Pure (no DOM) so the branch order is tested in node (tests/saas/test_web_billing_plan.py).

/** The account after a credit promo: the server's new balance, or the grant added to what the page had. Never
 *  assumes the page loaded an account (#266: the promo can succeed while GET /api/me failed). */
export function creditPromo(account, res) {
  const balance = res.balance ?? ((Number(account?.balance) || 0) + (Number(res.credits_granted) || 0));
  return account ? { ...account, balance } : { balance };
}

/**
 * { text, cancel, help } for the subscription. `end` is the formatted current_period_end, `grace` the
 * formatted end of the past-due grace (service.PAST_DUE_GRACE, sent as grace_ends_at).
 * Order matters: an ending plan (cancel_at_period_end) wins over past_due (#245: paying does not un-cancel a
 * plan ending at period end, so never promise to keep it or say "unless it clears") and over manual_renewal
 * (a canceled pass never says it renews), then past_due, then canceled/incomplete, then renewal.
 */
export function planLine(sub, { end = "", grace = "" } = {}) {
  if (!sub) return { text: "", cancel: false, help: false };
  const status = sub.status || "active";
  if (status === "canceled") {
    return { text: "Your plan has ended. You keep the minutes already added.", cancel: true, help: false };
  }
  if (status === "incomplete") {
    return { text: "Your payment didn’t finish, so your plan isn’t active yet.", cancel: true, help: true };
  }
  // #212: a BMC membership is fixed/cancelled on BMC's portal, never with the in-app cancel
  if (sub.provider === "bmc") {
    if (sub.cancel_at_period_end) {
      return { text: "Cancellation is handled at Buy Me a Coffee. You keep the minutes already added.", cancel: true, help: false };
    }
    if (status === "past_due") {
      const until = grace || end;
      return {
        text: `Your last payment at Buy Me a Coffee didn’t go through — update ${until ? `it there before ${until}` : "your payment there"} to keep your plan.`,
        cancel: true,
        help: false,
      };
    }
    return {
      text: `${sub.amount} a ${sub.interval === "year" ? "year" : "month"} · billed at Buy Me a Coffee${end ? `, renews ${end}` : ""}. Cancel there to stop future billing.`,
      cancel: true,
      help: false,
    };
  }
  if (sub.cancel_at_period_end) {
    return {
      text: end ? `Ends ${end}. You keep the minutes already added.`
        : "Ends at the end of this period. You keep the minutes already added.",
      cancel: true,
      help: false,
    };
  }
  if (status === "past_due") {
    const until = grace || end;
    return {
      text: `Your last payment didn’t go through — ${until ? `your plan ends ${until}` : "your plan will end soon"} unless it clears.`,
      cancel: true,
      help: true,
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

/**
 * #243/#245: { show, message, label } for the BMC portal box, on the same membership states as planLine.
 * An already cancelled membership (cancel_at_period_end) hides the box even while past_due, because planLine
 * already says it ends; otherwise past_due points at updating the payment at BMC (before the formatted grace
 * date when known); non-BMC or ended memberships have no portal box.
 */
export function portalCopy(sub, { grace = "" } = {}) {
  const hidden = { show: false, message: "", label: "" };
  if (!sub || sub.provider !== "bmc") return hidden;
  const status = sub.status || "active";
  if (sub.cancel_at_period_end) return hidden;
  if (status === "past_due") {
    return {
      show: true,
      message: `Update your payment at Buy Me a Coffee${grace ? ` before ${grace}` : ""} to keep your plan.`,
      label: "Update payment at Buy Me a Coffee",
    };
  }
  if (status !== "active") return hidden;
  return {
    show: true,
    message: "Cancel your Buy Me a Coffee membership in the portal to stop future billing.",
    label: "Cancel at Buy Me a Coffee",
  };
}
