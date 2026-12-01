# Google sign-in: setup checklist

The SaaS app (`saas.main:app`) signs people in with Google only. It emails invites only when SMTP is set (section 4). How it works and what each
route does is in CONTRACT.md under "Google-only sign-in". This page covers what the owner sets up once.

We ask Google for three scopes: `openid`, `email` and `profile`. All three are non-sensitive, so:

- users never see an "unverified app" warning;
- their grants don't expire;
- Google doesn't need to review the app before anyone can use it.

We keep only the name and the email address.

## 1. Google Cloud console

Use a project of its own, separate from the YouTube projects in `channels.json`. Go to
<https://console.cloud.google.com/auth/overview>, then **Google Auth Platform** → **Get started**.

1. **Branding**
   - **App name:** `doomscroller`.
   - **User support email** and **Developer contact email:** your address.
   - **Logo:** leave it empty (see "Why there is no logo" below).
   - Home page, privacy policy and terms links are optional. Any you add must be on an **Authorized domain**.
   - **Authorized domains:** add `doomscroller-app.pages.dev` (the app's own origin, where the redirect URI lives) and,
     if you link the home page or privacy policy, `doomscroller-studio.pages.dev` (the marketing site, where
     `/privacy/` and `/terms/` are). `pages.dev` is a public suffix, so each project's own host is the domain Google
     accepts; you cannot authorize `pages.dev` itself.
2. **Audience**
   - **User type:** External.
   - **Publish app**, so the status is **In production**.
   - In *Testing*, only listed test users (100 at most) can sign in. With only these three scopes, publishing needs
     no review.
3. **Data Access**
   - **Add or remove scopes**: tick `openid`, `.../auth/userinfo.email` and `.../auth/userinfo.profile`.
   - Add nothing else. A sensitive scope would bring back review and the warning screen.
4. **Clients**
   - **Create client** → **Web application**. Name it `doomscroller web`.
   - **Authorized JavaScript origins:**
     - `https://doomscroller-app.pages.dev`
     - `http://127.0.0.1:8700` (local development)

     The exchange happens on the server, with PKCE, so Google does not strictly need these; listing the app's own
     origin costs nothing and keeps the client describing exactly where the app runs.
   - **Authorized redirect URIs:**
     - `https://doomscroller-app.pages.dev/auth/google/callback`: the app's own origin (docs/saas/go-live.md).
     - `http://127.0.0.1:8700/auth/google/callback`: local development.
     - Remove any older entry for `doomscroller-studio.pages.dev` or `*.workers.dev` once the app answers on its own
       origin (go-live.md "Google sign-in"). Those hosts no longer serve the app.
   - Copy the **Client ID** and **Client secret**.

   Changes to a client can take a few minutes, occasionally hours, to apply; a `redirect_uri_mismatch` right after
   an edit is usually that.

## 2. The app's settings (`.env.saas`, never `.env`)

```ini
SAAS_GOOGLE_CLIENT_ID=<client id>.apps.googleusercontent.com
SAAS_GOOGLE_CLIENT_SECRET=<client secret>
SAAS_PUBLIC_URL=https://doomscroller-app.pages.dev   # exactly the origin of a registered redirect URI
SAAS_AUTH_GOOGLE_ONLY=true      # force it: with SMTP set, auto would turn password sign-in back on
# SAAS_SMTP_HOST=               # empty: no email at all; set (section 4): invites go by email
SAAS_ADMIN_EMAILS=you@gmail.com # optional: this Google account becomes an admin and skips the invite gate
```

The app sends `SAAS_PUBLIC_URL + /auth/google/callback` as the redirect URI. Google refuses it with
`redirect_uri_mismatch` unless that exact string is registered, including the scheme, the host, the port and no
trailing slash.

Check the result with `.venv-saas\Scripts\python.exe scripts\saas_serve.py --check`. It should print
`sign-in=google-only mail=off` (`mail=on` with SMTP set). In prod it refuses to start Google-only without a client ID
and secret.

**Why the app has its own origin (2026-11-29).** `doomscroller-studio.pages.dev` is the marketing site (`edge/`).
It loads Google Analytics and Microsoft Clarity, and a script on the app's origin could act as the signed-in user,
so the app is not served there. It is served at `https://doomscroller-app.pages.dev`, a second Pages project
(`edge-app/pages/`, name in `edge-app/app-origin.json`) in front of the `doomscroller-app-edge` Worker. The marketing
site sends `/login`, `/signup`, `/auth/...` and `/app` there with a redirect. The sign-in cookie is tied to the
host, so the whole round trip (start, Google, callback) stays on the app origin.

## 3. Admin access (the owner can't be locked out)

```powershell
.venv-saas\Scripts\python.exe scripts\saas_manage.py grant-admin you@gmail.com
```

`grant-admin` works before the account exists, and while sign-ups are invite-only. Then:

1. Open `/login` and press **Sign in with Google** as that account. You land in `/app`, as an admin.
2. Go to **Settings** → **Turn on two-factor**, scan the QR code and save the recovery codes. The admin panel
   requires 2FA on every session.
3. Open `/admin`.

Each later sign-in goes Google, then the 6-digit code, then back to the page you asked for (`/admin` included).

If an admin session hasn't passed 2FA, `/admin` offers **Enter my 2FA code**, a step-up on the same session. If 2FA
isn't set up yet, it links to Settings.

`SAAS_ADMIN_EMAILS` does the same as `grant-admin` for any address on the list.

## 4. Inviting people

**By email (with SMTP).** In `.env.saas`: `SAAS_SMTP_HOST=smtp.gmail.com`, `SAAS_SMTP_PORT=587`,
`SAAS_SMTP_STARTTLS=true`, `SAAS_SMTP_USER` and `SAAS_SMTP_FROM` = the Gmail address, `SAAS_SMTP_PASSWORD` = that
account's App Password. Check with `saas_manage.py mail-test you@gmail.com`. The admin panel's **Send invites** and
the auto-invite job then email each person their link.

**Without SMTP.**

- `saas_manage.py invite friend@gmail.com --add` prints the person's link. Without `--add`, they must already be on
  the waitlist.
- In the admin panel, **Waitlist** → **Create link** (or **Create invite links** for a batch), then **Copy invite
  link** on their row.

Send the link yourself. Either way it opens `/signup?invite=<code>`, which:

- shows who the invite is for, masked;
- has one button that goes to `/auth/google/start?invite=<code>`, with Google's chooser pre-selecting that address.

An invite works only with the Google account for the email it was issued to. Another account gets a page saying
which one to choose. An invited person who signs in with that Google account without the link (from the landing
page, say) gets in too: the app finds the invite by their address.

## 5. The waitlist button

While sign-ups are invite-only, a Google sign-in by someone with no account and no invite puts them on the waitlist
instead of turning them away:

- their Google-verified address joins confirmed, with no confirmation email and no other email;
- someone already on the list (from the site or the app, any spelling of the address) keeps their place;
- no account is created, and only the address is kept, not the name;
- they land on `/signup?waitlist=<referral code>`, which shows their place in line and their referral link.

The landing page's main button is `https://doomscroller-app.pages.dev/auth/google/start?intent=waitlist`. Add
`&ref=<code>` when the visitor came through someone's referral link. It counts for a referrer who joined with Google;
referral counts of people who joined on the site's email form keep coming from the site. A plain **Sign in with
Google** by the same person ends the same way. Invites then reach them at that address, as for everyone else.

## Why there is no logo

Google shows an app's name and logo on its consent screen only after **brand verification**. Until then the
screen shows only the app's domain. Google's help page says: "Without verification, only your application domain
will be visible to users". Uploading a logo starts that verification.

Brand verification needs the home page and privacy policy on **authorized domains** you have proven you own in
**Google Search Console**. `pages.dev` and `workers.dev` are shared hosting suffixes, not a domain the owner
controls, so the practical route is your own domain: add one, verify it with a DNS record, then upload the logo
and submit the brand for review.

Until then, leave the logo empty. Sign-in works the same, and users see Google's standard "Sign in to continue to
<domain>" screen with no warning.

## The button

The sign-in pages use Google's own pre-approved button, unmodified. The files are the light, rectangular PNGs with
text from Google's asset pack, kept in `saas/web/static/vendor/google-signin/`; the source and checksum are in
`NOTICE.txt` there. They are drawn at 216×48 (only scaled, aspect ratio kept).

The pack's text variant reads "Sign in with Google", one of the approved labels. Its SVGs draw the text as outlines
and the "G" with an embedded gradient, so the PNGs are used as they are. Rule: don't recolour, crop or redraw them.
Rules: <https://developers.google.com/identity/branding-guidelines>.
