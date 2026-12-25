-- C12 (2026-12-25 audit): at most one COUNTED referral per (referrer, network).
-- The join path check-then-inserts (sibling SELECT, then INSERT); two concurrent joins
-- from one /24 could both pass and both count. This partial unique index makes the
-- second insert fail; waitlist.js catches it and downgrades that entry to 'rejected'
-- (reason sibling_network) instead of erroring the whole join.
-- Reviewer LOW: dedupe any pre-existing races first (keep the earliest counted row per
-- referrer+network, demote the rest) so the index creation cannot fail on live data.
UPDATE waitlist SET referral_status = 'rejected', referral_reason = 'sibling_network'
WHERE referral_status = 'counted' AND referred_by_seq IS NOT NULL AND net_hash IS NOT NULL
  AND seq NOT IN (
    SELECT MIN(seq) FROM waitlist
    WHERE referral_status = 'counted' AND referred_by_seq IS NOT NULL AND net_hash IS NOT NULL
    GROUP BY referred_by_seq, net_hash
  );

CREATE UNIQUE INDEX IF NOT EXISTS uq_waitlist_counted_referral
  ON waitlist (referred_by_seq, net_hash)
  WHERE referral_status = 'counted' AND referred_by_seq IS NOT NULL AND net_hash IS NOT NULL;
