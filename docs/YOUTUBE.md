# YouTube rules that matter (checked 31 December 2026)

These notes come from Google's pages on that date. Policies change, so re-check the links now and then.

## Who can upload, and the "private lock"

- Since 28 July 2020, videos uploaded by the API from an **unverified API project** (created after that date) were forced to **private** until the project passed an API compliance audit.
- Google's revision history (https://developers.google.com/youtube/v3/revision_history) says this restriction was **reversed on 2 November 2026**: videos from unverified projects are no longer locked to private. The upload guide (https://developers.google.com/youtube/v3/guides/uploading_a_video) now says you do not need an API Compliance Audit to upload public or unlisted videos.
- **What to do:** nothing in normal cases. The code sets the privacy from `publish.privacy`. If your first real upload still comes out private and the Studio says it is restricted by the API project, then the old rule still applies to your project. Request the free audit with Google's form linked from https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits (Audits and Quotas page). It is free and takes some days to weeks. Until it is approved, you would have to switch videos to public by hand in YouTube Studio.
- Separately, YouTube can hold or restrict an individual video for other reasons (copyright, spam checks, new-channel limits). That is not the API rule.

## Quota

- Default quota: 10,000 units per day for the project. Since 1 June 2026 `videos.insert` and `search.list` have their **own** buckets (100 calls a day each, 1 unit per call); other methods share the 10,000 (https://developers.google.com/youtube/v3/determine_quota_cost).
- One daily video costs about: upload 1 (own bucket) + thumbnail 50 + captions 400 + channel/playlist check and status polls roughly 10 = **under 500 units a day**. Far inside the limit.
- If captions ever hit quota or fail, the video is still uploaded; captions are best effort.
- Google cut the upload cost from about 1600 to about 100 units on 4 December 2025, then moved it to its own bucket. Numbers may change again.

## Login token expiry

- While the OAuth app's publishing status is **Testing**, Google expires the refresh token **7 days** after consent. The setup guide has you set **In production** so the channel keeps working (https://support.google.com/cloud/answer/15549945).
- A token can still stop working if you change the Google password, remove the app at https://myaccount.google.com/permissions, or it is unused for 6 months. Then the run fails with a message saying the refresh token was rejected: run `scripts/youtube_auth.py` again and replace the `YOUTUBE_REFRESH_TOKEN` secret.

## "Altered or synthetic content" label

- The API field is `status.containsSyntheticMedia` (added 30 October 2024). This tool sets it from `publish.contains_synthetic_media` (default `true`).
- YouTube requires the label for *realistic* altered or AI-made content (a real person appearing to say or do something they did not, realistic scenes that did not happen). Google's page (https://support.google.com/youtube/answer/14328491) lists AI help with scripts, outlines, thumbnails and infographics as not needing it, and does not clearly say whether a generic AI narrator voice needs it. This channel uses no AI-made footage and no real person's cloned voice, so the label may not be strictly required.
- The default is `true` because wrongly adding the label is harmless, while a missing required label can lead to penalties. The description also states that the voice is AI-generated. You may set it to `false` after reading the policy yourself.

## Made for kids

The code sends `selfDeclaredMadeForKids: false` (setting `publish.made_for_kids`). Finance videos for adults are not made for kids. Do not set it to true.

## Custom thumbnails

YouTube only allows custom thumbnails on **verified** accounts (https://support.google.com/youtube/answer/72431). Verify the channel once at https://www.youtube.com/verify (a phone code). Without it the upload still works but the thumbnail step fails quietly and YouTube picks a frame. Limits: JPG or PNG, 16:9, under 50 MB (the project makes 1280x720 under 2 MB). Uploads over 15 minutes also require verification; ours are 8-10 minutes.

## Monetisation: the honest risk

- To earn money you must join the YouTube Partner Program (thresholds change; see https://support.google.com/youtube/answer/72851) and pass a manual review, which takes about a month.
- Since 15 July 2025 YouTube's **"inauthentic content"** policy (formerly "repetitious content", https://support.google.com/youtube/answer/1311392) says mass-produced, repetitive or template-looking content is **not eligible for monetisation**. YouTube also says reused content without significant original commentary or added value is not eligible, and that this is judged for the channel as a whole.
- A channel that publishes one fully automated, AI-narrated, same-format video every day **can be judged inauthentic** even if every video is accurate. Nobody can promise it will be approved or stay approved. Things that help: genuinely different structure and visuals across videos, real sources and analysis, varied titles and openings, and reviewing videos occasionally by hand. The risk is real and cannot be removed by code.
- Viewers and YouTube may also dislike a voice that sounds robotic. Pre-roll monetisation does not affect your ability to upload; the channel can still run without income.
- Financial topics are sensitive: avoid guarantees, say clearly this is not advice (every description includes a disclaimer), and expect some "limited ads" decisions.

## Duplicate protection

Before every upload the tool asks YouTube for the channel's latest 15 uploads. If one with the marker line `wealthdocs-auto-upload` in its description was published today (India time), it refuses to upload again. This works even if `data/history.json` is lost. A video you upload by hand has no marker and does not block the day.
