-- What the app decided about each waitlist entry (POST /api/waitlist/status, functions/_lib/sync.js), so
-- GET /api/waitlist/me can tell an invited person they are in and hand them their sign-up link. The invite code only
-- works for the Google account of the email it was issued to, so showing it to whoever holds the referral code
-- lets nobody else in.
ALTER TABLE waitlist ADD COLUMN invite_code TEXT;
ALTER TABLE waitlist ADD COLUMN invite_expires_at TEXT;
ALTER TABLE waitlist ADD COLUMN redeemed_at TEXT;
ALTER TABLE waitlist ADD COLUMN app_updated_at TEXT;
