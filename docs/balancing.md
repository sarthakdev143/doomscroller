# Load balancing shared resources

Owner rule: every shared resource (API keys, accounts, runners) is load-balanced, not used until it fails.
`app/balance.py` does that for any named pool. It is stdlib only and stores no member in the clear.

```python
from app import balance

member = balance.pick("opencode", keys)      # None: every member is capped or backing off
balance.wait("opencode", keys)               # seconds until one is usable (0: one is now)
balance.record("opencode", member, units=1)  # a success, costing units (calls, or tokens)
balance.penalize("opencode", member, 429)    # a refusal: returns the seconds this member now rests
balance.usage("opencode", member)            # (units this hour, units today), for logs that name it by index
```

- **Selection.** Fewest units in the last hour, then least recently used, then a per-job rotation. A GitHub job is a
  fresh machine, so the rotation starts at an offset from a hash of `GITHUB_RUN_ID`, and jobs start on different members.
- **Soft caps.** Per member, hourly and daily, in the pool's units: `BALANCE_CAPS` as JSON
  (`{"opencode": {"hour": 40, "day": 400}}`), else `balance.DEFAULT_CAPS`. A pool with no caps has none. A member at
  its cap is skipped until enough of its use ages out.
- **Backoff.** `penalize` rests only that member: 60 s, then 2, 4, 8 ... minutes, at most an hour. After 4 failures in
  a row, or on a 401 (a wrong key), it rests a day. A `record` ends the backoff.
- **State.** Each process keeps its own. `BALANCE_STATE_FILE` (JSON) shares it across processes: the SaaS engine sets
  it to `<data dir>/_shared_cache/balance.json`, and a GitHub job keeps it in memory. Members are stored as a SHA-256
  prefix. Log a member by its index (`app.apikeys.label`), never by value.

Pools in use: `opencode` (the `OPENCODE_API_KEY` accounts, `app/clipper/ai.py`, which spreads use and rests a key
on a 401), and `opencode:<model>` (that key's limit on one model, rested on a 429 or 403). Other pools (`groq`, `gemini`,
`deepgram`, `render-runners`) are not wired yet.
