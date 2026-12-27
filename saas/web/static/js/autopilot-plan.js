// /app/autopilot: what the daily-post select may offer when a channel's saved pace is above the plan's cap (#126).
// Pure (no DOM) so the clamp is tested in node (tests/saas/test_web_autopilot_plan.py).
export function clampDaily(wanted, cap) {
  const max = Math.max(1, Math.floor(Number(cap) || 1));
  const have = Math.max(1, Math.floor(Number(wanted) || 1));
  return { value: Math.min(have, max), over: have > max, wanted: have, max };
}
