# Razorpay (INR buyers)

Razorpay takes payments from buyers charged in rupees. It replaces Buy Me a Coffee for them. The Buy Me a Coffee code
still works but is no longer selected. The code: `saas/billing/providers.py` (`RazorpayProvider`),
`saas/billing/webhooks.py` (`/webhooks/razorpay`) and `saas/billing/razorpay_sync.py` (checks with Razorpay and the pass
reminder).

## Who pays through what

The provider is chosen **per currency** (`saas/billing/catalog.py`, `provider_name_for`):

| Buyer is charged in | Provider |
|---|---|
| INR | `SAAS_PAYMENT_PROVIDER_INR` (set to `razorpay`) |
| any other currency (USD for the US, UK, EU and the rest of the world) | `SAAS_PAYMENT_PROVIDER_DEFAULT` |

Non-INR buyers go to the default provider. An international provider priced in USD is a separate task. Until it
exists, `SAAS_PAYMENT_PROVIDER_DEFAULT` decides what non-INR buyers get:
- `bmc`: Buy Me a Coffee, as before.
- `razorpay`: only if Razorpay has **International Payments** enabled on your account.

Watch out: the live catalog (`saas/billing/seed_catalog.json`) has **only INR prices and no region tiers** today. So
every buyer, wherever they are, is charged in INR, and with `SAAS_PAYMENT_PROVIDER_INR=razorpay` everyone goes to
Razorpay. Non-INR buyers only reach the default provider once USD prices and an `IN -> INR` region tier are in the
catalog. That is part of the international-provider task.

