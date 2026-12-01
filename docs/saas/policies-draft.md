# doomscroller policies: draft for the owner (2026-11-30)

Short, friendly versions of the four policy pages. Owner decisions: refunds only for failed jobs (automatic) and
billing mistakes; credits back on request for a finished clip that is not usable; plain, warm language with only what
is legally needed. Approved by the owner on 2026-11-30 and now the text of `saas/web/templates/legal/` (effective
30 November 2026); the templates take the operator, the support address and the free tier from config.

**Superseded on 2026-12-01 (owner):** no money refunds, ever (purchases are final; a failed or cancelled job uses no
credits; a billing mistake is corrected), and prices exclude GST. `saas/web/templates/legal/refunds.html` and
`terms.html` carry the new wording; the refund lines below are history.

---

## Refunds

**Failed jobs cost nothing.** If a job fails, or you cancel it before it finishes, its credits go straight back to
your balance. You don't have to ask.

**A clip came out wrong?** If a finished clip isn't usable (say the captions drift from the voice), email us the job
ID and we'll take a look. When it's on our side, we put the credits back.

**Purchases are final.** Credit packs never expire, so we don't refund unused credits. On a monthly plan, unused
credits roll over up to your plan's limit.

**Billing mistakes are always fixed.** Charged twice, or the wrong amount? Email us and we refund the difference in
full.

**Monthly plans** can be cancelled any time. You keep the month you paid for, and you won't be charged again.

**If a payment is reversed** through your bank, the credits it bought come off your balance.

**How to reach us:** email doomscroller.ops@proton.me from your account's address, with the payment reference from
your billing page. Refunds go back to the way you paid.

This doesn't affect any rights the law gives you where you live.

---

## Terms

These terms are between you and Sarthak Parulekar, who runs doomscroller from India. Using doomscroller means you
agree to them, along with the privacy and refund policies.

**Your account.** One account per person. You need to be old enough to sign a contract where you live. Keep your API
keys to yourself. While we're on a waitlist, joining is by invite.

**Your videos.** Only send videos you own or have the rights to edit and publish. Your videos and the clips made from
them stay yours; we only use them to make your clips. You publish each clip yourself, under the rules of the
platform you post to.

**Extras in your clips.** Clips can include stock footage, sound effects and GIFs from libraries like Pexels, Pixabay
and Giphy. Any credits they need are in the clip's description; keep them when you post.

**Fair use.** Don't use doomscroller for illegal content, content that sexualises minors, harassment or
impersonation; to get around a platform's copyright rules; to claim the free tier more than once; or to attack,
overload or copy the service.

**Credits and payment.** Each job shows its cost before it starts, and the price you pay is the one at checkout.
Credits for a failed or cancelled job come back automatically. Monthly plans renew until you cancel. Payments go
through Buy Me a Coffee.

**Free tier.** Your first 10 Shorts or 10 minutes of video are free, whichever comes first, once per person.

**AI picks.** Moments, titles, descriptions, hashtags and posting times are chosen by software, including AI. Give each
clip a look before you post it; what you publish is up to you.

**API and MCP.** They follow these terms and your key's rate limits. If we change an endpoint, we'll give reasonable
notice.

**Copyright.** If you think something made with doomscroller uses your work, email doomscroller.ops@proton.me with
what you own and where you saw it.

**Closing an account.** You can delete your account any time in Settings. We may close accounts that break the fair
use rules above.

**The fine print.** doomscroller is software and can make mistakes. Your consumer rights where you live always apply.
If something goes wrong, email us first; it's the fastest way to fix it.

---

## Privacy

doomscroller is run by Sarthak Parulekar in India. Questions about your data: doomscroller.ops@proton.me.

### What we collect

- **Waitlist:** your email, and if you tell us, what you make and your channel link; the referral code you came
  with and the page that sent you.
- **Your account:** your name, email and Google account ID.
- **Your videos:** the links and files you send, the logos and memes you upload, and everything we make from them
  (audio, transcript, clips, thumbnails, titles, descriptions, hashtags).
- **Payments:** the status, amount and reference of each payment. Your card details stay with Buy Me a Coffee.
- **Keeping it fair:** to keep the free tier one per person and stop bots, we look at signals like your IP address and
  browser, stored as one-way hashes, plus sign-in records.
- **Analytics, only if you press Accept:** pages viewed, clicks and scrolling (Google Analytics and Microsoft
  Clarity). Clarity hides everything typed into forms.

We don't sell your data or use it for ads.

### Who helps us run doomscroller

| Who | For | What they get |
|---|---|---|
| Cloudflare | Hosting, bot checks | IP address, browser signals, waitlist entries |
| Google | Sign-in; Analytics after you accept | Sign-in details; usage events |
| Microsoft Clarity | Heatmaps after you accept | Page recordings with form fields hidden |
| Buy Me a Coffee | Payments | What you enter at checkout |
| Deepgram, Sarvam AI, Groq | Speech to text, choosing moments, writing titles | Your video's audio, transcript and a few still frames |
| Pexels, Pixabay, Giphy | Stock footage and GIFs | Search words only, never your video |
| Proton Mail | Our mailbox | Your email address when we write to you |

Some of them are outside India, mostly in the US, so your data may be processed there.

### How long we keep it

- Waitlist entries: until you get your invite, or you ask us to remove them.
- Clips and uploads: 30 days after they're made.
- Your account: while it's open. Deleting it removes your details, uploads and clips right away. We keep payment
  records as tax law requires, and a one-way hash of your email so the free tier stays one per person.
- Analytics: up to 14 months (Google); Clarity follows Microsoft's own period.

### Your choices

You can see, export, correct or delete your data: most of it from Settings, the rest by email. You can change your
analytics choice any time with Cookie settings. doomscroller isn't for children.

If this policy changes in a way that matters, we'll update the date at the top and email account holders first.

---

## Cookies

We use a few small stores in your browser. Analytics cookies are only set after you press Accept.

| Name | Who | What it does | How long |
|---|---|---|---|
| sid | doomscroller | Keeps you signed in | 30 days |
| csrf | doomscroller | Protects your forms | 1 year |
| ds_consent | doomscroller | Remembers your analytics choice | Until you clear it |
| ds_ref | doomscroller | Remembers who referred you, for the waitlist | Until you clear it |
| ds_landing, ds_waitlist | doomscroller | Your first page this visit, and your waitlist result | Until you close the tab |
| _ga, _ga_* | Google Analytics, after Accept | Counts visits and clicks | Up to 2 years |
| _clck, _clsk, MUID and similar | Microsoft Clarity, after Accept | Groups page views for heatmaps | Up to 1 year |
| cf_clearance | Cloudflare, only after a bot check | Remembers you passed it | Set by Cloudflare |

No advertising cookies. Change your choice any time with **Cookie settings**, or clear cookies in your browser.
