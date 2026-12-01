"""The channel brain: how hard to post and what never to repeat, from one channel's own judged uploads.

Pure and channel-agnostic on purpose. It reads no database, settings or YouTube: the caller hands it the channel's
judged uploads (anything with `published_at`, `views`, `shorts_feed_share`, `engaged_rate`, like `learn.Result`)
and its model summary, and stores what comes back wherever that channel's state lives. The owner pipeline does
that through `learn` and `GrowthState`; a customer's channel would do it through its own store.
"""
from __future__ import annotations

import statistics
from datetime import datetime
from typing import Optional, Sequence

WINDOW = 6
RECOVERY_WINDOW = 3
BASELINE_WINDOW = 30
# A Short the feed is still testing gets a few hundred views; under this at the horizon it was barely shown at all.
FLAT_VIEWS = 25
# Every decision not to post, or to post less, is one of these, recorded the same way (learn.note_decision).
DECISIONS = ("paused", "slowed", "pace", "pace_held", "pattern_held")


def _median(values) -> Optional[float]:
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 3) if values else None


def assess_health(results: Sequence, configured: int, since: Optional[datetime] = None, *,
                  min_gap_minutes: int = 0) -> dict:
    """The channel's state, daily cap, minimum gap, a plain reason and the evidence behind it.

    Judging a video only against the recent median is what let a suppressed channel read as "typical": once every
    upload gets 0 views, 0 is the median. So a flatline is measured against an absolute floor too.
    `since` is the owner's last resume: only uploads after it can show the channel has recovered.
    """
    ordered = sorted(results, key=lambda r: r.published_at)
    gentle = min(configured, 2)

    def verdict(state: str, cap: int, reason: str, recent: Sequence = (), base=None) -> dict:
        return {"state": state, "cap": cap, "gap_minutes": max(min_gap_minutes, 720 // cap) if cap > 0 else 0,
                "reason": reason, "evidence": {
                    "recent_views": [r.views for r in recent],
                    "recent_median": _median(r.views for r in recent),
                    "baseline_median": base,
                    "recent_feed_share": _median(r.shorts_feed_share for r in recent),
                    "recent_engaged": _median(r.engaged_rate for r in recent),
                }}

    if since is not None:
        fresh = [r for r in ordered if r.published_at > since]
        if len(fresh) < WINDOW:
            window = fresh[-RECOVERY_WINDOW:]
            if len(window) == RECOVERY_WINDOW and all(r.views < FLAT_VIEWS for r in window):
                return verdict("flatlined", 0, f"Since you resumed, the last {RECOVERY_WINDOW} uploads all got under "
                               f"{FLAT_VIEWS} views ({[r.views for r in window]}).", window)
            return verdict("recovering", min(configured, 1), f"Resumed: 1 a day until {RECOVERY_WINDOW} new uploads "
                           f"are judged ({len(fresh)} so far).", fresh)
    if len(ordered) < WINDOW:
        return verdict("new", gentle, f"Only {len(ordered)} judged uploads; {gentle} a day until {WINDOW} show how "
                       "the channel does.", ordered)
    recent, earlier = ordered[-WINDOW:], ordered[:-WINDOW][-BASELINE_WINDOW:]
    views = [r.views for r in recent]
    flat = sum(v < FLAT_VIEWS for v in views)
    median, base = _median(views), _median(r.views for r in earlier)
    if flat == len(views):
        return verdict("flatlined", 0, f"The last {len(views)} uploads all got under {FLAT_VIEWS} views ({views}); "
                       f"before them the typical upload got {base or 0:.0f}. YouTube is not showing them, and more "
                       "uploads would only add to the pile.", recent, base)
    if flat > len(views) // 2:
        return verdict("struggling", min(configured, 1), f"{flat} of the last {len(views)} uploads got under "
                       f"{FLAT_VIEWS} views ({views}); slowing to 1 a day.", recent, base)
    # Noise puts half of a healthy channel's windows below its median, so only a real drop slows it.
    if base is None or median < base / 2:
        return verdict("steady", gentle, f"Recent uploads get {median:.0f} views against a typical {base or 0:.0f}; "
                       f"{gentle} a day until they recover.", recent, base)
    return verdict("growing", configured, f"Recent uploads get {median:.0f} views against a typical {base:.0f}; "
                   f"posting the full {configured} a day.", recent, base)


def failing(row: dict) -> bool:
    """A model-summary row tried enough, and clearly worse than the rest of its factor."""
    return row["n"] >= 4 and row["high"] < 0.75 and row["p_best"] < 0.05


def working(row: dict) -> bool:
    return row["n"] >= 4 and row["p_best"] >= 0.8 and row["multiplier"] > 1


def benched_arms(summary: dict, factors: Sequence[str]) -> dict[str, frozenset[str]]:
    """Per factor, the arms the data marked as failing. A factor where every arm fails benches none."""
    out = {}
    for factor, rows in summary.items():
        if factor not in factors:
            continue
        bad = frozenset(row["arm"] for row in rows if failing(row))
        if bad and len(bad) < len(rows):
            out[factor] = bad
    return out


def lessons(summary: dict, factors: Sequence[str]) -> dict[str, list[str]]:
    """What worked and what failed, in words, for the daily plan."""
    rows = [(f, r) for f, rs in summary.items() if f in factors for r in rs]
    line = lambda f, r: f"{f} = {r['arm']} ({r['multiplier']}x views, {r['n']} videos)"
    return {"works": [line(f, r) for f, r in rows if working(r)], "fails": [line(f, r) for f, r in rows if failing(r)]}