Pages never hard-code the provider. The terms, the privacy page and the app's billing page read it from the same
selection (`catalog.payment_words`, and the catalog's `provider` field).

## Settings (`.env.saas`)

| Setting | Value |
|---|---|
| `SAAS_RAZORPAY_KEY_ID` | Dashboard > Account & Settings > API Keys: `rzp_test_...` in test mode, `rzp_live_...` in live mode |
| `SAAS_RAZORPAY_KEY_SECRET` | the secret shown once, when the key is generated |
| `SAAS_RAZORPAY_WEBHOOK_SECRET` | the secret you type when you create the webhook (below) |
| `SAAS_PAYMENT_PROVIDER_INR` | `razorpay` |
| `SAAS_PAYMENT_PROVIDER_DEFAULT` | the provider for everyone else (see above): `bmc` for now, or `razorpay` |
| `SAAS_PLAN_BILLING` | `subscription` (default) or `pass` (below) |

Never paste these into chat, a commit or a screenshot. `.env.saas` is the only place for them.

## Webhook

- **URL:** `https://doomscroller-app.pages.dev/webhooks/razorpay` (your `SAAS_PUBLIC_URL` + `/webhooks/razorpay`).
  The app origin's edge (`edge-app/`) sends every `/webhooks/*` path except `/webhooks/bmc` straight to the app on the
  laptop, the raw body and `X-Razorpay-Signature` unchanged (`edge-app/test/pages.test.mjs`). Nothing to deploy.
- **Secret:** a long random string. Put the same string in `SAAS_RAZORPAY_WEBHOOK_SECRET`.
- **Events** to tick:
  - `payment_link.paid`: credit packs, and passes in pass mode
  - `subscription.charged`, `subscription.cancelled`, `subscription.completed`, `subscription.halted`: plans in
    subscription mode
  - `refund.processed`: takes back the credits, by the rule in CONTRACT.md
  - `payment.dispute.created`: takes back the credits and puts a billing hold on the account

**When the laptop is off.** Razorpay retries a failed delivery for 24 hours, then **disables the webhook** and emails
you. Payment links are safe anyway:
- When the buyer comes back to `/billing/return`, the app asks Razorpay (`GET /v1/payment_links/{id}`) and credits a
  paid link straight away.
- While the app runs, it checks every open Razorpay payment link from the last 7 days every 5 minutes.

Both use the webhook's own handler, so the amount is re-checked against our price and one payment is credited once,
whichever comes first.

Subscription renewals (`subscription.charged`) only arrive by webhook. After a long outage, turn the webhook back on
(Dashboard > Webhooks > Edit > Enable). Razorpay does not re-send what it missed, so check its Subscriptions list
against the app's admin panel.

## Plans: subscription or 30-day pass

**`SAAS_PLAN_BILLING=subscription`** (the default) needs Razorpay **Subscriptions** enabled on your account. Each plan
price needs a Razorpay plan that charges exactly our price:

```powershell
.venv-saas\Scripts\python.exe scripts\saas_manage.py rzp-plans                    # what is mapped, and what isn't
.venv-saas\Scripts\python.exe scripts\saas_manage.py rzp-plans --create           # dry run: what it would create
.venv-saas\Scripts\python.exe scripts\saas_manage.py rzp-plans --create --yes     # create them in Razorpay and map them
```

To map a plan you made yourself in the Dashboard:
`saas_manage.py rzp-map plan creator --interval month --plan-id plan_XXXX` (`--currency INR --tier default` are the
defaults). A plan whose Razorpay amount differs from our price is refused at the first charge and flagged, never
credited.

**`SAAS_PLAN_BILLING=pass`** is the fallback if Razorpay won't enable Subscriptions for an unregistered account. It
applies only to buyers Razorpay charges. Everyone else keeps their provider's plans.
- Buying a plan is a one-off payment link for a **30-day pass**: the plan's monthly minutes right away, with the usual
  rollover cap. It never renews by itself, and the usual billing maintenance ends it when the 30 days are up.
- Yearly plans aren't offered in this mode.
- Buying the same plan while a pass runs adds 30 days after the current end. Switching plans waits until the pass ends.
- The billing page says "Renews manually: we'll email you 3 days before it ends". That email goes out once per pass
  period, through the app's normal mailer, so SMTP must be configured (`saas_manage.py mail-test`).

## Go live

Do it in **test mode** first: the Dashboard's Test/Live switch, top right.

1. **Account.** Sign up as an Individual / Unregistered business and finish KYC. Ask support to enable **Payment
   Links**. Also ask for **Subscriptions**, or use pass mode. If non-INR buyers will pay through Razorpay, ask for
   **International Payments** too.
2. **Test keys.** In test mode, open Account & Settings > API Keys > Generate. Put the key id and secret in
   `.env.saas` with the other settings above (`SAAS_PAYMENT_PROVIDER_INR=razorpay`).
3. **Test webhook.** In test mode, open Webhooks > Add New Webhook. Use the URL, secret and events above. Put the
   secret in `SAAS_RAZORPAY_WEBHOOK_SECRET`.
4. **Plans** (subscription mode only): run `saas_manage.py rzp-plans --create --yes`. Test mode has its own plans.
5. **Restart** the app: `powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 restart`. The
   log says `checking open Razorpay payments every 5 minutes`.
6. **Test buys** with your own account from India, using Razorpay's test card or UPI `success@razorpay`:
   - Buy a pack: the minutes appear when you land back on `/app/billing`.
   - Buy a plan: you get the monthly minutes, and the billing page shows the plan or the 30-day pass.
   - Check Dashboard > Webhooks: deliveries are green (200).
   - Stop the app, pay another link, then start the app again and open `/app/billing`. The minutes still arrive.
7. **Live.** Switch the Dashboard to Live mode, then:
   - Generate live keys.
   - Create the webhook again with the same URL, events and a **new** secret.
   - In subscription mode, run `rzp-plans --create --yes` again with the live keys. Each mapping remembers its mode
     (`razorpay_plan_mode`), so plans mapped with test keys count as missing and are replaced by live ones.
   - Replace the three `SAAS_RAZORPAY_*` values in `.env.saas` and restart.
8. **Retire Buy Me a Coffee for INR.** `SAAS_PAYMENT_PROVIDER_INR=razorpay` already sends INR buyers to Razorpay.
   Keep the BMC webhook until its last memberships have ended.

**Roll back:** set `SAAS_PAYMENT_PROVIDER_INR=bmc` and restart. Payments already made stay credited. Razorpay
webhooks keep working for refunds and disputes while the keys stay in `.env.saas`.

## Billing rules (unchanged)

Purchases are final: no money refunds. Credits stay until used. A failed job uses no credits. Prices exclude GST.
The refund and dispute webhooks exist only for refunds you issue by hand and for bank chargebacks. They take back the
credits that payment bought, and never more than the balance.
