# Publishing review kit: YouTube Shorts, Instagram Reels, TikTok

What the owner has to do, in order, to switch on posting from doomscroller to customers' own accounts, plus the
exact text for each platform's review form, the screencast scripts and the policy additions. Researched 2026-11-30
from the platforms' own pages (links inline). The code is in `saas/publish/` (docs/saas/CONTRACT.md, "Publishing").
It is off until a flag says otherwise, and no real platform app exists yet.

## At a glance

| | YouTube Shorts | Instagram Reels | TikTok |
|---|---|---|---|
| Review | Google OAuth brand + sensitive-scope verification | Meta Business Verification + App Review (Advanced Access) | App review, then a separate Content Posting audit |
| Works before review | Up to 100 users ever, behind Google's "unverified app" screen | Accounts with a role on the app (testers) only | Sandbox; after app review, Direct Post is private-only for 5 users a day |
| Typical time | Branding minutes to 3 business days; scopes about 10 business days | Business Verification days to weeks; App Review 2-3 days, up to weeks | App review days to 2 weeks; audit weeks |
| Cost | ₹0 | ₹0 | ₹0 |
| Hard blocker | Google won't accept a homepage on `*.pages.dev`: needs a custom domain (about US$10/yr) | Business Verification needs a registration document: a free Udyam (MSME) registration is the likely path | TikTok's portal and login are blocked from India |
| Daily limit | 100 uploads/day for the whole app; more after Google's quota audit | 50 (the API reference) to 100 (the guide) posts per account per 24 h | About 15 posts per creator per day; 5 pending inbox uploads |

Two facts changed in 2026 and the old numbers are wrong now:

- **YouTube quota.** Uploads no longer cost ~1,600 units. Since 1 June 2026, `videos.insert` has its own bucket:
  "100 `videos.insert` calls ... per day", each costing 1
  ([quota costs](https://developers.google.com/youtube/data/determine_quota_cost)).
- **YouTube private lock.** It was lifted on 2 November 2026: "Videos uploaded through the videos.insert method from
  unverified API projects are no longer restricted to private viewing mode"
  ([revision history](https://developers.google.com/youtube/data/revision_history)). The same page notes that a
  missing `privacyStatus` now means **public**, and since 16 November a missing `hasPaidProductPlacement` is no longer
  read as false. The code sends all of them explicitly.

---

## 0. Before any platform: shared decisions

1. **Decide on a custom domain first (about US$10/yr; the only money anywhere here).**
   - **Why first.** Every platform registers the website, privacy and terms URLs and the redirect URIs. Moving them
     later means re-verifying and often re-reviewing.
   - **Google.** It won't verify a homepage it can't tie to you. Its help says the homepage and privacy policy "should
     not be hosted on a third-party platform where you can't verify that you own your subdomain"
     ([support.google.com/cloud/answer/13807376](https://support.google.com/cloud/answer/13807376)).
   - **The free test.** Developers on `web.app`, `vercel.app`, `github.io` and `pages.dev` report the same failure,
     "the homepage is not registered to you", even with Search Console URL-prefix verification (community threads on
     Google's developer forum, discuss.google.dev, Feb to Oct 2026; none got a Google answer). Google's automated brand
     check runs in minutes, so try `doomscroller-app.pages.dev` once before buying anything (YouTube step 3).
   - **The other two.** Meta and TikTok accept `pages.dev`. TikTok's URL-prefix check works with a `.txt` signature
     file; an `.html` one gets redirected by Pages.
   - **What moving involves.** Cloudflare Pages custom domains are free
     ([limits](https://developers.cloudflare.com/pages/platform/limits/)). Cloudflare Registrar sells at cost.
     Moving the app means:
     - adding the domain to the `doomscroller-app` Pages project;
     - setting `SAAS_PUBLIC_URL` and the edge origin (`edge-app/app-origin.json`, go-live.md);
     - re-registering Google sign-in's redirect URI.
2. **Publish the policy additions** in [Policy additions](#policy-additions) on the live privacy, terms and cookies
   pages, and link them from the site footer.
   - TikTok wants them "visible on the website URL without having to open a menu".
   - Meta's crawler (`facebookexternalhit`) must get a 200. Check Cloudflare doesn't challenge it.
3. **Set up a reviewer account.** Sign-in is Google-only and the app is invite-only.
   - Make a dedicated Gmail for reviewers with no 2-step prompt on new devices.
   - Issue it an invite (`saas_manage.py invite <email>`).
   - Grant it credits (`saas_manage.py grant`) and leave two finished jobs in it, so reviewers can post at once.
   - Meta and TikTok reject a submission they can't get into.
4. **Keep the laptop online through every review window.** Reviewers test live. Instagram also fetches each video
   from a signed `/files/` link while the post is processing.
5. **Turn a platform on for yourself only.** Put these in `.env.saas`, restart `saas_serve.py`, then record screencasts
   with the real apps:

   ```
   SAAS_PUBLISH_<PLATFORM>=beta
   SAAS_PUBLISH_BETA_EMAILS=<your address>
   SAAS_PUBLISH_<PLATFORM>_* = the platform's credentials
   ```

   Admins always see `beta`. Set `on` only after approval.

---

## 1. YouTube Shorts

The API needs no Shorts flag. A vertical video of 3 minutes or less is a Short
([support.google.com/youtube/answer/15424877](https://support.google.com/youtube/answer/15424877)).

### Owner steps

1. **Use its own Google Cloud project.** Don't reuse the sign-in client: unverified-scope users are capped at 100 per
   project for the project's lifetime, and "exhausting the cap can cause Google sign-in to be disabled"
   ([answer/13463817](https://support.google.com/cloud/answer/13463817)).
   - Separate projects also keep revocation apart, because revoking a grant "removes all OAuth 2.0 scopes previously
     granted to a project".
   - Create it, then enable **YouTube Data API v3**.
2. **Configure Google Auth Platform**
   ([console](https://console.cloud.google.com/auth/overview)). Choose External, In production (Testing tokens die
   after 7 days).
   - App name: `doomscroller` (no "YouTube" in it). Add a logo and support email.
   - Homepage, privacy and terms URLs on the verified domain.
   - Authorized domain: the custom domain.
   - Client: Web application. Redirect URI `https://<domain>/auth/connect/youtube/callback`.
   - Data Access: `.../auth/youtube.upload` and `.../auth/youtube.readonly`. Check that both show as *sensitive*.
3. **Verify the domain and branding.**
   - [Search Console](https://search.google.com/search-console): add a **Domain** property and verify it by DNS TXT,
     signed in as a project Owner.
   - Branding page: **Verify branding**. Automated checks take minutes; a manual review takes 2-3 business days
     ([brand verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/brand-verification)).
4. **Fill in the credentials** in `.env.saas`:

   ```
   SAAS_PUBLISH_YOUTUBE_CLIENT_ID=...
   SAAS_PUBLISH_YOUTUBE_CLIENT_SECRET=...
   SAAS_PUBLISH_YOUTUBE=beta
   ```

   Connect your own channel and post one Short.
5. **Record the demo video** (script below). Upload it to YouTube as **Unlisted**.
6. **Submit data-access verification** in the Verification Center with the justification text below. Google gives
   "10 Business days", not guaranteed. CASA isn't needed: it applies only to restricted scopes, and the YouTube scopes
   aren't on that list ([answer/13464325](https://support.google.com/cloud/answer/13464325)).
7. **After approval:** set `SAAS_PUBLISH_YOUTUBE=on`.
8. **Only when 100 uploads a day across all customers isn't enough:** apply for more through the
   [YouTube API audit / quota form](https://support.google.com/youtube/contact/yt_api_form). Without one, "you don't
   need an audit to upload public or unlisted videos within your default quota"
   ([audits](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits)).
   - **Raise the cap in the app too:** `SAAS_PUBLISH_YOUTUBE_DAILY_UPLOADS`.
   - **What Google asks for:** screenshots and an end-to-end screencast (720p+, address bar visible, under 10 MB each),
     a demo login, the privacy policy's YouTube sections and a per-day videos.insert estimate.
   - **The form:** it accepts individuals ("Independent Developer/Sole Proprietor"). Google publishes no timeline.

### Text for the OAuth verification form

**What the app does (app description):**

> doomscroller turns a creator's own long videos (talks, podcasts, streams) into finished vertical Shorts with
> captions. When the creator chooses to, it posts a finished Short to the YouTube channel they connected, now or at a
> time they pick.

**`https://www.googleapis.com/auth/youtube.upload`:**

> Used to upload one finished Short to the creator's channel when they press Post or Schedule on it in doomscroller
> (videos.insert, resumable upload). The posting screen shows the connected channel and lets them set the title (up to
> 100 characters), the description, who can see it (public, unlisted or private, with none preselected), whether it's
> made for kids, altered or synthetic content and paid promotion. A post for later is uploaded as private with
> status.publishAt. We never upload anything the creator didn't choose, and we don't read, change or delete their other
> videos. No narrower scope can upload a video.

**`https://www.googleapis.com/auth/youtube.readonly`:**

> Used for one call, channels.list?part=snippet&mine=true. It runs when the creator connects and again before each
> upload. It shows them which channel their Shorts will go to (name and picture), and checks that the token still
> belongs to that channel, so a clip can never land on the wrong one. channels.list doesn't accept youtube.upload, so the
> upload scope alone can't do this. We don't read videos, analytics, comments or subscribers.

### Demo video script (English, about 3 minutes, unlisted on YouTube)

Google's demo-video rules are in
[sensitive-scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/sensitive-scope-verification).

1. **(0:00)** The homepage on the custom domain. Scroll to the footer and open the privacy policy and terms.
2. **(0:20)** Sign in to doomscroller with Google.
3. **(0:35)** Settings → **Connected accounts** → **Connect YouTube**.
4. **(0:45)** On Google's consent screen:
   - set the language selector at the bottom left to **English**;
   - zoom into the **address bar** to show `client_id=...`;
   - show the app name "doomscroller" and **both scopes** listed;
   - pick the channel, then Allow.
5. **(1:10)** Back in the app: the channel's name and picture under Connected accounts.
6. **(1:20)** Open a finished job, choose a clip, open **What to post**, then the **YouTube Shorts** tab. Point out:
   - "Posting as <channel>";
   - the title and description being edited;
   - **Who can see it** with nothing selected; choose Public;
   - **Is it made for kids?** set to No;
   - the synthetic-content and paid-promotion switches;
   - the Community Guidelines box being ticked.
7. **(1:50)** Click **Post now**. The status goes from Uploading to Posted. Click **Open**: the Short plays on YouTube.
8. **(2:15)** On another clip choose **Public**, then **Later**, pick tomorrow 19:00 and click **Schedule**. In YouTube
   Studio the video shows as Scheduled for that time. (A public post for later is uploaded at once with publishAt;
   unlisted and private ones are uploaded at the chosen time, because YouTube makes a publishAt video public.)
9. **(2:40)** Settings → **Disconnect**. Open
   [Google's permissions page](https://security.google.com/settings/security/permissions) to show doomscroller is no
   longer listed. That page is the revocation link the privacy policy gives.

### What the code already does for YouTube's policies
Sources: [developer policies](https://developers.google.com/youtube/terms/developer-policies) and
[required minimum functionality](https://developers.google.com/youtube/terms/required-minimum-functionality).

- **The person sets every post.** The posting screen shows the connected channel and has a privacy choice with no
  default. Title and description are editable, and the person sets the made-for-kids, synthetic-content and
  paid-promotion values (always sent). Every post needs a Community Guidelines confirmation.
- **No silent edits.** Titles over 100 characters and descriptions over 5,000 bytes are refused, never cut. The default
  description (the clip's text plus `#Shorts` and its hashtags) is shown in the form before posting, so nothing is added
  silently.
- **Disconnecting.** It calls Google's revoke endpoint and at once deletes the tokens, the channel's name, picture and id
  (kept as a hash), and the ids of what was posted.
- **Data refresh.** Account details are refreshed at least every 25 days. A connection that can't refresh for 30 days is
  forgotten.
- **Scheduled posts.** Each one is a specific choice the person made for that clip. Nothing posts on its own.
- **Never posted twice.** Once the bytes are on their way, any reply but a named fault in the video is "unknown",
  and the saved upload session is asked what it holds before anything is sent again.

### Product notes from the research

- **One project per API client.** YouTube's policy guide says: "Don't create multiple Google Cloud projects for the
  same API service or use case in an attempt to deceptively acquire an API quota"
  ([guide](https://developers.google.com/youtube/terms/developer-policies-guide)). The SaaS uses one project.
  - Owner's growth loop: its one-project-per-channel design (CLAUDE.md) is worth re-reading against this sentence.
- **Content ID.** "Any Short that is over one minute in duration with an active copyright claim of any type ... will be
  blocked globally" ([answer/15424877](https://support.google.com/youtube/answer/15424877)). It matters for clips cut
  from third-party sources.

---

## 2. Instagram Reels

The code uses the **Instagram API with Instagram Login** (`graph.instagram.com`).
- **Accounts.** Customers need a Professional account (Creator or Business) and no Facebook Page
  ([overview](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login)).
- **Scopes.** `instagram_business_basic` and `instagram_business_content_publish`.
- **How the video gets there.** Meta documents byte (resumable) upload only for Facebook Login for Business apps, so the
  default path sends Meta a signed `/files/` link to the clip (`video_url`, valid 3 hours). Meta fetches the clip from the
  laptop while the container is processing.
  - `SAAS_PUBLISH_INSTAGRAM_UPLOAD=resumable` switches to byte upload. Try it once with a tester account before relying
    on it.

### Owner steps

1. **Get a registration document (free).** Meta requires Business Verification for Advanced Access: "Business
   Verification – is required for all apps making requests for Advanced Access"
   ([permissions](https://developers.facebook.com/docs/permissions/)).
   - Meta's own list of accepted Indian documents couldn't be read. Integrator guides report GST, Udyam/MSME, Shop &
     Establishment or business PAN being accepted, with the legal name and address matching exactly.
   - The zero-cost route is a **Udyam registration** as a sole proprietor ([udyamregistration.gov.in](https://udyamregistration.gov.in/),
     "totally free", needs Aadhaar and PAN). Put that legal name on the site's footer or About page.
2. **Create a business portfolio** in [Meta Business Suite](https://business.facebook.com/). Start **Business
   Verification** as its admin. It takes "a few days", depending on the documents; resubmissions are common.
3. **Create the app**
   ([guide](https://developers.facebook.com/docs/instagram-platform/create-an-instagram-app)):
   - type Business, use case "Manage messaging and content on Instagram", connected to the portfolio;
   - Instagram → **API setup with Instagram login**.
   - One app uses either Instagram Login or Facebook Login, never both.
4. **Business login settings:**
   - OAuth redirect URI: `https://<app origin>/auth/connect/instagram/callback`.
   - Deauthorize callback: `https://<app origin>/webhooks/instagram/deauthorize`.
   - Data deletion request URL: `https://<app origin>/webhooks/instagram/data-deletion`.
5. **Settings → Basic:**
   - a 1024×1024 icon with no Meta marks;
   - privacy policy URL, terms URL, category, contact email;
   - App Purpose: **Clients**.
6. **Add credentials** to `.env.saas`:

   ```
   SAAS_PUBLISH_INSTAGRAM_APP_ID=...
   SAAS_PUBLISH_INSTAGRAM_APP_SECRET=...   (the Instagram app id and secret)
   SAAS_PUBLISH_INSTAGRAM=beta
   ```

7. **Add your own public Instagram professional account as a tester** (App roles). Connect it and post a Reel.
   - Meta needs "at least 1 successful API call using each permission" within 30 days before you can submit.
   - The calls take up to 2 days to show.
8. **Record the two screencasts** (scripts below), then submit App Review with the texts below and the reviewer
   instructions. Meta says it "typically takes us less than one week", but the whole process "may take up to several
   weeks" ([FAQ](https://developers.facebook.com/documentation/resp-plat-initiatives/appreview/FAQs)).
9. **After approval:** switch the app to **Live** and set `SAAS_PUBLISH_INSTAGRAM=on`.
   - Diary the annual **Data Access Renewal**: 60 days from notice, or the app is deactivated.

### App Review text

**`instagram_business_basic`:**

> doomscroller makes vertical clips from a creator's own long videos and lets them post a clip as a Reel to their
> Instagram professional account. We use instagram_business_basic right after the creator connects, and before each
> post, to read the account's user ID, username, name and profile picture (GET /me). The posting screen then shows
> exactly which account the Reel will go to, and we check the token still belongs to that account. We don't read media,
> comments, insights or messages.

**`instagram_business_content_publish`:**

> When the creator presses Post or Schedule on a finished clip, doomscroller creates a REELS container. It carries the
> caption and hashtags they wrote on our posting screen and a short-lived link to that clip's MP4. We poll the
> container's status_code until it is FINISHED, then call media_publish once. The Reel's link is shown back to the
> creator. Nothing is posted unless the creator chose the clip, the account, the caption and the time.

### Screencasts (1080p+, English UI, no audio, captions on screen)

Meta's rules for screen recordings:
[screen-recordings](https://developers.facebook.com/docs/app-review/submission-guide/screen-recordings).

- **basic:**
  1. Start logged out of doomscroller and Instagram.
  2. doomscroller's sign-in, then Google.
  3. Settings → **Connect Instagram**.
  4. Instagram login, then the permission screen listing both permissions → Allow.
  5. Back in doomscroller, Connected accounts shows the username.
  6. Caption on screen: "username and ID read with instagram_business_basic".
- **content_publish:**
  1. The same login and grant (or continue from the first recording).
  2. A finished job, a clip, **What to post**, then the **Instagram Reels** tab.
  3. Edit the caption and add hashtags; leave "Also show it in your feed" on.
  4. **Post now**. The status shows "Instagram is fetching and processing the Reel", then Posted.
  5. **Open**: the Reel on the profile.

### Reviewer instructions (paste)

> 1. Open https://<app origin>/signup?invite=<reviewer invite code> and choose "Continue with Google". Sign in as
>    <reviewer gmail> / <password> (a test account we made for review).
> 2. Go to Settings > Connected accounts > Connect Instagram, and log in with your Instagram professional test account.
> 3. Open Dashboard > the finished job "Review sample" > clip 1 > "What to post" > "Instagram Reels". Edit the caption
>    and press "Post now". The status turns to "Posted" with an "Open" link, usually within a minute.
> 4. Settings > Connected accounts > Disconnect removes our access and deletes the token.

---

## 3. TikTok

**Blocker.** TikTok's developer portal and its login page are blocked from India.
- Checked from the owner's network on 2026-11-30: `developers.tiktok.com` answered 503, and the authorize URL 302s to
  `tiktok.com/in/about`.
- Registering, verifying URLs, sandbox logins, the consent screen and recording the demo all need a browser outside
  India (for example a collaborator abroad who is a member of a TikTok developer organization).
- The API hosts themselves answered normally from here.
- Routing around a government block with a VPN carries legal and terms risk; this kit doesn't recommend it.
- TikTok is also unavailable to customers in India, so this platform is for customers abroad.

### Owner steps (from a non-India network)

1. **Sign up** at [developers.tiktok.com/signup](https://developers.tiktok.com/signup). An individual developer account
   is allowed ("not recommended for real app integrations"); an organization is just a name.
2. **Connect an app:**
   - Basic details: a 1024×1024 icon, name `doomscroller`, a category, the description below, platform Web, the website
     URL.
   - Website requirement: "cannot be a landing page or login page", with the Terms and Privacy links visible without a
     menu.
3. **Products:**
   - Login Kit, with the redirect URI `https://<app origin>/auth/connect/tiktok/callback` (static, https, no
     parameters).
   - Content Posting API with **Direct Post** turned on.
   - Scopes `user.info.basic`, `video.publish`, `video.upload`.
   - Webhook URL `https://<app origin>/webhooks/tiktok`.
4. **URL properties:** verify the Terms, Privacy and website URLs. On `pages.dev` use the URL-prefix route with the
   signature file served as `.txt` (Pages redirects `.html`).
   - Only if you choose PULL_FROM_URL (`SAAS_PUBLISH_TIKTOK_SOURCE=url`), also verify `https://<app origin>/files/`.
5. **Sandbox:** add your own TikTok accounts as target users (up to 10). Make one private, because unaudited Direct
   Posts need a private account and `SELF_ONLY`.
6. **Credentials** in `.env.saas`:

   ```
   SAAS_PUBLISH_TIKTOK_CLIENT_KEY=...
   SAAS_PUBLISH_TIKTOK_CLIENT_SECRET=...
   SAAS_PUBLISH_TIKTOK=beta
   ```

   Record the demo (script below) on the registered domain.
7. **Submit app review**, typically "several days to two weeks". Keep the laptop online; reviewers may ask for demo
   accounts.
8. **Once Live:** inbox uploads (`video.upload`) work for real customers. Direct Posts stay private for at most 5 users a
   day until the audit.
9. **Apply for the Content Posting audit** in the portal with the text below. The usage estimates set the daily
   active-creator cap. Expect weeks (vendor reports; TikTok gives no timeline).
10. **After the audit:** set `SAAS_PUBLISH_TIKTOK_AUDITED=true` and `SAAS_PUBLISH_TIKTOK=on`.

### App review text

**Description:**

> doomscroller turns a creator's own long videos (talks, podcasts, streams) into finished vertical clips with
> captions. From a clip's page, the creator connects their TikTok account and posts the clip from our posting screen,
> or sends it to their TikTok inbox to finish in the TikTok app.

**`user.info.basic`:** "Shows which TikTok account is connected (display name and avatar), keyed by open_id, so the
creator always sees where a clip will go."

**`video.publish`:** our posting screen follows the Content Sharing Guidelines.
> - creator_info is fetched each time it opens, and the creator's nickname is shown.
> - Videos longer than max_video_post_duration_sec are stopped.
> - The privacy dropdown lists only privacy_level_options, with no default.
> - Comment, Duet and Stitch are off until turned on, and greyed out where the creator has them disabled.
> - The commercial content disclosure offers Your brand / Branded content. Branded content can't be private.
> - The music usage (and, for branded content, Branded Content Policy) declaration sits above the Post button.
> - Nothing is sent until the creator presses Post.
> - Afterwards we poll the status endpoint and say it may take a few minutes to appear.

**`video.upload`:** "Sends a clip to the creator's TikTok inbox when they choose 'Send to my TikTok inbox', and for posts
made through our API. They finish editing and posting in the TikTok app, and we tell them to open the inbox
notification."

### Demo video (uploaded file, up to 50 MB, sandbox, on the registered domain)

1. The website, then what doomscroller does.
2. doomscroller sign-in → Settings → **Connect TikTok** → TikTok's consent screen with every scope → back, showing the
   display name.
3. A finished clip → **What to post** → **TikTok**. Show:
   - the preview playing (no doomscroller watermark);
   - the caption being edited;
   - "Posting to <nickname>";
   - the **Who can see it** dropdown opened with nothing selected and the creator's own options;
   - Comment on; Duet and Stitch greyed out for a private account;
   - the commercial-content switch, with both boxes and their labels; ticking Branded content disables "Only me";
   - the declaration line.
4. **Post now** → "It can take a few minutes to appear" → status Posted → the video on the TikTok profile (private).
5. **Send to my TikTok inbox** on another clip → the inbox notification in TikTok → finishing the post there.
6. Settings → **Disconnect**.

### Content Posting audit application (answers)

- **Product.** Creators upload or link their own long-form videos and get finished vertical clips. They post a clip to
  their own TikTok from our posting screen (Direct Post) or send it to their inbox (Upload).
- **Content source.** The creator's own videos, which our terms require them to own or have the rights to. We don't copy
  other people's content to TikTok. Free-tier clips carry our watermark, so they are refused for TikTok entirely; paid
  clips carry no app branding.
- **Expected usage.** Fill in real numbers, for example "up to 50 creators a day posting about 2 videos each in the
  first three months".
- **File transfer.** Clips are rendered on our own render machine, which has no public file host. We use FILE_UPLOAD and
  send the bytes at the moment the creator posts. We can switch to PULL_FROM_URL from a verified prefix if you prefer.
  - Why this is answered: TikTok's guidelines say server-side files should use PULL_FROM_URL.
  - In code: `SAAS_PUBLISH_TIKTOK_SOURCE=url` does that, after verifying the `/files/` prefix.

### Risks to know before applying

- **"Copies arbitrary content from other platforms"** is not acceptable to TikTok. Position and demo the product as
  creators clipping their own long videos.
- **"A utility tool to help upload contents to the account(s) you or your team manages"** is not acceptable either. The
  app is for customers.

---

## Policy additions

These are additions to the approved drafts (`docs/saas/policies-draft.md`), in the same tone. YouTube's developer
policies require each sentence marked *(YouTube)*. Meta and TikTok require clear disclosure of what we keep and how to
delete it.

### Privacy: new section after "What we collect"

> ### Posting to your accounts (only if you connect one)
>
> If you connect YouTube, Instagram or TikTok, we keep the access that platform gives us (stored encrypted), your
> account's ID, name and picture, and the posts you send from here: when, where, and the link once it's live.
>
> We use it only to post the clips you choose, to the account you choose, at the time you choose, and to show you
> which account that is. We don't read your other videos, messages, comments or stats.
>
> doomscroller uses YouTube API Services to post to YouTube. *(YouTube)* Google's Privacy Policy
> (http://www.google.com/policies/privacy) covers what Google does with your data. *(YouTube)* Our use of
> information from Google APIs follows the Google API Services User Data Policy, including its Limited Use
> requirements.
>
> Disconnect any account in Settings: we revoke our access where the platform allows it, and delete what we hold about
> that account straight away. You can also remove our access from your side: in Google's security settings
> (https://security.google.com/settings/security/permissions) *(YouTube)*, in Instagram under Settings, Apps and
> websites, or in TikTok under Settings, Security, Manage app permissions. We refresh account details at least every
> 30 days, and delete them if an account stays disconnected for 30 days.

**Add to the "Who helps us run doomscroller" table:**

| Who | For | What they get |
|---|---|---|
| Google (YouTube) | Posting to your YouTube channel, if you connect it | The clip, its title, description and settings |
| Meta (Instagram) | Posting Reels to your Instagram account, if you connect it | The clip and its caption |
| TikTok | Posting to your TikTok account, if you connect it | The clip, its caption and settings |

**In "How long we keep it":** "Connected accounts: until you disconnect them or delete your account, then deleted
straight away."

### Terms: replace one line and add one paragraph

In **Your videos**, replace "You publish each clip yourself, under the rules of the platform you post to." with:

> Whether you download a clip or post it from here, it goes out under your name and the rules of the platform you post
> to.

Add after **AI picks**:

> **Posting for you.** If you connect YouTube, Instagram or TikTok, doomscroller posts the clips you pick, to the
> account you pick, when you say, and nothing else. By posting to YouTube from doomscroller, you agree to be bound by
> the YouTube Terms of Service (https://www.youtube.com/t/terms). *(YouTube)* Posts to Instagram and TikTok follow
> their own terms. You can disconnect an account any time in Settings.

### Cookies: one row

| Name | Who | What it does | How long |
|---|---|---|---|
| pub_state | doomscroller | Ties a platform's reply to the browser that started connecting an account | 10 minutes |

### Before anyone can use it

YouTube requires users to agree to the privacy policy "before users can access the API Client's features". Check that
the sign-in page's line about the Terms and Privacy policy is still there when the YouTube flag goes on.

---

## Switch-on order (summary)

1. **Pick the domain** (section 0) and move the app origin if you buy one.
2. **YouTube first:** the fastest review, and no company needed.
   - Steps: `beta` → demo → verification.
   - Expect about 2 weeks; then `on`.
3. **Instagram next:** start Udyam and Business Verification on day one, since that is the slow part.
   - Steps: `beta` with a tester → screencasts → App Review → `on`.
4. **TikTok last**, and only with a collaborator outside India.
   - Steps: app review → inbox uploads live → audit.
   - Then `SAAS_PUBLISH_TIKTOK_AUDITED=true` and `on`.
