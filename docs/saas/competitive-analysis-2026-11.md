# Competitive analysis: AI long-to-Shorts clippers, November 2026

Research date: **2026-11-30** (Cyber Monday week). Every web source in this memo was read on 2026-11-30 unless a
row says otherwise, and every claim carries a source tag that resolves in the **Sources** list at the end. Every
source the website cites was fetched again on **2026-12-02**: what changed is in [Re-check](#re-check-2026-12-02). Tag
kinds:
- **own**: the vendor's own page, fetched;
- **TP**: the vendor's Trustpilot page, fetched (Trustpilot does not verify reviews);
- **2nd**: a third-party or competitor page, fetched;
- **snip**: seen only in a search-result snippet.

Anything with no tag is marked **unverified**. Reddit, G2 and Capterra blocked direct fetches, so their content
here reached us through blogs or snippets.

Doomscroller facts come from the code and docs in the `saas-launch` worktree, read the same day (Appendix A),
never from the marketing copy alone.

**FX:** $1 = **₹92.67** (FRED DEXINUS, observation 2026-11-20, the latest when read [FX1]), the same rate as
`docs/saas/pricing.md`, so the two memos reconcile.

**Method for "effective price per source minute":** plan price ÷ source minutes included, at 100% use. This is the
method used in `costs-and-pricing.md` §3:
- per-clip plans (Klap, SendShort) assume **8 clips per 30-minute source**;
- per-video plans (Submagic) assume a **30-minute video**;
- Ssemble meters 20-minute blocks, so it is shown both at 20-minute multiples and at our median 23-minute source.

**Matrix legend:**
- **✓** has it;
- **◐** partial (the note says how);
- **✗** stated as absent or "coming soon";
- **–** not found on the vendor's pages (probably absent);
- **?** could not verify (the page did not render, or the sources conflict).

---

## 0. Summary

### Where we stand
- **Price: no contest.** Our dearest minute (₹0.40, the ₹99 pack) is about half the cheapest competitor's best
  annual rate:
  - Ssemble Business annual: ₹0.74 (₹1.29 at a 23-minute source).
  - WayinVideo Pro annual: ₹0.89.

  Our plans (₹0.21-0.30) are **60-77% below** those, and **93-98% below Opus Clip** (₹4.48-9.27).
- **Edit depth on English talking-head video is at or above the market:**
  - sentence-bounded cuts;
  - an edit pass that removes filler, stutters and pauses;
  - B-roll judged against the spoken subject (ScaleReach found 4 of 11 of Opus's B-roll inserts wrong [OP15]);
  - sound effects and memes placed by meaning;
  - burned-in-caption detection (only Captions.ai also has this [CA2]).
- **The product surface is behind on almost everything a switching user touches first:**
  - upload size;
  - posting;
  - caption styles;
  - languages;
  - free-tier size;
  - speed.

### Top 10 gaps (ranked by how much a switching user would miss them; detail in section 2)

These are ranks 1-10 of section 2's single list; the gap numbers are used throughout.

| # | gap | market | us |
|---|---|---|---|
| 1 | **Uploads above 95 MB** | every vendor that publishes a limit allows 1-30 GB | 95 MB on the beta edge (Cloudflare free body limit) |
| 2 | **Direct posting + scheduling** (YouTube Shorts, Instagram, TikTok, LinkedIn) | 10 of 11 direct clippers | publish package + 3 suggested times only |
| 3 | **Caption style choice** (templates, fonts, colours, highlight, position) | 11 of 11 | one house style, on/off |
| 4 | **Word captions beyond English: Hindi first, then the big languages** | 9 of 11 caption 25-118 languages | English only; Hindi gets hook + summary lines |
| 5 | **Brand kit depth** (fonts, colours, presets, intro/outro) | 9 of 11 | logo + custom memes |
| 6 | **Speed and queue** | "minutes"; measured 6-16 min for a 55-min source | 19-25 min for a 23-min source, one job at a time |
| 7 | **A free tier that can test a real video** | Opus/Vizard 60 min a month, Quso 75, WayinVideo 100 | 10 min or 10 Shorts once, 10-min source cap |
| 8 | **Prompt / topic clip search** ("clips about pricing") | 7 of 11 | none |
| 9 | **Transcript-driven editing** (make a clip from a transcript range, delete words) | 7 of 11 | spec editor (trim, caption text, hook) |
| 10 | **Visible virality score and ranking** | 6 of 11 | computed (0-100), returned by the API, never shown |

Next on the list:
- 11: non-9:16 output (6 of 11).
- 12: team seats (7 of 11).
- 13: webhooks/Zapier for the API.
- 14: 4K export.

Below the rule's threshold: emoji and keyword highlights, dubbing, translation.

### Top 5 wedges (section 3)
1. **Price, with credits that never expire.**
   - ₹0.21-0.40 per source minute; packs never expire; no subscription needed.
   - The commonest complaint across 12+ tools is billing: surprise renewals, refunds refused, credits lost on cancel.
2. **Honest metering.**
   - Failed or cancelled jobs refund automatically, and jobs carry notes like "only N of M clips met our quality bar".
   - Account deletion is self-serve.
   - Opus's published refund rule covers only failed or >90-minute jobs [OP5]; Vizard keeps leftover credits [VZ7].
3. **Hindi and India.**
   - Opus's help centre says "OpusClip does not support Hindi at this time" [OP9].
   - CapCut and TikTok are blocked in India [CC6][TT2], and Submagic has no Hinglish [SM8].
   - Descript's Hinglish request has 400 votes and has been open since 2022 [DE4].
   - The real rival is YouTube Studio's free clip tool, which already suggests clips in Hindi [YT1].
   - We can own this only after shipping Hindi word captions (gap 4). That is harder than it looks: Hindi is
     deliberately uncaptioned today because Sarvam times by the phrase, not the word (`app/clipper/job.py`).
4. **Edit quality on talking-head video.**
   - The second-biggest complaint is clip selection: out-of-context cuts, and virality scores that don't predict
     results [OP14][OP15].
   - Our sentence-bounded picks and judged B-roll answer it.
   - Prove it with a public side-by-side, not a claim.
5. **Developer and volume pricing (API + MCP).**
   - MCP is now table stakes: at least 6 of 11 confirm it, and 2 more show partial evidence. The wedge is the price,
     not the protocol.
   - Klap's API costs $6.84 for a 30-minute source cut into 8 Shorts [KL3]; ours is 30 credits (≈₹9).
   - Clipping-for-hire networks (Content Rewards, Clouted, Overlap) are a new high-volume segment that buys on price
     per minute [CR1][CL1][OV1].

### Capacity recommendation (section 4)
- **Now (days 0-30), $0/month: two lanes on the laptop.**
  - While job N renders, job N+1 downloads, transcribes and picks moments.
  - That means two processes, because the clipper allows one run per process under a settings lock (CONTRACT,
    clipper seam).
  - Expected gain about 1.5-2x (derived, not measured).
- **From days 31-60, still $0 cash: burst render-only work to Modal**, once the render-from-plan seam lands
  (roadmap item 13, size L).
  - Modal's $30/month Starter credit covers about 2,400-4,100 render-only jobs a month at our job shape [X11].
  - Source excerpts reach it through R2 (free egress, 10 GB free).
  - Never run yt-dlp from a datacenter IP [X39][X40].
- **At first revenue, about $10-35/month.** One always-on Hetzner box:
  - Either CX33 at €8.99 (about $9.90; out of stock on 2026-11-30 [X42]) or CPX32 at €30.49 (about $33.50 [X5]).
  - It runs as a second render and faster-whisper worker.
  - SaladCloud ($17.52/month for a 4-vCPU node) is the alternative that might also take YouTube downloads, because
    its nodes use residential IPs. That is untested [X1][X3].
- **At scale, about $109/month.** A Hetzner AX42 (€99 + €49 setup) when queue-wait p90 passes 10 minutes, or when
  burst spend passes about $110/month. That is about 150k-350k source minutes a month.
- **GitHub Actions is never an option.** Its terms forbid rendering customer jobs on it (costs-and-pricing.md §9.1).
- **Render is not the first ceiling.** On today's zero-budget stack, Groq's free LLM tokens cap us at ~19 free
  signups a day before the laptop does (costs-and-pricing.md §9.5).

### Things this research changes
- **New price floor: Ssemble.**
  - $0.0080-0.0100 per source minute annual; API + MCP on every paid plan [SS1][SS3].
  - Below the memo's WayinVideo floor, though its 20-minute credit blocks make a 23-minute source cost $0.0139/min.
- **WayinVideo's "Black Friday" 65%-off annual prices** are still live with no promo label or end date, so they
  may be the standing price [WV1].
  - Its API is pay-as-you-go with no plan needed, not Enterprise-only as the memo said [WV4].
- **YouTube upload quota has changed.**
  - `videos.insert` now has its own bucket of **100 uploads a day per project**, at 1 unit each [PL1][PL2].
  - Uploads from unverified projects are "not restricted to private viewing mode" [PL2].
  - Both points come from Google's own pages, fetched twice with different prompts. They reverse a long-standing
    rule, so recheck them before editing `CLAUDE.md`, whose "~6 uploads/day per project" now looks out of date.
  - If they hold, direct YouTube posting is cheaper to ship than assumed.
- **Munch is no longer a clipper competitor.**
  - Renamed Munch Studio; the homepage now sells AI social marketing [MU2][MU5].
  - Trustpilot 1.8 from 41 reviews, 59% one-star [MU5].
- **Riverside's free plan** became a 14-day trial in September 2026 [RV4].
- **YouTube Studio now makes vertical Shorts from 16:9 segments**, with AI suggestions in India and in Hindi [YT1][YT2].
  This is the free baseline in our home market.

---

## 1. Feature matrix

### 1a. Direct clippers (columns = the 11 serious direct clippers + us)

Column sources:
- **Opus** [OP1-OP9]
- **Vizard** [VZ1-VZ4][VZ6]
- **Klap** [KL1-KL3]
- **Submagic** [SM1-SM3][SM5]
- **Quso** [QU1-QU4]
- **WayinVideo** [WV1-WV4]
- **Reap** [RP1-RP2]
- **2short** [TS1-TS2]
- **Spikes** [SP1-SP3]
- **Ssemble** [SS1-SS3]
- **Choppity** [CH1-CH3]
- **Doomscroller (DS)**: Appendix A

| feature | Opus | Vizard | Klap | Submagic | Quso | Wayin | Reap | 2short | Spikes | Ssemble | Choppity | **DS** |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **Finding moments** | | | | | | | | | | | | |
| AI moment picks | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ sentence-bounded |
| virality / AI score shown | ✓ Starter+ | ? testimonial only | ✓ | – | ✓ | – | ✓ | – | ✓ free too | ✓ | – | ◐ computed, API only |
| prompt / topic search | ✓ Pro | ✓ Agent, 22 templates | – | – | ◐ via ChatGPT/Claude | ✓ Find Moments | ✓ | – | ✓ paid | – | ✓ transcript search | ✗ |
| clip-length control | ✓ 0-1 m … 10-15 m | ? | ? | ? | ? | ? | ✓ | ? | ✓ | ? | ? | ✓ 15-90 s |
| 1:1 / 4:5 / 16:9 output | ✓ Pro | ✓ resize | ? | ? | ✓ | ? | ✓ paid, incl. 4:5 | ✓ | ? | – | ✓ | ✗ 9:16 only |
| auto-reframe / face tracking | ✓ | ✓ paid | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ paid | ✓ | ✓ | ✓ framed + speaker zoom; fill crop follows faces |
| multi-speaker / split layouts | ✓ layout switch, screenshare/gameplay | ? | ✓ split screen, active speaker | – | ? | ◐ speaker labels | ✓ split, zoom-out | ◐ active speaker centred | ? | ✓ game mode stack | ✓ active-speaker switch | ◐ zooms to the speaker who moves; no split |
| **Captions** | | | | | | | | | | | | |
| animated style choice | ✓ templates | ◐ auto subtitles, brand templates paid | ✓ | ✓ dozens | ✓ | ✓ full set paid | ✓ 50+ | ✓ | ✓ paid | ✓ | ✓ custom | ◐ one house style |
| emoji / keyword highlight | ✓ | ? | ? | ? | ? | ? | ✓ | – | ✓ emoji | ? | ? | ✗ emoji stripped |
| caption languages | 25+ (many beta; **no Hindi** [OP9]) | ? | 99+ | 118 | 99 | 100+ | 100+ incl. Hinglish | 26 | 99+ | 30+ | ? | **1 (English)**; Hindi hook + summary lines |
| translation | ◐ marketing page only | ✓ 100+ | – | ✓ | ? | ✓ | ✓ 100+ | – | ? | ✓ 50+ | ? | ✗ |
| AI dubbing | ✓ Pro | – | – | – | ? | – | ✓ 80+ langs, 2-5 h/mo | – | ? | ◐ swaps a YouTube dub track | ? | ✗ |
| **Editing** | | | | | | | | | | | | |
| transcript / text editor | ✓ | ? | ◐ editor | ✓ delete a sentence to cut | ◐ desktop editor | ? | ✓ 10-25 h/mo | – | ◐ web editor, clips ≤5 min | ? | ✓ | ◐ spec editor: trim, caption text, hook, memes, logo |
| B-roll | ✓ Starter 3+3/mo, Pro unlimited | ✓ AI | ✓ | ✓ free lib / Storyblocks | ✓ | ✓ AI, Pro+ | ✓ AI + stock | – | ✓ AI | – | ◐ manual | ✓ English; AI-judged stock |
| music | ✓ Pro | ? | – | ✓ | ? | ? | ? | – | ✓ | ✓ library | – | ◐ synthesised bed |
| SFX | ✓ AI SFX, Pro | ? | – | ✓ | ? | ? | ? | – | ✓ | – | – | ✓ placed by meaning |
| filler / silence removal | ✓ English only | ? | – | ✓ | ✓ Essential+ | ? | ✗ "coming soon" | – | – | – | ◐ manual via transcript | ✓ English |
| AI hook + title / description / hashtags | ✓ | ? | ✓ hook titles | ✓ | ? | ✓ hooks + thumbnails | ? | – | ✓ | ✓ hooks + CTAs | – | ✓ |
| brand kit / templates | ✓ 1-4 templates, fonts | ✓ | – | ✓ Pro+ | ✓ Growth | ✓ Pro+ | ✓ 3-6 templates, fonts | ✓ presets | ✓ | ? | ✓ | ◐ logo + custom memes |
| intro / outro | ✓ Pro | ? | – | – | ? | ? | ? | – | ? | – | – | ✗ (ending sting only) |
| memes / GIF reactions | – | – | – | – | – | – | – | – | ✓ GIFs | ✓ meme hooks | – | ✓ on reaction beats |
| detects burned-in captions | – | – | – | – | – | – | – | – | – | – | – | ✓ |
| **Publishing** | | | | | | | | | | | | |
| direct posting | ✓ YT/TT/IG; Pro 9 platforms | ✓ 6 platforms | ✓ 5 | ✓ Pro+ | ✓ Essential+ 7 platforms | ✓ 6 (Starter manual) | ✓ | – | ✓ | ✓ 4 | ✓ 6 | ✗ (package + zip) |
| scheduler / calendar | ✓ Pro | ✓ | ✓ | ✓ | ✓ | ✓ Pro+ | ✓ bulk | – | ✓ | ✓ | ✓ | ◐ 3 suggested times per platform |
| post analytics | ✗ "coming soon" | ? | ✓ | ✓ | ✓ Growth | ? | ? | – | ✓ | – | – | ✗ |
| **Inputs and platform** | | | | | | | | | | | | |
| link imports | ✓ 10 incl. Zoom, StreamYard | ? | ? | ? | ✓ 11 incl. Zoom | ✓ 15 incl. Zoom, Kick | ✓ 4 | ◐ YT, Drive, URL | ◐ Twitch | ✓ 4 | ◐ YouTube | ✓ 12 sites (no Zoom) |
| max upload | 10 GB; 30 GB Pro | 1 GB free; 30 GB | ? | ? | ? | 10 GB; 30 GB Pro | 5 GB; 10 GB | ? | ? | ? | ? | **95 MB** (beta edge) |
| max source | ? | 60 min free; 10 h | 3 h | 3 h | ? | reframe 10/30/120 min/∞ | ? | needs captions | ? | 20-min blocks | ? | 10 min free; 2-4 h paid |
| export | 1080p; 4K Business | 720p free; 4K | ? | 1080p / 2K / 4K60 | 720p free; 1080p | 720p / 1080p / 2K-4K | 720p / 1080p / 4K | 1080p | 720p free; 1080p | ? | 1080p / 4K | 1080p (free watermarked) |
| public API | ✓ Pro (beta), Business | ✓ all paid | ✓ priced apart | ✓ 10-100 min/mo | ? | ✓ pay-as-you-go | ✓ all paid | – | ◐ Enterprise, on application | ✓ paid | ✓ Creator+ | ✓ all paid |
| MCP | ✓ Pro | ◐ listed, plan unknown | ? | ◐ ChatGPT/Claude page | ✓ all plans incl. free | ✓ listed | ✓ all paid | – | ? | ✓ 9 tools | ✓ paid | ✓ 9 tools, all paid |
| Zapier / n8n / Make / webhooks | ✓ Zapier, Pro | ? | ◐ "Sign in with Klap" | ? | ? | ✓ n8n, Make | ✓ | – | – | ✓ webhooks | ? | ✗ |
| native mobile app | ✓ iOS + Android | ✓ | ? | ? | ◐ "desktop and mobile" | ? | – | – | – | – | – | ✗ (responsive web) |
| Chrome extension | – | – | – | – | – | ✓ | – | – | – | – | – | ✗ |
| team seats | ✓ | ✓ per seat | ◐ Pro+ "for teams" | ✓ per member | ? | ✓ 2-4 | ✓ up to 3 | – | – | – | ✓ Team plan | ✗ |
| paid speed tier | ✓ Regular → Dedicated | ✓ Fast / Faster | – | – | – | – | ✓ Faster / Priority / Dedicated | ✓ fast exports | ✓ | – | – | ✓ Studio priority |
| **Commercial** | | | | | | | | | | | | |
| free tier | 60 credits/mo, watermark, 3-day expiry | 60/mo, 720p | 1 video, no download | trial, no card | 75 credits, 720p, watermark | 100 credits once, 720p | 60 min/mo, 720p, watermark | 15-30 min/mo | ~30 min, 720p, watermark | ? | 45 min, no export | 10 min or 10 Shorts once, watermark |
| refunds | no window; failed or >90-min jobs refund credits | case by case | ? | "we do not offer refunds" | discretionary | ? | ? ("Refund impossible" review [RP3]) | ? | ? | ? | 14 days | failed/cancelled jobs refund automatically; purchases final; billing mistakes refunded |
| INR price / UPI | – | – | – | ✓ INR / ? | – | – | – | – | – | – | – | ✓ INR / ✗ (BMC takes cards) |

### 1b. Editors, platforms and newcomers with a clip feature

Sources:
- **Descript** [DE1-DE3]
- **CapCut** [CC1-CC5]
- **Riverside** [RV1-RV4]
- **Captions** [CA1-CA3]
- **VEED** [VE1-VE3]
- **Kapwing** [KA1-KA3]
- **HeyGen** [HG1-HG4]
- **YouTube Studio** [YT1-YT2]
- **Picsart** [PA1]
- **AI Video Cut** [AV1]
- **SendShort** [SE1]

| feature | Descript | CapCut | Riverside | Captions | VEED | Kapwing | HeyGen | YouTube Studio | Picsart | AI Video Cut | SendShort |
|---|---|---|---|---|---|---|---|---|---|---|---|
| AI picks | ✓ 1-20 clips, 10 s-5 min | ✓ AI Highlights | ✓ Magic Clips, ~2 per 5 min | ✓ up to 30+ | ✓ | ✓ | ✓ ranked moments | ◐ suggestions in 10 countries, 7 languages incl. Hindi | ✓ up to 12, complete thoughts | ✓ presets | ✓ Pro+ |
| score | – | – | – | ✓ | ✓ 4 sub-scores | – | ◐ ranking | – | ✓ | – | ? |
| prompt | ✓ topic/goal + Underlord | – | ◐ focus speaker / keywords | ✓ topic, speaker, tone | ✓ clip goal | ✓ | ? | ◐ pick by transcript text | ? | ✓ | ? |
| reframe | ◐ manual crop | ✓ subject tracking | ? | ✓ follows whoever talks | ✓ | ✓ auto-focus | ✓ | ✗ blurred side bars | ? | ✓ | ? |
| aspect ratios | 9:16, 1:1 | 9:16, 16:9 | 16:9, 1:1, 9:16 | ✓ | ✓ | ✓ any | ✓ | 9:16 | ✓ | ✓ | ? |
| caption / translation languages | 61 translation; 30 dubbing | "up to 20" | 100+; 30 translation | 100+; lip dub | 100+; 50+ translation | 100+; 40+ dubbing | 175+, lip-sync dub | where available | 101 presets; Indian-language pages | 100 | 100+ |
| text editor | ✓ | ? | ? | ◐ chat editor | ✓ | ✓ | – | ✓ select transcript | – | – | – |
| B-roll | ✓ stock, Creator+ | ? | – | ✓ | ◐ images | ✓ AI | – | ✗ | – | – | ✓ Pro+ |
| filler / silence | ✓ | ? | ? | ✓ | ✓ | ✓ Smart Cut | – | – | – | – | – |
| direct posting | – | ◐ export to platforms | ◐ Grow: scheduling | ? | ✗ export only | ? | ✓ (snip) | ✓ native, own channel only | – | – | ✓ scheduler |
| API / MCP | ✓ / ✓ (plan unclear) | – | Business / Grow+ | ? | – | ? | ✓ API, CLI, MCP | – | – | – | ✓ API, no MCP |
| max export | 720p free; 1080p; 4K | ? (conflicting) | 4K Pro | ? | ? | 720p free; 4K | – | – | – | – | 1080p / 2K / 4K60 |
| entry price | $24 mo / $16 yr | free (Pro $19.99, 2nd) | $29 / $24; free plan → 14-day trial | $24.99 (iOS) | $25 / $12.25 per seat | $24 / $16 | $29 / $24 | free | per started minute (rate unpublished) | $12 / $10 | $15 / $12 (no clipping) |

Gaming-stream clippers (Eklipse [EK1], StreamLadder ClipGPT [SL1], Spikes) are a separate niche: Twitch VODs and
facecam stacks. They are not our buyer.

### 1c. Pricing per source minute

₹ = $ × 92.67. "m" = billed monthly, "y" = billed yearly.

| tool | plan | monthly | yearly (per month) | included | $/min m / y | ₹/min m / y | src |
|---|---|---|---|---|---|---|---|
| **Doomscroller** | Pack 250 / 1,000 / 5,000 (never expire) | ₹99 / ₹349 / ₹1,499 one-off | – | 250 / 1,000 / 5,000 min | $0.0043 / $0.0038 / $0.0032 | **₹0.40 / ₹0.35 / ₹0.30** | CONTRACT |
| **Doomscroller** | Creator | ₹299 | ₹249 (₹2,990/yr) | 1,000 min/mo | $0.0032 / $0.0027 | **₹0.30 / ₹0.25** | CONTRACT |
| **Doomscroller** | Pro | ₹799 | ₹666 (₹7,990/yr) | 3,000 | $0.0029 / $0.0024 | ₹0.27 / ₹0.22 | CONTRACT |
| **Doomscroller** | Studio | ₹2,499 | ₹2,083 (₹24,990/yr) | 10,000 | $0.0027 / $0.0022 | ₹0.25 / **₹0.21** | CONTRACT |
| Ssemble | Pro / Expert / Business | $15 / $30 / $60 list | $6 / $12 / $24 | 1 credit = 20 min; 360 / 840 / 1,800 credits/yr | Pro m ~$0.025 (assumed 1/12 of yearly credits); y $0.0100 / $0.0086 / **$0.0080** | ₹2.32; ₹0.93 / ₹0.79 / **₹0.74** | [SS1] |
| Ssemble | Business at a 23-min source (2 credits) | – | $24 | – | y **$0.0139** | ₹1.29 | derived |
| WayinVideo | Starter / Pro / Scale | $15.99 / $26.99 / $139.99 | $5.58 / **$9.58** / $69.99 | 500 / 1,000 / 6,000 credits/mo, 1 credit = 1 source min | $0.032 / $0.027 / $0.023; y $0.0112 / **$0.0096** / $0.0117 | ₹2.96 / ₹2.50 / ₹2.16; y ₹1.03 / **₹0.89** / ₹1.08 | [WV1] |
| 2short.ai | Lite / Pro / Premium (monthly only) | $9.90 / $19.90 / $49.90 | – | 5 / 15 / 50 h | $0.033 / $0.022 / $0.0166 | ₹3.06 / ₹2.05 / ₹1.54 | [TS1] |
| Reap | Creator / Studio | $24 / $50 | $9.99 / $29 | 10 / 20 h of source a month | $0.040 / $0.042; y $0.0167 / $0.024 | ₹3.71 / ₹3.86; y ₹1.54 / ₹2.24 | [RP1] |
| Vizard | Creator / Business | $29 / $39 (2nd) | $14.50-20 (2nd) / $19.50-23 (2nd) | 600+ credits, 1 = 1 min (2nd) | Creator $0.048; y $0.024-0.033 | ₹4.48; y ₹2.22-3.06 | [VZ1][VZ4] |
| Klap | Basic / Pro / Pro+ | $29 / $79 / $189 | $14.50 / $39.50 / $94.50 | 100 / 300 / 1,000 clips | $0.077 / $0.070 / $0.050; y $0.039 / $0.035 / $0.025 | ₹7.17 / ₹6.51 / ₹4.67; y ₹3.58 / ₹3.25 / ₹2.34 | [KL1] |
| Klap API | per use | $0.44 per input + $0.32 per short + $0.48 per export | – | – | **$0.228** (30 min, 8 shorts) | ₹21.13 | [KL3] |
| Quso | Lite / Essential / Growth | $29 / $39 / $49 | $14.50 / $19.50 / $24.50 (BF 50% off yearly, ends Dec 1 IST) | 100 / 300 / 600 credits ≈ min | $0.29 / $0.13 / $0.082; y $0.145 / $0.065 / $0.041 | Growth ₹7.57; y ₹3.78 | [QU1] |
| Submagic (INR page) | Starter / Pro / Business | ₹799 / ₹1,999 / ₹5,999 | ₹666 / ₹1,666 / ₹4,999 | 5 / 15 / 37 long videos (≤3 h) | $0.058 / $0.048 / $0.058; y $0.048 / $0.040 / $0.049 | ₹5.33 / ₹4.44 / ₹5.40; y ₹4.44 / ₹3.70 / ₹4.50 | [SM1] |
| Opus Clip | Starter / Pro | $15 / $29 | Pro $14.50 (2nd; not on the page today) | 150 / 300 credits, 1 = 1 min | $0.100 / $0.097; Pro y $0.048 | ₹9.27 / ₹8.96; y ₹4.48 | [OP1][OP2][OP7] |
| Spikes | PRO+ / Enterprise | $32.99 / $115.99 | $14.09 / $56.34 | 300 / 1,200 min | $0.110 / $0.097; y $0.047 | ₹10.19 / ₹8.96; y ₹4.35 | [SP1] |
| Choppity | Starter / Creator / Team | $24 / $32 / $48 | $16.80 / $22.40 / $33.60 (BF 20% banner, status unclear) | 3 / 5 / 5 h | $0.133 / $0.107 / $0.160; y $0.093 / $0.075 / $0.112 | ₹12.36 / ₹9.88; y ₹8.65 / ₹6.92 | [CH1] |
| Munch Studio | Essential / Premium (annual only) | – | $38 / $60 | 500 / 1,000 repurposing min | $0.076 / $0.060 | ₹7.04 / ₹5.56 | [MU1] |
| AI Video Cut | Starter / Pro | $12 / $18 | $10 / $12.50 | 1,800 / 3,600 min a year | y $0.067 / $0.042 | y ₹6.18 / ₹3.86 | [AV1] |
| Filmora | Advanced (6 credits/min clipping) | – | $59.99/yr | 1,000 credits/mo | ≈ $0.030 (derived) | ≈ ₹2.78 | [FI1][FI2] |
| SendShort | Professional (per Short) | $29 | $18 | 50 Shorts | $0.155; y $0.096 (8 per 30 min) | ₹14.33; y ₹8.90 | [SE1] |
| Vmaker | Starter (INR page) | ₹2,399 ($24) | ₹1,799 ($18) | ~200 min | $0.12; y $0.09 | ₹12; y ₹9 | [VM1] |
| HeyGen API | highlight clips | $0.15/clip or $0.70/input min (conflicting) | – | – | $0.040 or $0.70 | ₹3.71 or ₹64.87 | [HG3][HG4] |
| Descript (editor; media minutes) | Hobbyist / Creator | $24 / $35 | $16 / $24 | 600 / 1,800 media min | $0.040 / $0.019; y $0.027 / $0.013 | ₹3.71 / ₹1.80; y ₹2.47 / ₹1.24 | [DE1] |
| Riverside, Captions, VEED, Kapwing, CapCut | – | see 1b | | not metered per source minute | n/a | n/a | [RV1][CA1][VE1][KA1][CC3] |

**Cheapest per source minute at list price (best plan each):**

| rank | tool and plan | ₹/min |
|---|---|---|
| 1 | Doomscroller Studio yearly | 0.21 |
| 2 | Doomscroller Creator monthly | 0.30 |
| 3 | Doomscroller ₹99 pack | 0.40 |
| 4 | Ssemble Business yearly | 0.74 (1.29 at 23 min) |
| 5 | WayinVideo Pro yearly | 0.89 |
| 6 | Ssemble Pro yearly | 0.93 |
| 7 | Descript Creator yearly | 1.24 (media minutes) |
| 8 | Reap Creator yearly / 2short Premium | 1.54 |
| 9 | Vizard Creator yearly | 2.22-3.06 |
| 10 | Klap Pro+ yearly | 2.34 |

Opus Clip: ₹4.48-9.27.

**Price caveat** (pricing.md): these rupee prices are profitable only on free AI/STT tiers. On the paid stack the
memo recommends, margin is **14-37% at the 3-clip shape and negative at 8 clips per 30 minutes**. There is room to
raise prices about 2x (to the memo's ₹0.67/min floor) and still be **25% below WayinVideo and 10% below Ssemble's
best annual rate**.

### 1d. Traction

| tool | users / usage claimed | money | Trustpilot | other ratings |
|---|---|---|---|---|
| Opus Clip | "Over 10 million creators and brands"; the same page also says 20M; 172M clips in the last year [OP11] | $30M (2024) + a SoftBank Vision Fund 2 round (2025, press: $20M at a $215M valuation); totals conflict, $50-79M [OP12] | 4.0 from 534, **20% one-star** [OP13] | G2 4.6 from ~118 (snip); Product Hunt 4.5 from 78 [OP16] |
| Captions / Mirage | 20M+ users, 250M+ videos [CA3][CA4] | $75M growth financing 2026-03-24, $175M+ total [CA4] | 4.5 from 584 [CA5] | – |
| HeyGen | 30M+ users [HG5] | $200M+ ARR (2026-06-25, company-reported) [HG5] | – | – |
| VEED | ~10M MAU (Sacra estimate) | $50M ARR, May 2026 (Sacra estimate) [VE4] | 4.3 from 3,971 [VE5] | – |
| Descript | – | ~$100M raised; 2025 revenue $55M (Sacra) [DE6] | 2.4 from 303 [DE5] | – |
| Vizard | "10 million+ creators & businesses" [VZ2] | unclear (~$3.5M incl. YC, unverified) | 4.7 from 2,522, but only 10 reviews in the last 12 months [VZ7] | G2 4.7 from 351-397 (snip) |
| Submagic | "4M+ creators" [SM2] | bootstrapped, $8M ARR by June 2025 (Latka interview) [SM7] | 4.5 from 867, 7% one-star [SM6] | G2 4.6-4.8 (snip) |
| Quso | "4M+ creators and businesses" [QU2] | $1.1M seed 2022, Bengaluru [QU5] | 1 review | – |
| Klap | 3.5M creators, 8.5M clips [KL1] | pre-seed 2025 (aggregators) | 4.0 from 71, 25% one-star [KL4] | – |
| WayinVideo | 5M+ creators, 190+ countries [WV2] | bootstrapped (Latka, snip) | 3.0 from 7 [WV5] | – |
| Ssemble | 3.4M+ clippers; 486,086 clips posted in Oct 2026 [SS2] | – | 3.5 from 40, 45% one-star [SS5] | 4.6 Google (own claim) |
| Spikes Studio | 1M+ users [SP2] | – | 2.3 from 18, 50% one-star [SP5] | – |
| Choppity | 500K+ users, 800K+ clips [CH2] | – | 3.3 from 16, 44% one-star [CH5] | – |
| Reap | 500k+ videos processed [RP2] | pre-seed tag on AppSumo (snip) | 3.8 from 2 | – |
| Kapwing | "35 million creators" [KA2] | $12.7M total (old data, snip) | 1.8 from 1,375 [KA4] | – |
| CapCut | – | ByteDance | 1.2 from 1,423, 88% one-star [CC8] | – |
| Munch Studio | renamed; clipper status unclear [MU2] | – | 1.8 from 41, 59% one-star [MU5] | – |
| Clouted (2026) | 100,000+ human clippers + AI [CL1] | $7M seed, 2026-05-20, led by Slow Ventures [CL1] | – | – |

**What this shows:**
- **Only four rivals are heavily funded:** Opus, Captions, HeyGen and VEED.
- **Submagic shows a bootstrapped route to $8M ARR.** It got there through an affiliate programme (30% lifetime
  share, snip [SM7]).
- **The mid-tier is beatable on trust.** Its review samples are small and harsh: 25-59% one-star at Klap, Spikes,
  Ssemble, Choppity, WayinVideo and Munch.

---

## 2. Table stakes we lack

**Rule:**
- **Table stakes:** a feature counts when **8 or more of the 11 direct clippers** in matrix 1a show it (✓ or ◐) on
  their own pages.
- **Near-stakes:** 6-7 of 11.
- **Upload size** is ranked by judgment, because most vendors don't publish a limit. Every one that does allows
  ≥1 GB (Opus, Vizard, WayinVideo, Reap, Kapwing 2-6 GB, Captions 10 GB, AI Video Cut 2-4 GB) [OP1][VZ1][WV1][RP1]
  [KA1][CA2][AV1].
- **Speed** is ranked from the speed table (section 4.1).

**Ranking:** by how much a user switching from Opus or Vizard would miss each one on day one. A feature that blocks
the first job outranks one that blocks the tenth.

| rank | gap | count | our state | why a switcher misses it | size |
|---|---|---|---|---|---|
| 1 | **Uploads of 1 GB or more** | every published limit ≥1 GB | 95 MB (Cloudflare free body limit; `scripts/deploy_site.ps1`) | 95 MB is about 7.5 min of 720p, under a minute of phone 1080p. Zoom and podcast files fail before the first job | M |
| 2 | **Direct posting + scheduler** (YouTube Shorts, Instagram Reels, TikTok, LinkedIn) | 10 / 11 both | publish package + zip, 3 suggested times per platform | the workflow ends in our app for every competitor; ours ends in a download folder | L |
| 3 | **Caption style choice** (presets, font, colour, highlight colour, position, size) | 11 / 11 | one style, on/off | the first thing users touch; "looks like my brand" | M |
| 4 | **Word captions in more languages** | 9 / 11 caption 25+ languages | English only; Hindi gets no word captions (deliberate: Sarvam is phrase-timed), and other languages get no captions | a Hindi or Spanish creator gets an uncaptioned Short | M-L (Hindi, needs a word-timed engine) / L (others) |
| 5 | **Brand kit beyond a logo** (fonts, colours, caption presets, intro/outro) | 9 / 11 | logo + custom memes | agencies and repeat users expect it | M |
| 6 | **Speed** | market "minutes" (section 4.1) | ~1x realtime per 3-clip job, rising with clip count, plus a serial queue | a 60-min podcast would take ~1 h before anyone else's job starts | M-L (section 4) |
| 7 | **Free tier that fits a real video** | not counted; Opus/Vizard 60/mo, Quso 75, WayinVideo 100 once, Reap 60/mo | 10 min or 10 Shorts once, 10-min source cap | a user can't try us on their own median 20-30 min video | S (but see roadmap item 6) |
| 8 | **Prompt / topic clip search** | 7 / 11 (near) | none | "give me the bits about pricing" is how podcasters and agencies brief | S-M |
| 9 | **Text-driven editing** (pick a transcript range to make your own clip; delete words) | 7 / 11 (near) | trim + caption text + hook re-render | users fix AI misses by hand; we can only trim | M |
| 10 | **Virality score shown + ranking** | 6 / 11 (near) | computed in `moments.py`, returned by the API, never displayed (grep of all `saas/web`) | users triage 10-20 clips by score; cheap for us since it exists | S |
| 11 | **1:1 / 4:5 / 16:9 output** | 6 / 11 (near) | 1080x1920 only | LinkedIn, X and Instagram feed posts | M |
| 12 | **Team seats / workspaces** | 7 / 11 (near) | none | agencies | L |
| 13 | **Webhooks / Zapier / n8n for the API** | 5 / 11 | none | API buyers poll today; Ssemble, Reap and WayinVideo push | S |
| 14 | **4K export** | 6 / 11 | 1080p | Studio-tier buyers with 4K sources | M |

Not table stakes by the rule:
- emoji and keyword highlights (3 verified);
- dubbing (3);
- native mobile apps (3);
- post analytics (4);
- Chrome extension (1).

They are worth having later, but no switcher leaves over them alone.

---

## 3. Where we can win

### W1. Price, and credits that never expire
- **Evidence:** section 1c. Our best plan is 72-76% below the cheapest annual competitor and 97% below Opus Pro
  monthly.
- **The complaint it answers.** Billing is the most frequent complaint theme across 12+ tools:
  - Opus: "16 emails to cancel and they're still trying to charge me" (2026-09-25) and "automatically renewed
    without my active consent" (2026-07-28) [OP13].
  - Munch: charged $48 after cancelling the same day [MU5].
  - Ssemble: charged "$213 via a completely canceled MasterCard" [SS5].
  - Vizard: "no way to ever get a refund for your leftover credits" [VZ7].
  - Descript: "sneaky renewal process with no warning" (2026-11-27) [DE5].
  - VEED: a yearly renewal charged without a refund [VE5].
  - Captions: "refused to refund for last 4 months" [CA5].
  - WayinVideo: "will not let you unsubscribe or delete the account" [WV5].
- **How to claim it:**
  - Lead with packs that never expire ("no subscription needed") and make the plans secondary.
  - Show the renewal date and a one-click route to BMC's cancel page in-app (Google-only mode sends no email, so the
    reminder must be in-app).
  - Keep `POST /api/me/delete` self-serve. Opus users complain there is no in-app account deletion [OP13].
- **Do not claim:**
  - "cheapest on the internet": Vizard's upper tiers are still unpriced on its own page [VZ1];
  - "no billing problems": BMC handles renewals, not us.
- **Risk:** these prices sit below the paid-stack cost (section 1c caveat). The wedge lasts as long as the free
  tiers do, unless prices move toward ₹0.67/min.

### W2. Honest metering and support
- **The complaint it answers.** Credits burned on bad or failed output is the second-largest billing-adjacent theme:
  - Opus credits back only failed or >90-minute jobs [OP5]; a user "paid credits each time until the audio was
    corrected" [OP13].
  - Descript: "Burned through 800 credits … on a short reel" [DE5].
  - Kapwing: a job "stopped mid way and then asked for 800 more" [KA4].
  - Choppity: fixing an error means paying again [CH5].
- **Support is the third theme:**
  - Opus: "still haven't received a response from a human", and chat stuck behind its AI assistant [OP13].
  - Submagic: no live support on Sundays [SM6].
  - WayinVideo: no email or phone [WV5].
- **What we already have:**
  - failed or cancelled jobs refund automatically (CONTRACT, Billing; `policies-draft.md`);
  - the estimate shows the exact credit cost before reserving (`POST /api/jobs/estimate`);
  - a job tells the customer when fewer clips met the bar;
  - 5 free re-renders per clip.
- **How to claim it:**
  - publish the refund rules in plain words on the pricing page;
  - add a one-tap "this clip is unusable" button that refunds that clip's share, capped per month (S);
  - show the queue position and ETA honestly (section 4).
- **Do not claim** 24/7 human support from a one-person company.

### W3. Hindi, Hinglish and India
- **Evidence:**
  - Opus's help centre says "OpusClip does not support Hindi at this time" [OP9], and Opus has no right-to-left
    languages either [OP19].
  - CapCut has been blocked in India since 2020 [CC6], and TikTok is still blocked [TT2]. The strongest free
    clippers elsewhere are unavailable in India.
  - Submagic writes Hindi in Devanagari only, with "no Hinglish option" [SM8].
  - Descript's Hinglish request has **400 votes**, open since 2022-11-18. An April 2026 comment: "our decision to
    commit to an annual subscription depends on this feature" [DE4].
  - Reap claims Hinglish and romanised Urdu [RP2]. Reap's own benchmark says it alone supports Roman-script captions
    [RP4], a vendor claim.
  - No clipper checked takes UPI. The only UPI checkout found in the space is FluxNote, which is not a clipper [FX2].
  - Submagic is the only big clipper showing INR prices [SM1].
- **The free baseline:**
  - YouTube Studio suggests clips in Hindi and in India, and since 2026-11-12 turns 16:9 segments into vertical
    Shorts [YT1][YT2].
  - Its framing is a blurred crop, not face tracking [YT1].
  - It works only on videos already on your channel, and posts nowhere else.
- **We beat it on:**
  - framing, edit and B-roll;
  - volume (up to 20 clips a job);
  - Instagram and TikTok copy;
  - sources that aren't on YouTube.
- **What we must ship to own it:**
  - Hindi word-level captions. Today Hindi gets hook + summary lines only (`standalone.py:257`).
  - A Hinglish (romanised) caption option.
  - B-roll for Hindi clips.
  - A UPI checkout when a payment provider allows it. BMC takes cards through Stripe.
- **Next languages:** Sarvam already dubs into 12 Indian languages [SV1], and its STT is our Hindi engine. Tamil,
  Telugu, Bengali and Marathi moment-finding was not verifiably offered by any clipper found. That is an open lane,
  but each script needs a font with its glyphs (`app/transformers/fonts.py`).

### W4. Edit quality on talking-head video
- **The complaint it answers.** Clip selection is the fourth theme:
  - Opus users quoted from Reddit: "you didn't use the good parts"; it misses "nuance, comedic timing, or sarcasm";
    "low-scoring clips performed way better than the supposed 'winners'" [OP14].
  - In ScaleReach's paid test of Opus (ScaleReach is a competitor), 47 of 76 clips were publishable, 10 unusable, and
    4 of 11 B-roll inserts were "contextually wrong". The best real performer scored 64 and the weakest 87 [OP15].
  - Opus framing: "Now, the framing its normally wrong" [OP16].
- **What we have:**
  - sentence-numbered picks, so no cut lands mid-sentence;
  - a payoff check;
  - an edit pass that drops weak sentences and filler;
  - B-roll shown to a vision judge with the spoken words, and never used unjudged;
  - burned-in-caption detection, so words are never doubled.
- **YouTube's July 2026 inauthentic-content clarification** demonetises content "made with a template" [PL5]. Varied,
  meaning-driven edits are a monetisation argument, not just taste.
- **How to claim it:**
  - run a public side-by-side: the same 5 sources through Opus, Vizard and us, with the publishable-clip rate scored
    the way ScaleReach did;
  - publish the method;
  - let viewers judge.
- **Do not claim** a win before measuring it. The owner's own logs show 21% of jobs delivered fewer clips than asked,
  and 8 of 12 English runs lost B-roll to AI-judge failures (costs-and-pricing.md §1). Those were CLI failures the
  API path should remove, but that is unmeasured.

### W5. Developer and volume pricing (API + MCP)
- **Evidence:**
  - MCP is offered by Opus (Pro), Quso (every plan), Reap, Ssemble, Choppity, WayinVideo and Riverside (Grow)
    [OP1][QU1][RP2][SS3][CH3][WV2][RV1], so it is table stakes, not a differentiator.
  - API prices are where buyers get over-charged:
    - Klap: $0.228/min [KL3];
    - HeyGen: up to $0.70/min [HG4];
    - Submagic API packs: ₹8.68-13/min [SM1].
  - Our API costs the plan's own credits: ₹0.21-0.40/min.
- **Who buys this way:**
  - Clipping-for-hire networks are a fast-growing 2026 segment. Clouted raised a $7M seed for 100,000+ human
    clippers [CL1]; Content Rewards had 707 live campaigns at a median ~$1.09 CPM [CR1].
  - Opus and Reap now publish guides for those clippers [CR1].
  - These buyers process volume and pay per minute.
- **What's missing to win them:**
  - webhooks (gap 14);
  - batch submit;
  - prompt search through the API (gap 9).

### W6. Instagram and multi-platform copy where YouTube Studio stops
YouTube Studio's free tool posts only to the creator's own YouTube channel [YT1]. Our per-clip package already writes
copy for YouTube, Instagram Reels and TikTok, with platform limits and three posting slots each (CONTRACT, Jobs). That
is a real reason to pay in India, where Instagram is the main short-video app and TikTok is absent, once direct
Instagram posting lands.

---

## 4. Capacity reality

### 4.1 What users expect

| tool | advertised | measured or reported | paid speed tier |
|---|---|---|---|
| Opus | "1h long-form content … 25 on-brand shorts in under 10 minutes" [OP10] | 54m43s → **15m47s** for 38 clips [CH4]; 90 min → ~25 min to first clip on Pro [RP4]; jobs over 90 min get credits back [OP5] | Free → Starter → Pro → Dedicated enterprise queue [OP1] |
| Choppity | "5-15 minutes, depending on length" [CH2] | 54m43s → **5m56s** for 28 clips (its own test) [CH4] | – |
| Reap | "First clips in 4–5 minutes" from 90 min [RP2] | testimonial: 40 min → "within 10 min" [RP2] | Faster / Priority / Dedicated [RP1] |
| Vizard | – | 90 min → ~10 min to first clip [RP4] | Fast / Faster [VZ1] |
| Submagic | "ready in minutes" [SM2] | 90 min → 8-12 min [RP4] | – |
| Klap | "a matter of minutes" [KL2] | 90 min → ~15 min [RP4] | – |
| VEED | "5-10 minutes" upload to export [VE3] | 90 min → 10-12 min [RP4] | – |
| Descript | – | 90 min → ~20 min [RP4] | – |
| Riverside / Captions | "in seconds" / "instantly" [RV2][CA2] | – | – |

All measured rows are vendor-run tests, each favouring the tester's tool.

**What users expect:**
- first clips within **5-15 minutes** of a one-hour source;
- the whole set within **~0.1-0.3x the source length**;
- paid "faster" lanes are an accepted norm.

### 4.2 What we deliver
- **The promise.** The site says "About 20 to 30 minutes for a typical video and three Shorts, longer if others are
  ahead of you" (`edge/public/index.html`).
- **Measured on the owner's 2012 i5 laptop:**
  - medians of **1,505 s (English) and 1,124 s (Hindi)** for a ~23-minute source with 3 clips (costs-and-pricing.md §1);
  - that is **~0.8-1.1x realtime**, 4-10x slower than the market per source minute;
  - jobs run serially (`worker_concurrency = 1`).
- **Time grows with the number of clips, not the source length.** Each English clip takes ~244 s. A 15-clip job
  would run ~60 min of clip work on top of ~9 min of fetch and pick, while rivals return 20-38 clips in 6-16 min
  [CH4] (derived).
- **Where the time goes** (per job):
  - **~230 s** downloading and transcribing (network-bound);
  - **~300 s** waiting on the AI CLIs;
  - **~105-244 s per clip**, of which ~120 s is the render itself.

  The SaaS path calls AI through the API, which should remove most of the CLI wait. That is unmeasured.
- **Daily capacity:**
  - The laptop is available ~12 h a day, so **29-38 jobs a day, ~700-880 source minutes**.
  - That is roughly 21-26k source minutes a month: ~20 fully used Creator plans, more at typical partial use.
- **Queue math:**
  - A launch spike of 20 jobs in an hour means the 20th waits **~6-8 hours**.
  - Opus refunds jobs that take over 90 minutes [OP5]. Our 4th queued job would already pass that.
- **The first ceiling is not rendering.** On the zero-budget stack, Groq's free LLM tokens cap us at **~19 free
  signups a day**, and its free Whisper allowance at 480 audio-minutes a day (costs-and-pricing.md §9.5). Raise those
  first (Groq paid Whisper $0.04/h, Claude Haiku 5.5 API, per the memo's spending order). Render capacity is the
  second ceiling.

### 4.3 Fix the wait before buying boxes ($0)
1. **Two lanes on one machine.**
   - A fetch/AI lane downloads, transcribes, picks moments and fetches B-roll for job N+1 while a render lane encodes
     job N.
   - The fetch/AI lane is network- and API-bound and uses little CPU, so on a 2-core laptop this should give about
     1.5-2x throughput (derived, not measured).
   - It needs two worker processes, because the clipper applies its options as process-wide settings under a lock
     (one run per process, CONTRACT clipper seam).
   - Touches `saas/jobs/worker.py`, `saas/jobs/engine.py` and `app/clipper/standalone.py`, which would be split into
     a plan step and a render step.
2. **Stop wasted work** (already in the memo's pipeline list):
   - no Deepgram-then-Sarvam double pass for Hindi;
   - API AI instead of the CLIs;
   - B-roll capped at 6 cutaways per clip.
3. **Stream first clips.** Deliver clip 1 the moment it renders. The job page already polls per job. "First clip in
   ~10 minutes" is a promise we can keep sooner than "all clips in 10".
4. **Honest ETA.** Show queue position and an estimate on the job page and in the estimate response.

### 4.4 Cheapest credible extra capacity (2026 prices)

**Assumptions:**
- One typical job ≈ 51 box-seconds on an 8-core Zen 4 ≈ **820 vCPU-seconds** of render-only CPU, at 1 GiB per vCPU.
- 1,000 source minutes = 43.5 jobs.
- Render-only: the worker receives excerpts and the edit plan, and makes no downloads or AI calls. A full job on a
  cloud worker costs 2-3x more, because it sits waiting on downloads and APIs.

| option | price | free allowance | $/job | fit | src |
|---|---|---|---|---|---|
| SaladCloud CPU (batch) | $0.005/vCPU-h + $0.001/GB-h, per second | none ($5 prepaid minimum) | **$0.0014** | interruptible; **residential node IPs** (might take YouTube downloads; untested); card needed | [X1][X2][X3] |
| Hetzner CPX42 (8 vCPU, shared) | €0.0953/h, €59.49/mo cap | 20 TB traffic | $0.0030 if kept busy | predictable; datacenter IP | [X5] |
| AWS Fargate Spot | up to 70% off $0.000011244/vCPU-s | – | ≥ $0.0031 | 1-min minimum | [X6] |
| DigitalOcean 8 vCPU | $0.14286/h, per-second billing from 2026 | – | $0.0041 | 60-s minimum | [X9] |
| **Modal** (preemptible functions) | $0.0000131 per physical core-s + $0.00000222/GiB-s | **$30/month credit** (Starter) | $0.0072 ($0.0126 region-pinned) | **≈2,400-4,100 free render-only jobs a month (≈55-96k source min)**; whether a card is required is disputed | [X11][X12] |
| Railway | $0.00000772/vCPU-s + $0.00000386/GB-s | $5 trial; Hobby $5/mo includes $5 | $0.0095 | free plan capped at 1 vCPU / 0.5 GB | [X13] |
| Google Cloud Run Jobs | $0.000018/vCPU-s + $0.000002/GiB-s | 240k vCPU-s + 450k GiB-s a month | $0.0164 | ≈290 free jobs/mo; tasks up to 168 h; billing account needed | [X16][X17] |
| AWS Lambda (10 GB ≈ 5.8 vCPU) | $0.0000166667/GB-s | 400k GB-s a month | $0.0236 | ≈280 free jobs/mo; 30-min timeout; 10 GB `/tmp`; ffmpeg fits | [X22][X24] |
| Cloudflare Containers | $0.000020/vCPU-s + … | needs Workers Paid ($5) | $0.0228 | 4 vCPU max; not on the free plan | [X21] |
| Hetzner AX42 (dedicated, 16 threads) | €99/mo + €49 setup ≈ $109 | – | ~$0.0043 at 50% load | costs-and-pricing.md §2.3; availability not re-checked today | memo [S14] |

**Ruled out:**
- **GitHub Actions:** its terms forbid "serverless application" use and work unrelated to the repository
  (costs-and-pricing.md §9.1 [S43]).
- **Google Colab:** forbids "media serving, or other web services" [X32].
- **Kaggle:** limited to "personal and internal, non-commercial purposes" [X33].
- **Lightning.ai's free Studio:** built for students and hobbyists, restarts every 4 h [X31].
- **RunPod, Vast.ai, Akash:** publish no CPU-only price [X25-X29].
- **Oracle Always Free:** card required; reclaimable [memo S58].

**Startup credits for a solo founder with no company:**
- AWS Activate Founders, $1,000 (requires a paid-tier account; no registration requirement stated [X34]). The most
  reachable.
- AWS new-account credits up to $200 for 6 months [X23].
- Cloudflare for Startups needs an incorporated company [X37]. Ineligible.
- Modal for Startups needs VC funding [X38]. Ineligible.

### 4.5 Recommendation and monthly cost

| stage | trigger | what | cash per month |
|---|---|---|---|
| **0. now** (beta, ≤ ~30 jobs a day) | – | two lanes on the laptop (two processes); streamed first clip; honest ETA; R2 for uploads and clips (needs PayPal on file, stays inside 10 GB free) | **$0** |
| **0b. days 31-60** | after roadmap item 13 (render-from-plan seam) | Modal Starter credit for render-only bursts, fed excerpts through R2 | **$0** cash (inside the $30 credit) |
| **1. first revenue** | queue p90 > 30 min on most days, or the laptop is off for long stretches | one always-on Hetzner box as a second render + faster-whisper worker: CX33 (€8.99 ≈ $9.90, out of stock 2026-11-30 [X42]) or CPX32 (€30.49 ≈ $33.50 [X5]); downloads stay on the home IP. Alternative: one SaladCloud 4-vCPU node ($17.52/mo), the only option that might also take YouTube downloads (residential IP, untested, interruptible) [X1][X3] | **~$10-35** |
| **2. scale** | queue p90 > 10 min, or burst spend > ~$110/mo (≈150-350k source min/mo) | Hetzner AX42 (or equivalent), as memo §2.3 | **~$109** (+$54 once) |

**Engineering this needs** (sized in section 5):
1. **A pull-based render API.** The memo already plans for the laptop to poll the Worker for jobs; remote workers
   poll the same way.
2. **A render-from-plan step.** `rerender_clip` already renders from a manifest bundle "with no network call and no
   AI call" (CONTRACT, editing seam). First renders should use the same path, so a remote worker needs only the
   excerpt, its assets and the plan.
3. **Excerpts through R2, never the full source.** A 3-clip excerpt bundle is about 19 MB, against 290 MB for the
   source [X39 notes].
4. **Keep yt-dlp on the home IP.** YouTube's bot check hits datacenter IPs [X39]. A request without a PO token "can
   fail with HTTP 403 or get the account or IP blocked" [X40].

---

## 5. Roadmap to parity-plus (30 / 60 / 90 days)

Sizes:
- **S** ≤ 2 days;
- **M** ≤ 1 week;
- **L** > 1 week or blocked on a third party.

Every filter-graph change needs the `slow` tier of `tests/test_clipper_render.py`.

### Days 0-30: unblock the first job, and close the cheap gaps

| # | item | size | closes | files and modules | notes |
|---|---|---|---|---|---|
| 1 | **Direct-to-R2 multipart uploads** (presigned parts from the edge Worker, browser uploads straight to R2, the laptop pulls the file): lifts the 95 MB cap to 2-10 GB | M | gap 1 | `edge-app/src/index.js` + a new presign route, `saas/jobs/uploads.py`, `saas/jobs/storage.py`, `saas/web/static/js/app-new.js`, `scripts/saas_export_static.py` (FAQ number) | needs R2 activated (PayPal); keeps the Cloudflare video clause (clips are served from R2, not the tunnel) |
| 2 | **Hindi word-level captions** (Groq whisper-large-v3 or Sarvam word timing on clip windows; `timed` true for `hi`), plus a Hinglish romanised option | M-L | gap 4, W3 | `app/clipper/standalone.py` (`timed = language != "hi"`), `transcribe.py`, `whisper_stt.py`, `sarvam.py`, `captions.py`, `produce.py`, `app/transformers/fonts.py` | Hindi is uncaptioned on purpose today: Sarvam times by the phrase (`app/clipper/job.py` comment). Needs a word-timed engine (Groq Whisper word timestamps on Hindi, untested); measure sync on the owner's 32 Hindi runs before shipping |
| 3 | **Show the virality score**, sort clips by it, show the AI's one-line "why" | S | gap 10 | `saas/jobs/service.py` (clip object already has `score`), `saas/web/static/js/app-job.js`, `app-clips.js`, `templates/app/job.html` | label it "our estimate"; competitors' scores don't predict well [OP15] |
| 4 | **Prompt / topic search** option ("clips about X") on the web form, API and MCP | S-M | gap 8 | `saas/jobs/service.py` (options model), `saas/jobs/api_v1.py`, `saas/mcp/server.py`, `app/clipper/moments.py` (`_speech_prompt`), `standalone.clip_to_directory` signature, `docs/saas/CONTRACT.md`, `docs/saas/MCP.md` | moments still sentence-bounded |
| 5 | **Caption style presets** (4-6: font, colour, highlight colour, case, size, position) chosen per job and in the editor | M | gap 3 | `app/clipper/captions.py` (`build_ass`, `_caption_events`), `app/clipper/editor.py` (spec `captions.style`), `saas/jobs/editor.py`, `saas/web/static/js/editor/panels.js`, `tests/test_clipper_render.py` | keep libass (an apostrophe can't break it) |
| 6 | **Bigger free trial**: 30 source minutes or 10 Shorts once, with a 30-min source cap | S | gap 7 | `saas/billing/seed_catalog.json` (free plan features), `docs/saas/CONTRACT.md`, site copy | reverses the owner's 10-min decision and draws on Groq's free quota, the first ceiling (section 4.2): ship only once Groq's paid Whisper tier is on (memo cost ~$0.045 per signup on the paid stack) |
| 7 | **Two-lane worker + streamed first clip + queue ETA** | M | gap 6, W2 | `saas/jobs/worker.py`, `saas/jobs/engine.py`, `app/clipper/standalone.py` (plan/render split), `saas/jobs/service.py`, `saas/web/static/js/app-job.js` | the $0 capacity win (section 4.3) |
| 8 | **Outbound webhooks** (`job.done`, `job.failed`) for API keys | S | gap 13, W5 | `saas/models/jobs.py`, `saas/jobs/worker.py`, `saas/jobs/api_v1.py`, `saas/auth/keys.py`, `saas/jobs/ssrf.py` (target-URL checks) | HMAC-signed, retried |
| 9 | **Unusable-clip refund button** + plain-words refund rules on the pricing page | S | W2 | `saas/jobs/routes.py`, `saas/billing/ledger.py`, `saas/web/templates/app/job.html`, `docs/saas/policies-draft.md` | capped per month |

### Days 31-60: posting, formats and burst capacity

| # | item | size | closes | files and modules | notes |
|---|---|---|---|---|---|
| 10 | **Direct YouTube Shorts posting + scheduling** (the customer's own OAuth, `youtube.upload` scope, schedule from the existing slots) | L | gap 2 | new `saas/publish/` (OAuth, tokens, queue), patterns from `app/publishers/youtube_publisher.py`, `saas/jobs/schedule.py`, `saas/jobs/package.py`, `saas/web/templates/app/clips.html`; CONTRACT's "No auto-posting" line changes | default quota is now 100 `videos.insert` a day per project [PL1]; uploads from unverified projects aren't forced private [PL2]; Google OAuth app verification of the sensitive upload scope is likely before >100 users (unverified) |
| 11 | **Instagram Reels posting** (Graph API, Business/Creator accounts) | L | gap 2, W6 | `saas/publish/instagram.py` (new) | needs Meta app review (unverified timeline); India's main short-video app |
| 12 | **1:1 / 4:5 / 16:9 output** | M | gap 11 | `app/clipper/render.py` (`WIDTH, HEIGHT` become per-job), `captions.py` (`framed_layout` bands), `standalone.py`, `saas/jobs/service.py` options | slow-tier tests |
| 13 | **Render offload**: render-from-plan bundles to Modal (bursts) via R2, pulled by job API | L | gap 6 | `app/clipper/standalone.py` / `produce.py` (emit a plan bundle), `app/clipper/editor.py` (`rerender_clip` path for first renders), `saas/jobs/worker.py` (pull API), new `scripts/saas_render_worker.py` | never yt-dlp off the home IP; never GitHub Actions |
| 14 | **Transcript-driven clips**: pick a sentence range in the transcript to make a custom clip; delete words from a clip | M | gap 9 | `saas/jobs/editor.py`, `app/clipper/standalone.py` (moment from a user range), `app/clipper/editor.py` (spec `cut_words`), `saas/web/static/js/editor/timeline.js` | reuses the cached transcript |
| 15 | **Brand kit v2**: brand fonts, colours, default caption preset, intro/outro card (overlaid, never appended, so the first second stays content) | M | gap 5 | `saas/jobs/brand.py`, `app/clipper/render.py`, `captions.py`, `saas/web/templates/app/brand.html` | the intro cost is why the owner pipeline has no bumper |
| 16 | **B-roll for Hindi clips** (AI names subjects in English for the stock search) | S | W3 | `app/clipper/produce.py` (stock only when `timed`), `app/clipper/edit.py`, `broll.py` | after item 2 |

### Days 61-90: parity-plus

| # | item | size | closes | files and modules | notes |
|---|---|---|---|---|---|
| 17 | **More caption languages**: Spanish, Portuguese and Indonesian via Groq Whisper word timing; Tamil, Telugu, Bengali and Marathi via Sarvam with Noto fonts | M-L | gap 4, W3 | `transcribe.py`, `whisper_stt.py`, `sarvam.py`, `moments.py` (prompts per language), `app/transformers/fonts.py`, `captions.py` | font coverage decides which scripts ship |
| 18 | **TikTok posting** | M + audit | gap 2 | `saas/publish/tiktok.py` (new) | unaudited apps post private-only, 5 users a day [PL3][PL4]; blocked in India, so it matters for global users only |
| 19 | **Post analytics** for posted Shorts (views, likes, retention), feeding the score | M | near gap | `saas/publish/`, patterns from `app/growth/collect.py` | reading through the customer's own token only |
| 20 | **Team workspaces** (shared credits, roles) | L | gap 12 | `saas/models/core.py`, `saas/auth/`, `saas/billing/ledger.py`, `saas/web/templates/app/settings.html` | Studio plan already advertises seats in the memo |
| 21 | **Emoji / keyword highlight** caption style | S-M | near gap | `captions.py` (colour on keywords; emoji needs a colour-emoji font in libass, so test first), `moments.py` | currently emoji are stripped on purpose |
| 22 | **4K export** for 4K sources (Studio) | M | gap 14 | `render.py`, `app/clipper/ingest.py` (downloader caps at 720p) | ~4x CPU per clip; price it in |
| 23 | **Dubbing add-on** (Sarvam, ₹40 per source minute per language) | M | near gap | new `app/clipper/dub.py`, billing as separate credits | expensive relative to our ₹0.30/min, so sell it separately |
| 24 | **Public quality benchmark** (W4): the same 5 sources through Opus, Vizard and us | S | W4 | marketing site (`saas/web/templates`), `docs/saas/` | only publish after items 2, 5 and 7 |
| 25 | **Second always-on render box** when stage-1 triggers fire | S (ops) | gap 6 | `scripts/saas_render_worker.py`, `docs/saas/go-live.md` | $10-35/mo |

---

## 6. Corrections for our own docs
- **`CLAUDE.md` (Growth loop / multiple channels):** "the Data API gives ~6 uploads/day per project" looks out of
  date. Google's own pages now give `videos.insert` its own bucket of 100 calls a day per project at 1 unit each
  [PL1][PL2]. That was read twice with different prompts, but from a single source, and it reverses a long-standing
  rule. **Recheck in the Google Cloud console before editing.** It touches `doctor`'s warning about
  `uploads_per_day` above 6.
- **`costs-and-pricing.md` §3:**
  - WayinVideo's API is pay-as-you-go, with no plan needed [WV4].
  - The "Black Friday" annual prices may be standing [WV1].
  - Ssemble belongs in the table [SS1].
  - Munch is no longer a self-serve clipper [MU2].
  - Vizard Creator annual is second-hand at $14.50-20 [VZ4].
  - Opus's annual price is no longer shown on its own page [OP1].

---

## Appendix A. What doomscroller actually has (verified in code, 2026-11-30)

Read from the `saas-launch` worktree:
- `saas/billing/seed_catalog.json`, `saas/config.py`, `saas/jobs/service.py`, `saas/jobs/probe.py`;
- `app/clipper/standalone.py`, `produce.py`, `render.py`, `captions.py`, `edit.py`, `moments.py`;
- `docs/saas/CONTRACT.md`, `docs/saas/MCP.md`, `docs/saas/policies-draft.md`, `docs/saas/pricing.md`;
- `edge/public/index.html`, `scripts/deploy_site.ps1`;
- the live marketing site.

**Output and layout**
- **Output:** 1080x1920 at 30 fps only (`render.py`: `WIDTH, HEIGHT = 1080, 1920`). No 1:1, 16:9 or 4:5, no 4K.
- **Layouts:** `framed` (default; a wide source centred over a zoomed, dimmed copy of itself, with speaker-focus zoom
  on the face that moves) and `fill` (crops that follow faces per cut). No split-screen.

**Moment finding**
- The AI picks whole sentences by number and scores each 0-100 (`moments.py`). The score is in the API clip object
  but in no app template or script.
- No prompt or topic input.
- 1-20 clips (free 5, Creator 10, Pro 15, Studio 20), each 15-90 s.

**By language**
- **English:**
  - word-level captions in one house style (ASS/libass);
  - AI hook overlay;
  - an edit pass that removes filler and stutters (`edit.droppable_indices`) and cuts pauses;
  - B-roll from Pixabay/Pexels, judged by a vision model;
  - memes on reaction beats;
  - synthesised and CC0 SFX.
- **Hindi:**
  - transcribed by Sarvam and moments picked;
  - but `timed = language != "hi"` (`standalone.py:257`), so **no word captions**, only hook + summary lines;
  - no B-roll (`produce.py` attaches stock only when `timed`);
  - clips capped at 30 s.

  The live site says "no word captions yet".
- **Other languages:** clipped on motion, loudness and cuts, with no captions.
- **Emoji:** stripped from AI text, because libass would draw them as boxes (`moments.py:213`).

**Editing and brand**
- **Editor:** re-renders from a spec:
  - trim;
  - caption text edits;
  - hook text;
  - logo corner and scale;
  - meme placement;
  - SFX, music and B-roll toggles;
  - music volume.

  It is not a timeline or transcript editor. 5 free re-renders per clip, then 1 credit each.
- **Brand kit:** logo + custom memes. No fonts, colours, caption presets or intro/outro.
- **Music:** the SaaS default is an empty folder, so the bed is synthesised (CONTRACT, clipper seam).

**Publishing:** none. Each clip gets a publish package: YouTube Shorts / Reels / TikTok copy within platform limits,
3 suggested local posting times per platform, and a zip.

**Inputs**
- Links from the allowlist (`allowed_source_domains`): YouTube, Vimeo, Twitch, Loom, X, TikTok, Instagram, Facebook,
  Google Drive, Dropbox, Rumble, Kick. yt-dlp's default extractors run, minus the generic one. Zoom is not on the
  list.
- Uploads: 2,048 MB in config, **but the beta edge caps them at 95 MB**, Cloudflare's free request-body limit
  (`scripts/deploy_site.ps1`, site FAQ).
- Longest source: 10 min free, 120 Creator, 180 Pro, 240 Studio.

**Platform**
- API (`/api/v1`) and MCP (9 tools) on every paid plan.
- No outbound webhooks, Zapier, teams or seats, Chrome extension, or native app.

**Speed**
- The site says "About 20 to 30 minutes for a typical video and three Shorts".
- Measured medians: 1,505 s (English) and 1,124 s (Hindi) per ~23-min, 3-clip job.
- `worker_concurrency = 1`; Studio gets the priority queue.

**Pricing** (rupees only, CONTRACT):
- free: 10 Shorts or 10 source minutes once, watermarked;
- packs: ₹99 / 250, ₹349 / 1,000, ₹1,499 / 5,000 min;
- plans: Creator ₹299/mo (1,000 min), Pro ₹799 (3,000), Studio ₹2,499 (10,000); yearly = 10x monthly.

Payment goes through Buy Me a Coffee (card via Stripe; no UPI).

**Refunds** (`policies-draft.md`):
- failed or cancelled jobs return credits automatically;
- clips that are wrong on our side get credits back;
- purchases are final;
- billing mistakes are corrected (no money refunds: owner, 2026-12-01).

---

## Re-check 2026-12-02

Every source the website cites (`saas/web/content.py` SOURCES) was fetched again on 2026-12-02 for the truth audit.
The site's comparisons now give each tool's whole price range, yearly billing included, and the home page's chart
adds the three cheapest clippers that have no comparison page. What changed, and what the site says now:

- **Opus Clip [OP1].** The pricing page shows yearly billing again: Pro "$ 14.5 USD /mo", "$ 174 billed annually
  3600 credits over 12 months", so $174 / 3,600 = **$0.048** a minute, **₹4.48**. The site had shown only the monthly
  $0.097 to $0.100; its lowest is now $0.048. Free: "60 credits per month", "Has watermark". Captions "in 20+
  languages" on the pricing page, "over 25 languages" in help [OP4]. Hindi: "OpusClip does not support Hindi at this
  time" [OP9], unchanged.
- **Opus Clip refunds.** [OP8]'s first page answers 404. Help now says a Pro user who "haven't downloaded any clips
  yet, you can refund your project", "up to 14 days after" [OP20]; failed jobs and jobs over 90 minutes still get
  credits back [OP5]. The site no longer says "no refund window"; Opus is ahead on refunds.
- **Quso [QU1][QU4].** Yearly prices are still on the page on 2026-12-02, under a "Black Friday: 50% off yearly plans"
  banner that says it "Ends Dec 1, 11:59 PM IST": Lite "$174 /year", Essential "$234 /year", Growth "$294 /year" =
  $24.50 a month for 600 credits = **$0.041**, **₹3.78**. The site's range is now $0.041 to $0.29. The terms now say
  "Payments are non-refundable": the site says "No refunds" (was "at its discretion").
- **Vizard [VZ1][VZ6].** Free: "60 credits/month", "No watermark", "Export in 720p"; uploads "1GB" free, "30GB" paid;
  length "60 mins" free, "10 hours" paid; "Publish 6 social account". Refunds: within 7 days of purchase and only for
  unused services (help page dated 2025-02-26), not "case by case".
- **Klap [KL1][KL3].** Unchanged: yearly Basic $14.50, Pro $39.50, Pro+ $94.50 a month; "1 video" free; 3-hour
  sources; 99+ languages; the API at $0.44 / $0.32 / $0.48.
- **Submagic [SM1][SM2][SM5].** Unchanged: ₹799 / ₹1,999 / ₹5,999 a month, yearly ₹666 / ₹1,666 / ₹4,999; 5 / 15 / 37
  long videos; 118 languages; "we do not offer refunds".
- **2short.ai [TS1][TS2].** Unchanged: $9.90 / $19.90 / $49.90 a month for 5 / 15 / 50 hours, monthly only; 15 to 30
  free minutes; 26 caption languages listed; links from YouTube, Google Drive and public URLs.
- **CapCut [CC1][CC6][TT2].** The tool page no longer gives a language count ("captions in various languages"), so the
  site drops "up to 20 languages". The block in India since 2020 is unchanged in both reports.
- **The cheapest per minute [SS1][WV1][RP1]**, now on the home page's chart, all still on their own pages: Ssemble
  Business "$24 per month ($288/year)", "1,800 video credits per year", "Each credit covers up to 20 minutes", so
  **₹0.74** a minute at full use; WayinVideo Pro "$ 9.58 / month Billed yearly", "12,000 credits/year", "1 credit
  processes 1 min", **₹0.89** (still under a "65% OFF" yearly label); Reap Creator "$ 9.99 /month", "$119.88 billed
  annually", "Up to 10 hours/month", **₹1.54**. Doomscroller's cheapest pack is ₹0.30 and its Studio plan ₹0.25.

Not re-checked, and not cited by the site: every other tag in this memo.

## Sources

All read **2026-11-30** unless noted. Kind in brackets.

**FX**
- [FX1] FRED DEXINUS, 92.67 on 2026-11-20 — https://fred.stlouisfed.org/series/DEXINUS (own)

**Opus Clip**
- [OP1] https://www.opus.pro/pricing (own)
- [OP2] https://help.opus.pro/docs/article/plans-and-credits (own)
- [OP3] https://help.opus.pro/api-reference/overview (own, via search)
- [OP4] https://help.opus.pro/docs/article/video-languages-supported ; https://help.opus.pro/docs/article/filler-word-recognition (own, via search)
- [OP5] https://help.opus.pro/docs/article/why-did-my-task-fail-or-processing (own)
- [OP6] https://apps.apple.com/app/id6743615403 ; https://play.google.com/store/apps/details?id=pro.opus.clip ; https://help.opus.pro/docs/article/android-app-supported-unsupported-features (own)
- [OP7] https://www.castmagic.io/blog/opus-clip-pricing (2nd, says it was verified 2026-08-20)
- [OP8] https://help.opus.pro/docs/article/downgrading-and-cancelling ; https://help.opus.pro/docs/article/delete-project-refund (own, via search; the first page answered 404 on 2026-12-02, so the site no longer cites OP8)
- [OP9] https://help.opus.pro/docs/article/does-opusclip-support-hindi (own, undated)
- [OP10] https://www.opus.pro/business (snip)
- [OP11] https://www.opus.pro/blog/opusclip-raises-a-new-round-of-funding-from-softbank-and-launches-opussearch (own)
- [OP12] https://www.opus.pro/blog/opusclip-celebrates-30m-in-funding-and-the-launch-of-clipanything (snip) ; https://www.aol.com/news/ai-video-startup-opusclip-raises-160002794.html (snip)
- [OP13] https://www.trustpilot.com/review/opus.pro (TP): 4.0 from 534 reviews, 20% one-star; quoted reviews dated 2026
- [OP14] https://www.eesel.ai/blog/opusclip-reviews (2nd, quotes Reddit)
- [OP15] https://bigvu.tv/blog/opus-clip-tested-2026-where-ai-wins-40-percent-discard/ (2nd; ScaleReach test, competitor)
- [OP16] https://www.producthunt.com/products/opus-clip/reviews (2nd)
- [OP17] https://www.opus.pro/blog/multi-language-captions-api (snip)
- [OP18] https://opusclip.canny.io (snip)
- [OP19] https://help.opus.pro/docs/article/does-opusclip-support-languages-right-left (snip)
- [OP20] https://help.opus.pro/docs/article/can-i-reprocess-a-project (own, read 2026-12-02)

**Vizard**
- [VZ1] https://vizard.ai/pricing (own; prices did not render)
- [VZ2] https://vizard.ai/ (own)
- [VZ3] https://docs.vizard.ai/docs/pricing (own)
- [VZ4] https://www.layer3labs.io/guides/vizard-ai-pricing (2nd, updated 2026-11-28)
- [VZ6] https://help.vizard.ai/en/articles/8766984-can-i-request-a-refund (own, via search)
- [VZ7] https://www.trustpilot.com/review/vizard.ai (TP): 4.7 from 2,522, only 10 reviews in the last 12 months

**Klap**
- [KL1] https://klap.app/pricing (own)
- [KL2] https://klap.app/ (own)
- [KL3] https://docs.klap.app/pricing (own)
- [KL4] https://www.trustpilot.com/review/klap.app (TP): 4.0 from 71, 25% one-star
- [KL5] https://blitzcutai.com/blog/best-ai-clipping-tools (2nd)

**Submagic**
- [SM1] https://www.submagic.co/pricing (own, INR view)
- [SM2] https://www.submagic.co/ (own)
- [SM3] https://www.hooked.so/compare/submagic-pricing (2nd, competitor, checked 2026-09-25)
- [SM5] https://care.submagic.co/en/category/account-related-vey66l (own, via search)
- [SM6] https://www.trustpilot.com/review/submagic.co (TP): 4.5 from 867, 7% one-star
- [SM7] https://getlatka.com/interviews/submagic-david-zitoun-2025 (snip): $8M ARR by June 2025
- [SM8] https://www.submagic.co/hi/vs/submagic-vs-captions-ai (snip, vendor comparison)

**Quso**
- [QU1] https://quso.ai/pricing (own)
- [QU2] https://quso.ai/ (own)
- [QU3] https://quso.ai/tools/ai-talking-head-video-generator (own, via search)
- [QU4] https://quso.ai/terms-of-service (own, via search)
- [QU5] https://clay.com/dossier/vidyoai-funding (snip): $1.1M seed, 2022

**WayinVideo**
- [WV1] https://wayin.ai/pricing/ (own)
- [WV2] https://wayin.ai/ (own)
- [WV3] https://wayin.ai/api-docs/pricing (own)
- [WV4] https://intercom.help/wayinvideo/en/articles/16289885-api-units-and-billing (own, via search)
- [WV5] https://www.trustpilot.com/review/wayin.ai (TP): 3.0 from 7

**Reap**
- [RP1] https://reap.video/pricing (own; broken layout, cells matched by column)
- [RP2] https://reap.video/ (own)
- [RP3] https://appsumo.com/products/reap/reviews/refund-impossible-382809/ (snip; review dated 2026-05-15; the AppSumo deal itself has a 30-day refund window)
- [RP4] https://reap.video/blog/state-of-ai-video-clipping-2026 (2nd; Reap's own benchmark, ranks itself first)

**2short.ai**
- [TS1] https://www.2short.ai/pricing (own)
- [TS2] https://www.2short.ai/ (own)

**Munch**
- [MU1] https://www.munchstudio.com/pricing (own)
- [MU2] https://www.munchstudio.com/ (own)
- [MU3] https://vidpros.com/munch-ai-review/ (2nd, 2026-02-07)
- [MU4] https://makerstack.co/reviews/munch-review/ ; https://sonary.com/reviews/getmunch/ (2nd)
- [MU5] https://www.trustpilot.com/review/getmunch.com (TP): 1.8 from 41, 59% one-star

**Spikes Studio**
- [SP1] https://spikes.studio/pricing (own)
- [SP2] https://spikes.studio/ (own)
- [SP3] https://intercom.help/spikes-studio/en/articles/8496076-how-do-i-get-started-with-spikes-studio (own, snip): Twitch-linked accounts get clips automatically after a stream
- [SP4] https://eklipse.gg/compare/eklipse-vs-spikes-studio/ (2nd, competitor)
- [SP5] https://www.trustpilot.com/review/spikes.studio (TP): 2.3 from 18

**Ssemble**
- [SS1] https://www.ssemble.com/pricing (own)
- [SS2] https://www.ssemble.com/ (own)
- [SS3] https://www.ssemble.com/mcp (own)
- [SS4] https://www.ssemble.com/blog/opus-clip-pricing-2026 (own, snip)
- [SS5] https://www.trustpilot.com/review/ssemble.com (TP): 3.5 from 40, 45% one-star

**Choppity**
- [CH1] https://www.choppity.com/pricing (own)
- [CH2] https://www.choppity.com/ (own)
- [CH3] https://www.choppity.com/mcp (own)
- [CH4] https://www.choppity.com/alternatives/opus-clip/ (2nd for Opus; own test)
- [CH5] https://www.trustpilot.com/review/choppity.com (TP): 3.3 from 16

**Descript**
- [DE1] https://www.descript.com/pricing (own)
- [DE2] https://www.descript.com/clips (own)
- [DE3] https://help.descript.com/repurpose/create-clips-from-your-content (own)
- [DE4] https://feedback.descript.com/feature-requests/p/request-for-hinglish-language-support (own): 400 votes, open since 2022-11-18
- [DE5] https://www.trustpilot.com/review/descript.com (TP): 2.4 from 303
- [DE6] https://sacra.com/c/descript (snip)

**CapCut**
- [CC1] https://www.capcut.com/tools/long-video-to-shorts (own)
- [CC2] https://www.capcut.com/help/pricing-change (own, 2026-03-25)
- [CC3] https://bigvu.tv/blog/capcut-pricing-2026-free-vs-pro-whats-included-alternatives/ ; https://eesel.ai/blog/capcut-pricing (snip): Pro $19.99/mo or $179.99/yr, varies by region
- [CC4] https://www.opus.pro/blog/is-capcut-pro-worth-it (2nd, competitor)
- [CC5] https://capcut.com/create/free-online-ai-short-video-generator (own)
- [CC6] https://fluxnote.io/guides/capcut-alternative-india ; https://dicloak.com/blog-detail/is-capcut-banned-in-india-in-2026-what-users-need-to-know (snip)
- [CC7] https://piunikaweb.com/2026/01/27/capcut-pro-price-increase-100-dollars-outage/ (2nd)
- [CC8] https://www.trustpilot.com/review/capcut.com (TP): 1.2 from 1,423

**Riverside**
- [RV1] https://riverside.com/pricing (own; the page flags itself as staging)
- [RV2] https://riverside.com/magic-clips (own)
- [RV3] https://support.riverside.com/hc/en-us/articles/12124048765981 (own, snip; direct fetch 403): ~2 clips per 5 min, 30-90 s, "experimental"
- [RV4] https://www.heygen.com/blog/opus-pro-alternatives (2nd, updated 2026-11-17)

**Captions**
- [CA1] https://www.captions.ai/pricing (own)
- [CA2] https://www.captions.ai/features/create-clips (own)
- [CA3] https://www.captions.ai/ (own)
- [CA4] https://www.captions.ai/blog/announcing-mirages-usd75m-growth-financing-with-general-catalyst (own): $75M, 2026-03-24
- [CA5] https://www.trustpilot.com/review/captions.ai (TP): 4.5 from 584

**VEED**
- [VE1] https://www.veed.io/pricing/plans.md (own)
- [VE2] https://support.veed.io/en/articles/11652474-clips-feature (own, 2026-08-21)
- [VE3] https://www.veed.io/tools/auto-video-editor/ai-clip-generator (own)
- [VE4] https://sacra.com/c/veed (snip)
- [VE5] https://www.trustpilot.com/review/veed.io (TP): 4.3 from 3,971

**Kapwing**
- [KA1] https://www.kapwing.com/pricing (own)
- [KA2] https://www.kapwing.com/ai/clip-maker (own)
- [KA3] https://www.kapwing.com/help/subscription-faq-2/ (own, snip)
- [KA4] https://www.trustpilot.com/review/kapwing.com (TP): 1.8 from 1,375

**First-party platforms**
- [YT1] https://support.google.com/youtube/answer/15824265 (own)
- [YT2] https://ppc.land/youtube-studio-now-turns-16-9-podcast-segments-into-vertical-shorts/ (2nd, 2026-11-12)
- [TT1] https://wersm.com/tiktok-can-now-use-ai-to-turn-your-long-videos-into-short-ones (2nd, 2026-07-09)
- [TT2] https://www.business-standard.com/india-news/tiktok-return-india-bytedance-job-openings-gurugram-office-125083100202_1.html (snip)
- [IG1] https://hypebeast.com/2026/8/instagram-first-draft-auto-edits-reels-in-seconds (2nd)

**Newcomers**
- [HG1] https://www.heygen.com/tool/ai-video-clip-generator (own)
- [HG2] https://www.heygen.com/blog/best-ai-tools-repurpose-long-videos-shorts-reels (snip)
- [HG3] https://developers.heygen.com/docs/pricing.md (snip; 404 when fetched)
- [HG4] https://help.heygen.com/en/articles/10060327-heygen-premium-credits-explained (snip)
- [HG5] https://www.heygen.com/blog/heygen-surpasses-200m-arr (snip)
- [AV1] https://www.aivideocut.com/pricing (own)
- [SE1] https://sendshort.ai/pricing (own)
- [EK1] https://cut.pro/en/blog/is-eklipse-worth-it-2026 (2nd, 2026-10-26)
- [SL1] https://streamladder.com/pricing (own)
- [FI1] https://filmora.wondershare.com/pricing.html (own)
- [FI2] https://filmora.wondershare.com/store/integral-pack.html (snip)
- [PI1] https://pictory.ai/pricing (own)
- [VM1] https://www.vmaker.com/pricing (own)
- [PA1] https://picsart.com/ai-video-clipping/ (own)
- [OV1] https://www.overlap.ai/pricing (own)
- [CL1] https://startupfortune.com/clouted-raises-7/ (2nd) ; https://techcrunch.com/2026/05/20/clouted-wants-to-take-the-guesswork-out-of-making-short-videos-go-viral/ (snip)
- [CR1] https://contentrewards.com/articles/how-much-do-clippers-make (snip) ; https://www.opus.pro/blog/whop-content-rewards (snip) ; https://reap.video/blog/whop-clipping (snip)
- [CLH1] https://www.cliphi.com/tools/transcribe-hindi-video ; https://www.cliphi.com/pricing (own; prices did not render)
- [FX2] https://fluxnote.io/for-india (own)
- [SV1] https://www.sarvam.ai/ai-dubbing/reels-and-shorts (own, page dated 2026-09-30)

**Platform APIs and policy**
- [PL1] https://developers.google.com/youtube/v3/determine_quota_cost (own): "100 `videos.insert` calls, and 10,000 units per day combined for all other endpoints"
- [PL2] https://developers.google.com/youtube/v3/docs/videos/insert (own): "1 unit in the Video Uploads quota bucket"; "Videos uploaded from unverified API projects are not restricted to private viewing mode"
- [PL3] https://developers.tiktok.com/doc/content-posting-api-reference-direct-post (own, via search; direct fetch 503): unaudited clients restricted to private viewing
- [PL4] https://bundle.social/blog/tiktok-api-approval ; https://adaptlypost.com/blog/why-does-my-app-need-approval-post-tiktok (2nd): 5 users per 24 h unaudited
- [PL5] https://www.tubefilter.com/2026/07/13/youtube-inauthentic-content-monetization-policy-update/ (2nd)

**Capacity**
- [X1] https://salad.com/pricing (own)
- [X2] https://docs.salad.com/general/explanation/billing (own, snip)
- [X3] https://docs.salad.com/container-engine/explanation/infrastructure-platform/networking.md (own, 2024-10-10)
- [X5] https://www.hetzner.com/cloud/regular-performance/ (own)
- [X6] https://aws.amazon.com/fargate/pricing/ (own)
- [X9] https://www.digitalocean.com/pricing/droplets (own)
- [X11] https://modal.com/pricing (own)
- [X12] https://freetier.co/directory/products/modal ; https://www.xpay.sh/saas-pricing/modal/ (2nd)
- [X13] https://railway.com/pricing (own)
- [X16] https://cloud.google.com/run/pricing (own, snip)
- [X17] https://docs.cloud.google.com/run/docs/configuring/task-timeout (own, snip)
- [X21] https://developers.cloudflare.com/containers/pricing/ (own)
- [X22] https://aws.amazon.com/lambda/pricing/ (own)
- [X23] https://aws.amazon.com/free/ (own)
- [X24] https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html (own)
- [X25] https://www.runpod.io/pricing (own)
- [X26] https://docs.runpod.io/serverless/pricing (own)
- [X27] https://getdeploying.com/runpod (2nd)
- [X28] https://vast.ai/pricing (own, snip)
- [X29] https://akash.network/docs/providers/build-a-cloud-provider/akash-provider-bid-pricing-calculation (own, snip)
- [X31] https://lightning.ai/pricing (own)
- [X32] https://research.google.com/colaboratory/faq.html (own, snip)
- [X33] https://kaggle.com/terms (own, snip)
- [X34] https://aws.amazon.com/startups/credits (own)
- [X37] https://www.cloudflare.com/forstartups/ (own)
- [X38] https://modal.com/startups (own)
- [X39] https://dev.to/osovsky/i-was-building-a-cloud-video-service-youtube-turned-me-into-an-ip-trafficker-1l9o (2nd, ~2026-03-03)
- [X40] https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide (own, snip)
- [X42] https://www.hetzner.com/cloud/cost-optimized/ (own; "This product is currently unavailable")
- Memo tags [S14], [S43], [S58] are in `docs/saas/costs-and-pricing.md` (read 2026-11-27).

**Unverified, by design:**
- Vizard's paid USD prices and MCP plans;
- Opus's current annual price on its own page;
- refund policies for Klap, WayinVideo, Reap, 2short, Spikes and Ssemble;
- CapCut's official long-to-shorts pricing;
- Captions' credits per clip;
- Kapwing and VEED clip credit costs;
- the HeyGen API price (two conflicting figures);
- Meta's and Google's app-review timelines for posting scopes;
- whether Modal requires a card;
- whether SaladCloud's residential IPs pass YouTube's bot check.
