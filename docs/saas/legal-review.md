# Legal pages: brief for the lawyer (2026-12-01)

**This is a draft for a qualified lawyer to review, not legal advice.** An AI coding agent drafted the clauses below on
2026-12-01, when the owner asked for them. They follow the owner's approved plain style (`docs/saas/policies-draft.md`,
2026-11-30), and none of the approved sentences were changed. Three rows were added to the approved processors table on
2026-12-01: GitHub, on the owner's decision, and Google Gemini and Brevo, because the live app now uses them. One
sentence was added to the approved waitlist bullet. All of these are listed below. They are not live yet. The site shows the approved pages
(effective 30 November 2026) until this branch is merged and deployed.

**Facts.** The operator is Sarthak Parulekar, an individual in India with no company. The service turns long videos
into Shorts. Users upload files or paste links, and sign in with Google only. Payments go through Buy Me a Coffee. AI
providers process transcripts and frames, and footage comes from stock libraries. India comes first. The operator's
name, country and email come from config (`scripts/deploy_site.ps1`), so the templates never hard-code them. The
pages are `saas/web/templates/legal/*.html`. Each drafted clause has a comment next to it:
`{# DRAFTED 2026-12-01, PENDING LAWYER REVIEW: ... #}`.

## Drafted clauses

| # | Page, place | What it says | Why | Please check |
|---|---|---|---|---|
| 1 | Terms, Your account | **No minimum age** (owner decision 2026-12-01). The "at least 18" line was removed. Only the approved "old enough to sign a contract where you live" remains | Owner decision | **Flag:** the DPDP Act (s.9) treats under-18s as children: processing their data needs verifiable parental consent, and tracking or behavioural monitoring of them is banned (Analytics and Clarity are behavioural). Google's Gemini API terms restrict services likely to be used by under-18s. On the owner's instruction, no age or parental-consent wording was added |
| 2 | Terms, Your videos | Licence to store, copy, edit and process videos and send them to the listed processors, only to run the service. It ends when the files are deleted | Lets us process user content lawfully | GitHub's render runners are now on the privacy list (#22). Are backups covered? |
| 3 | Terms, Credits and payment | **Prices include any taxes** (owner decision 2026-12-01). A new price applies only to later purchases, and plans get an email at least a month before renewing at a new price | Price clarity | GST registration, buyers abroad (OIDAR), and whether Buy Me a Coffee can keep a member's old price for that long |
| 4 | Terms, API and MCP | "Reasonable notice" means at least a month | Owner asked for a concrete period | **Owner:** the period |
| 5 | Terms, Copyright | What a notice must contain; removal within 36 hours; the user gets an email with a copy of the notice; counter-notice; 21 days for a court order; off-platform copies go to that platform | Copyright Act s.52(1)(c) and Copyright Rules 2013 r.75; IT Act s.79 safe harbour | Forwarding the complainant's details to the user; DMCA-style wording for US rights holders; Indian law has no formal counter-notice |
| 6 | Terms, Copyright | Other complaints go to the Grievance Officer. Non-consensual intimate or faked images come down within 24 hours | IT Rules 2021 r.3(2) | Does the full r.3(1)(b) list of banned content belong in Fair use (approved text, untouched), plus the yearly reminder under r.3(1)(c)? |
| 7 | Terms, Closing an account | We may suspend or close accounts for breaking the terms, for risk, or when the law requires it. The user gets an email with reasons and can reply | Owner decision; the admin panel can already mark users suspended or banned | Notice wording |
| 8 | Terms, Closing an account | **Unused credits are never refunded when an account closes** (owner decision 2026-12-01). That covers deletion, a ban for breaking the terms, any other closure, and a shutdown. The refund page says the same (#21) | Consumers need to know where their money goes | Consumer Protection Act 2019 s.2(46) (unfair contract terms). Would a no-refund rule on shutdown hold against consumers? |
| 9 | Terms, The fine print: As is | Warranty disclaimer; rights the law does not let us exclude still apply | Owner decision | |
| 10 | Terms, The fine print: Liability | No liability for indirect losses (income, data, followers, platform strikes). Otherwise the cap is what the user paid in the last 12 months. Fraud, deliberate harm and anything the law does not allow us to limit are carved out | Owner decision | Free users get a zero cap: should there be a floor? Is it enforceable against consumers? |
| 11 | Terms, The fine print: Your content | Indemnity: users cover our reasonable costs if what they upload or link to infringes someone's rights or breaks the law | Owner decision | Is it fair to consumers? |
| 12 | Terms, Law and courts (new, in the contents) | Laws of India. **Exclusive jurisdiction of the courts at Indore, Madhya Pradesh, India** (owner decision 2026-12-01). Consumers can still sue where they live if the law lets them | Owner decision; CPA 2019 s.34 lets consumers file where they live | Does the exclusive-jurisdiction clause hold against consumer commissions? No arbitration was chosen |
| 13 | Terms, Changes to these terms (new, in the contents) | Account holders get an email at least a month before a change. Changes the law requires, or security fixes, can come sooner. Users who disagree can delete their account first | Owner decision | **Owner:** the period. The page shows one date for both "Last updated" and "Effective" |
| 14 | Privacy, after "We don't sell" | Purposes: run the service, keep it fair and safe, keep the records the law asks for. Joining or signing up is consent; analytics need their own yes | Fills "legal basis" | DPDP s.6 and the DPDP Rules 2025 ask for a specific, itemised notice. GDPR bases apply if EU users are served |
| 15 | Privacy, Your choices | Age lines removed (owner decision 2026-12-01). Only the approved "isn't for children" remains | Owner decision | Same flag as #1 |
| 16 | Privacy, Your choices | Right to nominate someone after death or incapacity | DPDP s.14 | GDPR, UK GDPR and CCPA wording not drafted (India first) |
| 17 | Privacy, Grievance Officer (new, in the contents) | Sarthak Parulekar (from `SAAS_OPERATOR_NAME`), the support email; acknowledge within 24 hours, resolve within 15 days; covers data, refunds and content | IT Rules r.3(2)(a); DPDP s.8(10) (DPDP Rules: at most 90 days); E-Commerce Rules 2020 r.4(4) (48 hours / one month). 24 hours / 15 days meets all three | Must a postal address or phone number be shown? |
| 18 | Privacy, Grievance Officer | Escalation to the Data Protection Board (after our process, s.13(3)) and to the Grievance Appellate Committee (r.3A) | Users must be told | |
| 19 | Refunds, end | Refund complaints go to the Grievance Officer, then the National Consumer Helpline (1915) or a consumer commission | CPA 2019; E-Commerce Rules 2020 | EU/UK 14-day withdrawal right not drafted; it would need a consent step at checkout |
| 20 | Cookies, end | Rejecting analytics changes nothing else. Our own stores do not wait for a choice and are never used for ads | Matches `static/js/consent.js`: GA and Clarity load only after Accept | Under EU/UK ePrivacy, `ds_ref` and `ds_landing` may not count as strictly necessary |
| 21 | Refunds, after "Purchases are final" | When an account closes (deletion, a ban, or a shutdown), its unused credits go with it, with no refund. Links to the terms | Keeps refunds consistent with #8 (owner decision 2026-12-01) | Same as #8 |
| 22 | Privacy, processors table | GitHub: renders clips when a job runs on GitHub Actions, and gets the video, logos and memes only while the job renders | Owner decision 2026-12-01. Matches `render/gha/render.yml`, which removes the workspace after every run and uploads no artifacts | GitHub's terms forbid this use (`costs-and-pricing.md` §9.1). GitHub's own data terms |
| 23 | Privacy, processors table | Google Gemini: choosing moments and writing titles. It gets the transcript and a few still frames, only when Groq's models are at their limits or unavailable | A fact since 2026-12-01: the live AI chain falls back to Gemini after Groq (`CLIP_AI_API_MODELS` / `CLIP_AI_API_VISION_MODELS`, `GEMINI_API_KEY`). `app/clipper/ai.py` moves on when a route hits a limit and also when it is down, hence "or unavailable" | Which Gemini tier is in use. Under the free tier's terms, Google may have humans review inputs and use them to improve its products, and the free tier may not serve the EEA or UK. Google's terms also restrict services likely to be used by under-18s, which matters because the pages set no minimum age (#1) |
| 24 | Privacy, processors table | Brevo: sends invite emails and account notices, and gets the user's email address (and the invite link) | A fact since 2026-12-01: app mail goes through Brevo's SMTP relay (`smtp-relay.brevo.com`, `SAAS_SMTP_*`). Once SMTP is set, `saas/auth/policy.mail_allowed` also lets two-factor notices and waitlist confirmations out, hence "and account notices" | Brevo's data processing terms, and where it stores data |
| 25 | Privacy, What we collect: Waitlist | Joining with Google keeps only the email address Google confirms, not the name | A fact since 2026-12-01: the join-with-Google flow (`saas.waitlist.service.join_verified`, branch `team/google-waitlist` at `e5f17c0`) stores only the verified email from Google's claims | Not yet on this branch's base; check it is merged before this ships |

The DPDP Act's duties apply from 13 May 2027. The clauses above already follow it.

## Left open (the `LAWYER REVIEW` comments are still in the pages)

- **Terms, intro:** the operator's legal name. It comes from `SAAS_OPERATOR_NAME` ("Sarthak Parulekar" in
  `deploy_site.ps1`). Is an individual's name enough?
