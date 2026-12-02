# Platform approvals: YouTube, Instagram, TikTok

What the owner does, in order, to switch on one-click posting (`saas/publish/`, docs/saas/CONTRACT.md "Publishing")
for customers: what each platform requires, where the site already meets it, where to click, what to paste, which URL
to give, what each demo video must show, and how long each review takes. Researched 2026-11-30 and checked again on
2026-12-02 against the platforms' own pages (links inline). Posting stays off (`SAAS_PUBLISH_<PLATFORM>=off`) until
you switch it.

## At a glance

| | YouTube Shorts | Instagram Reels | TikTok |
|---|---|---|---|
| Review | Google brand verification + sensitive-scope verification | Meta Business Verification + App Review (Advanced Access) | TikTok app review, then a Content Posting audit |
| Before approval | Up to 100 users for the project's lifetime, behind Google's "unverified app" screen; uploads may be public | Only accounts with a role on the app | Sandbox; after app review, Direct Posts are private (`SELF_ONLY`) until the audit |
| Typical time | Branding minutes to 2-3 business days; scopes up to 10 days | Business Verification days to weeks; App Review about a week | Days to two weeks; audit weeks |
| Cost | ₹0 | ₹0 | ₹0 |
| Approved today? | **Not yet**: homepage on `*.pages.dev` may fail Google's domain check (try it free first) | **No**: needs a registered business for Business Verification | **No**: the portal is unreachable from India |
| Cheapest path | Try `pages.dev` once; if refused, a domain at cost (about US$10 a year) | A free Udyam (MSME) registration | A collaborator outside India who registers the app |
| Daily limit | 100 `videos.insert` a day for the whole project | 100 API-published posts per account per 24 h | About 15 posts per creator a day |

## What the site now does for the reviews (2026-12-02)

