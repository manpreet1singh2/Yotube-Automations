# What this project cannot do (or cannot promise)

Please read this before relying on the channel.

## Where things stand (checked 2 January 2027)

- The first scheduled days, 31 December 2026 and 1 January 2027, published no video. Every script was rejected at review, or the free AI quota ran out. Fixes were pushed on 2 January 2027.
- As of that date `data/history.json` on `main` has no entry with `published: true`. Do not assume a video is live until you see one in YouTube Studio or a `published: true` entry in that file.

## Free means free tiers

- **A day can end with no video because a free quota ran out.** Gemini's free tier limits (requests per minute and per day, which models are free) can change or shrink at any time. When Gemini is out, the code continues with Cloudflare Workers AI (Free plan, 10,000 neurons a day, hard stop, nothing billed). If both are used up, the run stops and a later attempt or the next day tries again. See [GEMINI.md](GEMINI.md).
- **A full script can still end with no video.** On 2 January 2027 a run wrote a full script and then stopped, because no model allowed to review had free quota left that day (the free daily quotas reset at 13:30 India time). The code never publishes a script that was not reviewed, so such a day ends without a video unless a stored spare script exists. Since then a backup reviewer (a light model with its own free quota) takes over when no strong reviewer is usable; see [GEMINI.md](GEMINI.md), "Light reviewers".
- Cloudflare is a backup, not a promise: it needs its two secrets, and its free-plan models can change or refuse a request. If its token is rejected, it is skipped for that run.
- **GitHub Actions** is free for public repositories today, with usage limits and no guarantee. A run takes 20-60 minutes of machine time.
- **GitHub schedules are not exact.** On this repository GitHub has started scheduled runs 5 to 8 hours late, and it can drop a run when it is busy. The workflow is therefore woken every hour and decides by the clock: a video is made only between 17:30 and 23:30 India time, at most 3 attempts a day, and the one-video-a-day rule stops a second upload. The upload time inside that window is not exact. If GitHub starts no check at all inside the window, that day has no video.
- GitHub turns off scheduled workflows after 60 days without repository activity. The daily history commit counts as activity; a long failing streak could still allow it (the history commit is also made on failed days). Click **Enable workflow** if it happens.

## Pictures and video

- **No AI-made video or footage.** The channel uses real licensed photos and clips, plus designed cards (numbers, timelines, titles) and slow zoom and pan.
- **Much of the screen time can be designed cards.** A picture is used only if it matches its part of the script; otherwise it is replaced by a designed card. How many real photos appear depends on what exists under free licences (Wikimedia Commons), so most of a video is usually cards: measured on 2027-01-02 without any picture key, real photos filled 36 percent of one documentary and 9 percent of another (that day Wikimedia was also slowing down searches from the test computer), and free video clips and Openverse added nothing measurable. A picture that does not clearly match its part of the script is refused, which keeps wrong pictures out at the price of more cards. Free `PEXELS_API_KEY`, `PIXABAY_API_KEY` and an Openverse application raise the share of real pictures, but none is set now.
- **Photos of some people may not exist under a usable licence.** For many living people and recent events there is no free image.
- Allowed licences: Public domain, CC0, CC BY (and the Pexels and Pixabay licences if keys are set). Credits are written into each description. A licence entry on a source site can occasionally be wrong; this cannot be fully checked automatically. See [MEDIA_LICENSES.md](MEDIA_LICENSES.md).

## Facts and AI

- **Facts are limited to the sources fetched that day.** The script may only state what Wikipedia, Wikidata and the fetched news text say. A documentary needs at least one source outside Wikipedia and Wikidata. News about other people or companies is not attached to a subject. Allegations are labelled unproven. Sentences the checks cannot support are removed. Even so, the AI can make mistakes and the sources themselves can be wrong or out of date.
- **No human checks each video.** You are responsible for the channel's content. Watch the first videos closely and spot-check afterwards.
- "How you can build wealth" videos state possibilities, not advice, and always carry a spoken "not financial advice" line. Nothing on the channel is financial advice.
- **A backup reviewer is less strict on story quality.** When a light reviewer does the overall review (story flow, usefulness, filler), it is less strict than the strong reviewers: in the exam it passed a draft they had objections to. The fact check was hardened for it and tested on planted errors (GEMINI.md).
- **Hindi number words are checked by the reviewer model only.** Hindi scripts speak numbers as words; the rule-based check `numbers_match_sources` compares digits only. A wrong Hindi number word is therefore caught only by the reviewer model, and the light reviewer missed one of four such errors in the exam.
- **The quote lookup proves that a passage exists, not that it proves the sentence.** The backup reviewer must quote the source for each sentence and the code checks that the quote is really in the sources; whether that passage supports the sentence is still the model's judgement.
- **Gemma's daily limit is not known yet.** No daily-limit answer was seen on 2 January 2027 after about 60 requests, so the backup reviewer's free capacity cannot be planned.
- **The voice is AI.** It can sound less natural than a human and may mispronounce names. Hindi depends on the free AI model and the free Hindi voice; awkward phrasing is possible. The YouTube "altered or synthetic content" label is on by default.
- Numbers are written as digits in the script and spoken by the voice module; a misread number is possible.

## Publishing

- **A failed day is skipped, never made up.** If research is thin, the script fails its checks, the video cannot be fitted to 8-10 minutes, a final check fails, or the upload fails, nothing is posted that day and the next day continues normally. A day is never retried on a later day. Because language and kind alternate by date, a skipped day also skips that slot.
- **What the system retries by itself:** up to 3 subjects per run, and up to 3 attempts a day. Problems it cannot fix and that need you: an expired or revoked YouTube login, a missing or invalid secret, a Google account problem. You get a red run and a GitHub issue (label `daily-run-failed`).
- **The YouTube login can expire.** With the Google app in "Testing" it expires after about 7 days; set it to "In production" (SETUP.md, Step 3). It can still be revoked (password change, app removed, 6 months unused). You then sign in again by hand and replace `YOUTUBE_REFRESH_TOKEN`. Nothing uploads until you do.
- **Notification depends on GitHub emails.** The issue is created with GitHub's own token. You see it only if GitHub notifications for the repository are on. Nothing goes to your phone otherwise.
- **If the process dies mid-upload** the next run checks YouTube for today's video and records it instead of uploading again. If YouTube cannot be reached at the moment just before upload, the run stops rather than risk a duplicate.
- **Late runs:** if a run is still working when the Indian date changes at midnight, it does not publish, because the video would belong to the wrong day.
- **Voice:** Piper (free, offline) is the default; the Gemini voice is opt-in because its free daily quota is tiny. See [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).
- **Unit tests are not run in the daily workflow** (they run on every change in `ci.yml`). The daily run only does a setup check, and in a daily run a failed check does not stop the video.
- Custom thumbnails need a verified YouTube channel.

## Money and policy

- **Monetisation cannot be guaranteed** and is at real risk for a fully automated channel that posts one same-format, AI-narrated video a day; YouTube's "inauthentic content" policy can make the channel ineligible. See [YOUTUBE.md](YOUTUBE.md).
- Views and subscribers cannot be guaranteed.
- Copyright and trademark claims are always possible, for example for names, logos or quotations.
- YouTube API rules, quotas and token expiry may change (see [YOUTUBE.md](YOUTUBE.md)).