- **Privacy, intro:** postal address of the controller; a DPO or EU/UK representative.
- **Privacy, Keeping it fair:** do the hashed IP and browser signals need consent?
- **Privacy, processors table.** GitHub (#22), Google Gemini (#23) and Brevo (#24) are now listed. The table still does not
  show `saas/publish`, which can post to YouTube and TikTok using the user's OAuth tokens. If that is switched on,
  both pages need it. Still to confirm for every provider: its data processing terms, and whether it trains on
  customer data.
- **Privacy, transfers:** safeguards. DPDP s.16 allows transfers except to countries the government restricts; GDPR
  would need SCCs.
- **Layout:** the effective date, and a review of every page.
- **Not on the pages at all:** a breach-notice promise (DPDP Rules 2025), and labelling of any AI-generated imagery.

## Owner decisions

Made on 2026-12-01 and applied to the pages:

1. Courts: the courts at Indore, Madhya Pradesh, India have exclusive jurisdiction. The consumer carve-out stays (#12).
2. No minimum age on the pages, and no parental-consent wording. The lawyer should weigh the DPDP and Gemini flag
   (#1).
3. Unused credits are never refunded when an account closes, for any reason, including a shutdown. A ban is a ban
   (#8, #21).
4. Prices include any taxes (#3).
5. GitHub is listed as a processor for jobs rendered on GitHub Actions (#22).

Done on 2026-12-01 because of facts about the live app, not decisions:

- Google Gemini is listed, because the live AI chain falls back to it after Groq (#23).
- Brevo is listed, because app emails go through its SMTP relay (#24).
- The waitlist bullet says that joining with Google keeps only the email address (#25).

Still open:

1. The one-month notice periods: terms changes, plan prices, API changes.
2. A floor for the liability cap, so free users are not capped at zero.
3. Whether to show a postal address.
4. Whether GitHub Actions rendering continues.

## Before this ships

- Set `SAAS_LEGAL_EFFECTIVE_DATE` in `scripts/deploy_site.ps1`. The privacy page promises to email account holders
  before changes that matter, and clause #13 promises a month.
- There is no admin button for takedowns. Removing a clip means running `saas.jobs.service.delete_clip` by hand, so
  meeting the 36-hour and 24-hour clocks depends on someone watching the support inbox.
