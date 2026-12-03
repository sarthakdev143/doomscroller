# Dodo Payments (buyers outside India, USD)

Dodo Payments takes payments from every buyer who isn't charged in rupees. Rupees stay with
`SAAS_PAYMENT_PROVIDER_INR` (Razorpay, docs/saas/razorpay.md). Dodo is the **merchant of record**: it sells to the
buyer, adds and remits sales tax / VAT / GST for their country, handles chargebacks with the card networks, and pays
you out. It accepts an Indian individual seller (PAN + KYC, no company).

The code: `saas/billing/providers.py` (`DodoProvider`, `verify_standard_webhook`), `saas/billing/webhooks.py`
(`/webhooks/dodo`), `saas/billing/dodo_sync.py` (checks with Dodo when the webhook is late) and
`scripts/saas_manage.py` (`dodo-map`, `dodo-products`).

## What happens

- **Checkout** (`POST /checkouts`): a Dodo-hosted page for the product mapped to the price, our payment id in
  `metadata`. Our prices exclude tax; Dodo adds the buyer's tax on top. Discount codes and the currency switch are off
  on Dodo's page, and our percent-off codes are refused for Dodo buyers (credit codes still work), because the
  webhook must report exactly our price.
- **Plans** are Dodo subscriptions (monthly / yearly, renewing until cancelled), or with `SAAS_PLAN_BILLING=pass` a
  one-off 30-day pass, the same as Razorpay's pass mode (docs/saas/razorpay.md, "Plans").
- **Webhook** `/webhooks/dodo`: the Standard Webhooks signature (`webhook-id`, `webhook-timestamp`,
  `webhook-signature`) is checked, events older than 5 minutes are refused, and each `webhook-id` is processed once.
  The amount before tax (`total_amount - tax`) must equal our price, or nothing is credited and the payment is flagged.
- **Before the webhook**: when the buyer lands back on `/billing/return`, and every 5 minutes for 7 days while the app
  runs, the app asks Dodo about open checkouts (`GET /checkouts/{id}`, `GET /payments/{id}`). Webhook and check, in
  either order, credit once.
- **Before keys are set**, a USD buyer's checkout answers "Payments for your country open soon."

## Settings (`.env.saas`)

| Setting | Value |
|---|---|
| `SAAS_DODO_API_KEY` | Dashboard > Developer > API Keys > Create New Key: `dodo_test_...` in test mode, `dodo_live_...` in live mode. Give it Write on Products, Payments and Subscriptions (checkouts are payments). |
| `SAAS_DODO_WEBHOOK_SECRET` | `whsec_...`, on the webhook endpoint's Overview tab (below) |
| `SAAS_DODO_ENV` | `test` (`test.dodopayments.com`) or `live` (`live.dodopayments.com`); must match the key |
| `SAAS_PAYMENT_PROVIDER_DEFAULT` | `dodo` |
| `SAAS_PLAN_BILLING` | `subscription` (default) or `pass` |

Never paste these into chat, a commit or a screenshot. `.env.saas` is the only place for them.

## Webhook

Dashboard > Developer > Webhooks > Add endpoint:
- **URL:** `https://doomscroller-app.pages.dev/webhooks/dodo` (your `SAAS_PUBLIC_URL` + `/webhooks/dodo`). The app
  origin's edge sends it to the laptop with the raw body and the three `webhook-*` headers unchanged
  (`edge-app/test/pages.test.mjs`). Nothing to deploy.
- **Events:** `payment.succeeded`, `subscription.renewed`, `subscription.on_hold`, `subscription.cancelled`,
  `subscription.expired`, `subscription.failed`, `refund.succeeded`, `dispute.opened`, `dispute.lost`. (Selecting
  none sends everything; unknown events are recorded and ignored, but pick these.)
- Copy the endpoint's signing secret into `SAAS_DODO_WEBHOOK_SECRET`.

**When the laptop is off**, Dodo retries 8 times over about a day and a half, then gives up. Packs and passes are
safe anyway (the return page and the 5-minute check). Subscription renewals arrive by webhook only: after a long
outage, open the endpoint > More actions > **Recover failed messages**.

## Go live (test mode first)

1. **Sign up** at dodopayments.com as an **individual**: PAN, Aadhaar / ID and bank KYC. Describe the product as a
   SaaS tool (video clipping, credits and subscriptions). While signing up, **check the payout method and the fee to
   an Indian bank account** (payout currency, FX margin, per-payout fee, payout threshold) and the per-transaction
   fee, and note them in docs/saas/costs-and-pricing.md. Keep **Adaptive Currency off** for now: a buyer charged in
   another currency won't match our USD price and is flagged instead of credited.
2. **Test keys.** In test mode, create an API key and the webhook above. Put the key, the secret,
   `SAAS_DODO_ENV=test` and `SAAS_PAYMENT_PROVIDER_DEFAULT=dodo` in `.env.saas`.
3. **Products.** Dry run, then create (one product per USD price, tax category SaaS, tax-exclusive):
   ```powershell
   .venv-saas\Scripts\python.exe scripts\saas_manage.py dodo-products                 # what is mapped
   .venv-saas\Scripts\python.exe scripts\saas_manage.py dodo-products --create        # dry run
   .venv-saas\Scripts\python.exe scripts\saas_manage.py dodo-products --create --yes  # create and map
   ```
   A product you made yourself: `saas_manage.py dodo-map pack pack-m --product-id pdt_XXXX` (`plan creator
   --interval year` for a plan; `--currency USD --tier default` are the defaults). Its price must equal ours.
4. **Restart** the app: `powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 restart`. The
   log says `checking open Dodo payments every 5 minutes`.
5. **Test buys** from outside India (or a VPN), with a test card from Dodo's docs ("Testing Process"):
   - Buy a pack: the minutes appear when you land back on `/app/billing`; the receipt shows the tax on top.
   - Buy a plan: the monthly minutes arrive and the billing page shows the plan. Cancel it on the billing page: it
     runs to the end of the period.
   - Developer > Webhooks > Logs: deliveries are green (200).
   - Stop the app, buy another pack, start the app, open `/app/billing`: the minutes still arrive.
6. **Live.** Switch the dashboard to Live mode, create a live key and the webhook again (new secret), set
   `SAAS_DODO_ENV=live`, replace both values in `.env.saas`, and run `dodo-products --create --yes` again: mappings
   remember their mode (`dodo_mode`), so test-mode products count as missing and live ones replace them. Restart.

**Roll back:** set `SAAS_PAYMENT_PROVIDER_DEFAULT` back (`bmc`) and restart. Payments already made stay credited;
Dodo webhooks keep working for refunds and disputes while the keys stay set.

## Billing rules (unchanged)

Purchases are final: you never refund. Credits stay until used. A failed job uses no credits. Prices exclude tax.
`refund.succeeded` and `dispute.*` only follow what Dodo does (its own refunds as merchant of record, and bank
chargebacks): they take back the credits that payment bought, never more than the balance, and a chargeback or a
shortfall puts a billing hold on the account (CONTRACT.md).
