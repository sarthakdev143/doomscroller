// /app/autopilot: queue times are the account's time zone (GET /api/autopilot timezone), not the browser's.
// Pure (no DOM) so the conversions are tested in node (tests/saas/test_web_autopilot_time.py).

const zoneOf = (tz) => tz || Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

function fields(ms, tz, opts) {
  const out = {};
  for (const p of new Intl.DateTimeFormat("en-US", { ...opts, timeZone: zoneOf(tz) }).formatToParts(new Date(ms))) {
    out[p.type] = p.value;
  }
  return out;
}

export function slotDay(iso, tz) {
  return new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "short", timeZone: zoneOf(tz) })
    .format(new Date(iso));
}

export function slotTime(iso, tz) {
  return iso ? new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23", timeZone: zoneOf(tz) })
    .format(new Date(iso)) : "";
}

export function slotInput(iso, tz) {
  const p = fields(iso ? Date.parse(iso) : Date.now() + 3600e3, tz,
    { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  return `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`;
}

/** A datetime-local wall clock ("2026-12-28T01:30") read as the account's time zone -> Date (UTC instant). */
export function slotDate(value, tz) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(value);
  if (!m) return new Date(value);
  const wall = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
  const offset = (ms) => {
    const p = fields(ms, tz, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
      second: "2-digit", hourCycle: "h23" });
    return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second) - ms;
  };
  const guess = wall - offset(wall);
  const result = wall - offset(guess); // second pass settles the offset at a DST change
  // Spring gap: the wall time never occurred, so the result rounds back to an earlier wall time
  // (e.g. 02:30 -> 01:30 EST). Shift forward by the gap instead of landing before the jump.
  // (Where the result already lands after the gap, e.g. Europe/London, leave it.)
  const p = fields(result, tz, { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hourCycle: "h23" });
  const back = Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute, +p.second);
  return new Date(back < wall ? result + (wall - back) : result);
}