| Requirement | Who asks | Where it is met |
|---|---|---|
| Privacy policy says the app uses YouTube API Services, links the Google Privacy Policy and Google's security settings, explains what is collected, used and shared, and how to complain | YouTube developer policies III.A.2 ([policies](https://developers.google.com/youtube/terms/developer-policies)) | `/privacy#connected` ("Posting to your accounts"), the processors table, retention, the Grievance Officer section |
| Limited Use statement | Google API Services User Data Policy ([policy](https://developers.google.com/terms/api-services-user-data-policy)) | `/privacy#connected`, second paragraph |
| Terms link the YouTube Terms of Service and say users agree to be bound by them | YouTube developer policies III.A.1 | `/terms#posting` ("Posting for you"); the posting screen also links them (`app-publish.js`) |
| Users agree to the privacy policy before using the app | YouTube III.A.2 | the sign-up page's line "By continuing you agree to the terms and the privacy policy" |
| Homepage describes the app and why it asks for user data | Google ([App Homepage](https://support.google.com/cloud/answer/13807376)) | the home page's FAQ "What does it do with my Google account?"; it names YouTube posting once `SAAS_PUBLISH_YOUTUBE` is not `off` when the site is exported |
| Data of a user whose access was revoked deleted within 30 days | YouTube III.E.4 | `saas/publish/runner.py`: each token tried every 7 days, a broken connection forgotten 21 days later (was 25 + 30, which could take 55 days) |
| Privacy policy tells users how to request deletion; a deletion callback or instructions URL | Meta ([data deletion](https://developers.facebook.com/docs/development/create-an-app/app-dashboard/data-deletion-callback/)) | `/privacy#delete-connected`; callback `POST /webhooks/instagram/data-deletion` |
| The deletion status link gives "a human-readable explanation of the status" | Meta, same page | `GET /webhooks/instagram/deletion/{code}` is now a page (it was JSON) |
| Deauthorize callback | Meta | `POST /webhooks/instagram/deauthorize` |
| Revoked access forgotten | TikTok | `POST /webhooks/tiktok` (`authorization.removed`) |
| Cookie disclosure | YouTube III.A.2.g | `/cookies` lists `pub_state` |

The privacy policy names Google, YouTube, Instagram and TikTok in that one section, against the owner's "categories,
not vendors" rule, because YouTube's policy requires the YouTube and Google wording verbatim and a person connects
those platforms by name. The processors table keeps categories ("The platforms you connect").

---

## 0. Before any platform

1. **The domain question.** Each platform registers your homepage, privacy and terms URLs and the redirect URIs;
   changing them later means re-verifying. Today:
   - the homepage, `/privacy` and `/terms` are on **https://doomscroller-studio.pages.dev**;
   - the redirect URIs and Meta's callbacks are on **https://doomscroller-app.pages.dev** (`SAAS_PUBLIC_URL`).
   - `pages.dev` is a public suffix, so each `*.pages.dev` name is its own domain. Google's help still says the
     homepage and privacy policy "should not be hosted on a third-party platform where you can't verify that you own
     your subdomain" ([answer/13807376](https://support.google.com/cloud/answer/13807376)), and Search Console's
     **Domain** property needs a DNS record you can't add on `pages.dev`. A **URL-prefix** property (an HTML file or a
     meta tag) can be verified; whether Google's brand check accepts it is the open question. Developers on
     `pages.dev`, `vercel.app` and `web.app` reported "the homepage is not registered to you" (Google developer forum,
     Feb to Oct 2026).
   - **Cheapest path:** try YouTube step 3 on `pages.dev` first (its automated check takes minutes). Only if it is
     refused, buy a domain at cost on Cloudflare Registrar (about US$10 a year) and add it to both Pages projects
     (custom domains are free: [limits](https://developers.cloudflare.com/pages/platform/limits/)); then set
     `SAAS_PUBLIC_URL`, `SAAS_SITE_URL`, `edge-app/app-origin.json` (go-live.md) and Google sign-in's redirect URI.
   - Meta and TikTok accept `pages.dev` URLs. On `pages.dev`, TikTok's URL-prefix check works with a `.txt`
     signature file (Pages redirects `.html`).
2. **Deploy the site from this branch** so the policy sections above are live, and check `facebookexternalhit` (Meta's
   crawler) gets a 200 from `/privacy/` (no Cloudflare challenge).
3. **A reviewer account.** Sign-in is Google-only and invite-only: make a Gmail for reviewers with no 2-step prompt,
   `saas_manage.py invite <email>`, `saas_manage.py grant` it credits, and leave two finished jobs in it.
4. **Keep the laptop online through every review.** Reviewers test live, and Instagram fetches each video from a
   signed `/files/` link while it processes.
5. **Turn a platform on for yourself only** in `.env.saas`, restart `saas_serve.py`, then record:

   ```
   SAAS_PUBLISH_<PLATFORM>=beta
   SAAS_PUBLISH_BETA_EMAILS=<your address>,<reviewer gmail>
   ```

   Re-export the site with `SAAS_PUBLISH_YOUTUBE=beta` set before Google's review, so the home page's answer names
   YouTube posting. Set `on` only after approval.

---

## 1. YouTube Shorts

A vertical video of 3 minutes or less is a Short; the API needs no Shorts flag
([answer/15424877](https://support.google.com/youtube/answer/15424877)).

**Facts that changed in 2026** (from Google's own pages):
- Quota: "a default quota allocation of 100 search.list calls, 100 videos.insert calls, and 10,000 units per day";
  each `videos.insert` costs 1 ([quota costs](https://developers.google.com/youtube/v3/determine_quota_cost)).
- 2 November 2026: "Videos uploaded through the videos.insert method from unverified API projects are no longer
  restricted to private viewing mode"; a missing `privacyStatus` now means public
  ([revision history](https://developers.google.com/youtube/data/revision_history)). The code always sends it.
- "you don't need an audit to upload public or unlisted videos within your default quota"
  ([audits](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits)).

### Steps

1. **A Google Cloud project of its own**, not the sign-in project: the unverified-user cap of 100 "applies over the
   entire lifetime of the project, and it cannot be reset" ([FAQ](https://support.google.com/cloud/answer/13463817)).
   Create it, then **APIs & Services > Library > YouTube Data API v3 > Enable**.
2. **Google Auth Platform** ([console](https://console.cloud.google.com/auth/overview)) > **Branding**:
   - User type External; publishing status **In production** (Testing tokens die after 7 days).
   - App name `doomscroller` (no "YouTube"); a 120×120 logo; support email.
   - App homepage `https://doomscroller-studio.pages.dev/`; privacy policy
     `https://doomscroller-studio.pages.dev/privacy/`; terms `https://doomscroller-studio.pages.dev/terms/`.
   - Authorized domains: `doomscroller-studio.pages.dev` and `doomscroller-app.pages.dev` (the redirect URI's).
   - **Clients > Create client > Web application**; redirect URI
     `https://doomscroller-app.pages.dev/auth/connect/youtube/callback`.
   - **Data Access > Add scopes**: `https://www.googleapis.com/auth/youtube.upload` and
     `https://www.googleapis.com/auth/youtube.readonly`; both should list as sensitive.
3. **Verify the domains** in [Search Console](https://search.google.com/search-console), signed in as a project
   Owner: add each `https://...pages.dev/` as a **URL prefix** property and verify with the HTML tag (both Pages
   projects serve the files you deploy). Then **Branding > Verify branding**. The automated check "typically takes a
   few minutes"; a manual one "usually takes 2-3 business days"
   ([brand verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/brand-verification)).
   If it says the homepage isn't yours: buy the domain (section 0) and repeat steps 2-3 on it.
4. **Credentials** in `.env.saas`: `SAAS_PUBLISH_YOUTUBE_CLIENT_ID=...`, `SAAS_PUBLISH_YOUTUBE_CLIENT_SECRET=...`,
   `SAAS_PUBLISH_YOUTUBE=beta`. Connect your own channel and post one Short.
5. **Record the demo video** (below) and upload it to YouTube as **Unlisted**.
6. **Verification Center > Submit for verification**: paste the texts below and the video link. Sensitive-scope
   verification "can take up to 10 days"
   ([sensitive scopes](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)).
   No security assessment: it applies to restricted scopes, and these are sensitive.
7. **After approval:** `SAAS_PUBLISH_YOUTUBE=on`, re-export the site.
8. **Only when 100 uploads a day for all customers is not enough:** the
   [YouTube API Services audit and quota form](https://support.google.com/youtube/contact/yt_api_form) (individuals
   may apply), then raise `SAAS_PUBLISH_YOUTUBE_DAILY_UPLOADS`. Google asks for screenshots, an end-to-end screencast
   with the address bar visible, a demo login, the privacy policy's YouTube sections and a daily estimate; it gives no
   timeline.

### Paste: app description

> doomscroller turns a creator's own long videos (talks, podcasts, streams) into finished vertical Shorts with
> captions. When the creator chooses to, it posts a finished Short to the YouTube channel they connected, now or at a
> time they pick.

### Paste: `https://www.googleapis.com/auth/youtube.upload`

> Used to upload one finished Short to the creator's channel when they press Post or Schedule on it in doomscroller
> (videos.insert, resumable upload). The posting screen shows the connected channel and lets them set the title (up to
> 100 characters), the description, who can see it (public, unlisted or private, none preselected), whether it is
> made for kids, altered or synthetic content and paid promotion. A post for later is uploaded as private with
> status.publishAt. We never upload anything the creator didn't choose, and we don't read, change or delete their
> other videos. No narrower scope can upload a video.

### Paste: `https://www.googleapis.com/auth/youtube.readonly`

> Used for one call, channels.list?part=snippet&mine=true, when the creator connects and before each upload. It shows
> them which channel their Shorts will go to (name and picture) and checks that the token still belongs to that
> channel, so a clip can never land on the wrong one. channels.list doesn't accept youtube.upload alone. We don't read
> videos, analytics, comments or subscribers.

### Demo video (English, about 3 minutes, unlisted on YouTube)

Google wants the full consent flow in English, the app name on the consent screen, the `client_id` in the address
bar, and each scope in use
([sensitive scopes](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification)).

1. **0:00** The homepage: open the FAQ "What does it do with my Google account?", then the footer's privacy policy
   (scroll to "Posting to your accounts") and terms ("Posting for you").
2. **0:25** Sign in with Google.
3. **0:35** Settings > Connected accounts > **Connect YouTube**.
4. **0:45** Google's consent screen: language **English**; zoom into the address bar (`client_id=...`); the app name
   and **both scopes**; pick the channel; Allow.
5. **1:10** Back in the app: the channel's name and picture.
6. **1:20** A finished job > a clip > **What to post** > **YouTube Shorts**: "Posting as <channel>", edit the title and
   description, **Who can see it** with nothing chosen, choose Public, **made for kids** No, the synthetic-content and
   paid-promotion switches, tick the Community Guidelines box.
7. **1:50** **Post now**: Uploading, then Posted; **Open** plays the Short on YouTube.
8. **2:15** Another clip: Public, **Later**, tomorrow 19:00, **Schedule**; YouTube Studio shows it Scheduled.
9. **2:40** Settings > **Disconnect**; then [Google's permissions page](https://security.google.com/settings/security/permissions)
   no longer lists doomscroller.

### What the code already does for YouTube's policies

From the [developer policies](https://developers.google.com/youtube/terms/developer-policies) and
[required minimum functionality](https://developers.google.com/youtube/terms/required-minimum-functionality):
- The person sets every post: channel shown, privacy with no default, title and description editable, made-for-kids,
  synthetic-content and paid-promotion always sent, a Community Guidelines confirmation on every post.
- No silent edits: titles over 100 characters and descriptions over 5,000 bytes are refused, never cut.
- Disconnect revokes at Google and deletes the tokens, name, picture and the ids of what was posted at once (the
  account id is kept only as a hash).
- Account details refreshed at least every 7 days; a connection that can't refresh is forgotten 21 days later.
- Never posted twice: an interrupted upload asks the saved session what it holds before sending again.
- One project for the SaaS: "Don't create multiple Google Cloud projects for the same API service or use case in an
  attempt to deceptively acquire an API quota" ([guide](https://developers.google.com/youtube/terms/developer-policies-guide)).
  The owner's own growth loop (one project per channel, CLAUDE.md) is worth re-reading against that sentence.

---

## 2. Instagram Reels

The code uses the **Instagram API with Instagram Login** (`graph.instagram.com`): customers need an Instagram
professional account (Creator or Business), no Facebook Page. Scopes `instagram_business_basic` and
`instagram_business_content_publish` (App Review lists the second as `instagram_business_content_publishing`).

Why it can't be approved today: "Apps that request advanced access for permissions ... must be connected to a Business
that has completed Business Verification" ([Business Verification](https://developers.facebook.com/documentation/development/release/business-verification)),
and Advanced Access is what lets anyone without a role on the app connect
([access levels](https://developers.facebook.com/docs/graph-api/overview/access-levels)). Business Verification needs
documents for a business; an individual has none. Until then, testers you add under App roles can use it.

**Cheapest path: a free Udyam registration** ([udyamregistration.gov.in](https://udyamregistration.gov.in/), "totally
free", Aadhaar and PAN) as a sole proprietor; integrators report Meta accepts Udyam, GST, Shop & Establishment or a
business PAN when the legal name and address match exactly. Meta's own Indian document list is in its
[Business Help Center](https://www.facebook.com/business/help/1095661473946872). Put the same legal name on the site
(`SAAS_OPERATOR_NAME`, shown in the footer and the policies).

### Steps

1. **Udyam registration** (above); then [Meta Business Suite](https://business.facebook.com/) > create a business
   portfolio > **Settings > Business info > Start verification**, and upload the Udyam certificate. Expect days; a
   resubmission is common.
2. **Create the app** at [developers.facebook.com/apps](https://developers.facebook.com/apps): type Business, use case
   "Manage messaging and content on Instagram", connected to the portfolio; then **Instagram > API setup with
   Instagram login**. One app uses Instagram Login or Facebook Login, never both.
3. **Business login settings** (in API setup with Instagram login):
   - OAuth redirect URI: `https://doomscroller-app.pages.dev/auth/connect/instagram/callback`
   - Deauthorize callback URL: `https://doomscroller-app.pages.dev/webhooks/instagram/deauthorize`
   - Data deletion request URL: `https://doomscroller-app.pages.dev/webhooks/instagram/data-deletion`
4. **App settings > Basic**: a 1024×1024 icon without Meta marks; Privacy Policy URL
   `https://doomscroller-studio.pages.dev/privacy/`; Terms of Service URL `https://doomscroller-studio.pages.dev/terms/`;
   User data deletion: the callback above (Meta accepts "either a data deletion callback instruction URL or a callback
   URL"; the instructions are also at `https://doomscroller-studio.pages.dev/privacy/#delete-connected`); category;
   contact email; App Purpose **Clients**. Then **Settings > Basic > Verification**: connect the verified business.
5. **Credentials** in `.env.saas`: `SAAS_PUBLISH_INSTAGRAM_APP_ID=...`, `SAAS_PUBLISH_INSTAGRAM_APP_SECRET=...` (the
   Instagram app id and secret), `SAAS_PUBLISH_INSTAGRAM=beta`.
6. **App roles > Instagram testers**: add your own public professional account, accept the invite in Instagram, connect
   it and post a Reel. Meta wants "at least 1 successful API call" per permission before you can submit; calls take up
   to two days to show.
7. **Submit**: Instagram > API setup with Instagram login > **Complete app review** > Continue to app review > Edit
   ([how](https://developers.facebook.com/docs/instagram-platform/app-review/)). Fill in the app settings, the
   verification details (the reviewer instructions below), and per permission the text and screencast below. Meta
   says it "typically takes us less than one week" but the whole process "may take up to several weeks".
8. **After approval:** switch the app to **Live**, `SAAS_PUBLISH_INSTAGRAM=on`. Every year Meta asks for **Data Use
   Checkup**; answer it or the access lapses.

### Paste: `instagram_business_basic`

> doomscroller makes vertical clips from a creator's own long videos and lets them post a clip as a Reel to their
> Instagram professional account. We use instagram_business_basic right after the creator connects, and before each
> post, to read the account's user ID, username, name and profile picture (GET /me). The posting screen then shows
> exactly which account the Reel will go to, and we check the token still belongs to that account. We don't read
> media, comments, insights or messages.

### Paste: `instagram_business_content_publish`

> When the creator presses Post or Schedule on a finished clip, doomscroller creates a REELS container with the
> caption and hashtags they wrote on our posting screen and a short-lived link to that clip's MP4. We poll the
> container's status_code until it is FINISHED, then call media_publish once, and show the Reel's link to the
> creator. Nothing is posted unless the creator chose the clip, the account, the caption and the time.

### Screencasts (one per permission; English UI; captions on screen)

- **basic:** logged out of both; doomscroller sign-in with Google; Settings > **Connect Instagram**; Instagram login
  and the permission screen with both permissions > Allow; Connected accounts shows the username; caption on screen
  "username and ID read with instagram_business_basic".
- **content_publish:** a finished job > a clip > **What to post** > **Instagram Reels**; edit the caption, add
  hashtags; **Post now**: "Instagram is fetching and processing the Reel", then Posted; **Open** shows the Reel.

### Paste: reviewer instructions

> 1. Open https://doomscroller-app.pages.dev/signup?invite=<reviewer invite code> and choose "Continue with Google".
>    Sign in as <reviewer gmail> / <password> (a test account made for review).
> 2. Settings > Connected accounts > Connect Instagram, and log in with your Instagram professional test account.
> 3. Dashboard > the finished job "Review sample" > clip 1 > "What to post" > "Instagram Reels". Edit the caption and
>    press "Post now". The status turns to "Posted" with an "Open" link, usually within a minute.
> 4. Settings > Connected accounts > Disconnect removes our access and deletes the token.

### Facts from the content-publishing guide

"Instagram accounts are limited to 100 API-published posts within a 24-hour moving period"; the video must be on "a
publicly accessible server" (our signed `/files/` link); `upload_type=resumable` is "Only for apps that have
implemented Facebook Login for Business", so the default `SAAS_PUBLISH_INSTAGRAM_UPLOAD=url` is the right one
([content publishing](https://developers.facebook.com/docs/instagram-platform/content-publishing/)).

---

## 3. TikTok

Why it can't be approved today: **TikTok's developer portal and its login are blocked from India.**
`developers.tiktok.com` answered 503 from the owner's network on 2026-11-30 and again from this machine on
2026-12-02, so this section could not be re-read against TikTok's pages; it is the 2026-11-30 research. TikTok is
also unavailable to customers in India: this platform is for customers abroad. Routing around a government block
with a VPN carries legal and terms risk; this guide doesn't recommend it.

**Cheapest path:** a collaborator outside India, as a member of the TikTok developer organisation, registers and
records from there. Before the audit, Direct Posts go out as `SELF_ONLY` (private) to private accounts only, and the
UI says so (`SAAS_PUBLISH_TIKTOK_AUDITED=false`); inbox uploads (`video.upload`) work for real users once the app is
live.

### Steps (from a network outside India)

1. **Sign up** at [developers.tiktok.com/signup](https://developers.tiktok.com/signup) (an organisation is just a
   name).
2. **Connect an app**: 1024×1024 icon, name `doomscroller`, a category, the description below, platform Web, website
   `https://doomscroller-studio.pages.dev/`. TikTok's rule: the website "cannot be a landing page or login page", and
   Terms and Privacy links must be visible without opening a menu (the footer has both).
3. **Products:** Login Kit with redirect URI `https://doomscroller-app.pages.dev/auth/connect/tiktok/callback`;
   Content Posting API with **Direct Post** on; scopes `user.info.basic`, `video.publish`, `video.upload`; webhook URL
   `https://doomscroller-app.pages.dev/webhooks/tiktok`.
4. **URL properties:** verify `https://doomscroller-studio.pages.dev/` (Terms and Privacy live there) with the `.txt`
   signature file. Only with `SAAS_PUBLISH_TIKTOK_SOURCE=url`, also verify `https://doomscroller-app.pages.dev/files/`.
5. **Sandbox:** add your own TikTok accounts as target users; make one private.
6. **Credentials** in `.env.saas`: `SAAS_PUBLISH_TIKTOK_CLIENT_KEY=...`, `SAAS_PUBLISH_TIKTOK_CLIENT_SECRET=...`,
   `SAAS_PUBLISH_TIKTOK=beta`. Record the demo on the registered site.
7. **Submit app review**: "several days to two weeks".
8. **Apply for the Content Posting audit** with the answers below (weeks; TikTok gives no timeline).
9. **After the audit:** `SAAS_PUBLISH_TIKTOK_AUDITED=true`, `SAAS_PUBLISH_TIKTOK=on`.

### Paste: description and scopes

> doomscroller turns a creator's own long videos (talks, podcasts, streams) into finished vertical clips with
> captions. From a clip's page, the creator connects their TikTok account and posts the clip from our posting screen,
> or sends it to their TikTok inbox to finish in the TikTok app.

- `user.info.basic`: "Shows which TikTok account is connected (display name and avatar), keyed by open_id, so the
  creator always sees where a clip will go."
- `video.publish`: "Our posting screen follows the Content Sharing Guidelines: creator_info is fetched each time it
  opens and the nickname shown; videos longer than max_video_post_duration_sec are stopped; the privacy dropdown lists
  only privacy_level_options with no default; Comment, Duet and Stitch are off until turned on and greyed out where
  the creator disabled them; the commercial content disclosure offers Your brand and Branded content, and Branded
  content can't be private; the music usage declaration sits above Post; nothing is sent until the creator presses
  Post; afterwards we poll the status and say it may take a few minutes to appear."
- `video.upload`: "Sends a clip to the creator's TikTok inbox when they choose 'Send to my TikTok inbox', and for posts
  made through our API. They finish in the TikTok app."

### Demo video (a file up to 50 MB, sandbox, on the registered site)

1. The website and what doomscroller does.
2. Sign in > Settings > **Connect TikTok** > TikTok's consent screen with every scope > back, with the display name.
3. A finished clip > **What to post** > **TikTok**: the preview playing (no watermark), the caption edited, "Posting to
   <nickname>", **Who can see it** opened with nothing chosen, Comment on and Duet/Stitch greyed for a private account,
   the commercial-content switch (ticking Branded content disables "Only me"), the declaration line.
4. **Post now** > "It can take a few minutes to appear" > Posted > the private video on the profile.
5. **Send to my TikTok inbox** on another clip > the inbox notification > finishing there.
6. Settings > **Disconnect**.

### Paste: Content Posting audit answers

- **Product.** Creators upload or link their own long videos and get finished vertical clips; they post a clip to
  their own TikTok from our posting screen (Direct Post) or send it to their inbox (Upload).
- **Content source.** The creator's own videos, which our terms require them to own or have the rights to. Free-tier
  clips carry our watermark and are refused for TikTok; paid clips carry no branding.
- **Expected usage.** Real numbers, for example "up to 50 creators a day posting about 2 videos each in the first
  three months".
- **File transfer.** FILE_UPLOAD at the moment the creator posts (no public file host); PULL_FROM_URL from a verified
  prefix if you prefer (`SAAS_PUBLISH_TIKTOK_SOURCE=url`).
- **Don't** describe it as copying content from other platforms, or as a tool for accounts you manage yourself: TikTok
  rejects both.

---

## What could not be satisfied, and why

- **Google's "verified domain you own"** can't be guaranteed on `*.pages.dev`: a Domain property needs DNS on
  `pages.dev`. Try URL-prefix verification first; the fallback costs about US$10 a year.
- **Meta Business Verification** needs a registered business: a free Udyam registration, which only the owner can do.
- **TikTok** can't be registered, verified or recorded from India, and its documentation couldn't be re-read on
  2026-12-02 (503).
- **Demo videos, test accounts, credentials and the review forms** need the owner's accounts; nothing here signs in
  anywhere or posts.
- **Lawyer review**: the new policy paragraphs are marked DRAFTED 2026-12-02, PENDING LAWYER REVIEW in the templates.

## Switch-on order

1. Section 0, then **YouTube** (fastest, no company needed): `beta` > demo > verification > `on`, about two weeks.
2. **Instagram**: start Udyam and Business Verification on day one, since that is the slow part; then `beta` with a
   tester > screencasts > App Review > `on`.
3. **TikTok** last, only with a collaborator outside India: app review > inbox uploads live > audit > `on`.
