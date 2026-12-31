# What this project cannot do (or cannot promise)

Please read this before relying on the channel.

## Free means free tiers
- **Gemini free tier limits can change or shrink** at any time (requests per minute, per day, which models are free, whether Search grounding is free). If limits are hit, a run can fail or be skipped. See [GEMINI.md](GEMINI.md).
- **GitHub Actions** is free for public repositories today, with usage limits and no guarantee. Runs take 20-60 minutes of machine time.
- **GitHub schedules are not exact.** A run can start 10-60 minutes late, or occasionally be dropped when GitHub is busy. The second schedule is a retry, and the one-per-day rule prevents a double upload. If both are missed, that day has no video.
- GitHub turns off scheduled workflows after 60 days without repository activity. The daily history commit prevents this while videos are made; a long failing streak could allow it.

## Pictures and video
- **No AI-generated video or AI-generated footage.** Free tools cannot produce it at this quality. The channel uses real licensed photos and clips, plus designed graphics (number cards, timelines, titles) and slow zoom/pan motion.
- **Photos of some people may not exist under a usable licence.** For many living people and recent events there is no free image. Then the video shows graphics, places, companies or concept stock footage instead of a face. A video may therefore show less of its subject than you would like.
- Only these licences are allowed: Public domain, CC0, CC BY (and the Pexels/Pixabay licences if keys are set). Credits are written into every description. See [MEDIA_LICENSES.md](MEDIA_LICENSES.md). A licence entry on a source site can occasionally be wrong; this cannot be fully checked automatically.

## Facts and AI
- **Facts are limited to what the fetched sources say.** The script may only state what is in Wikipedia, Wikidata and the fetched news text. A second AI pass checks claims, but AI can still make mistakes, and the sources themselves can be wrong or out of date.
- Forecasts, "opportunities" and lessons are labelled as opinion or possibility, never as guarantees. Nothing is financial advice.
- Hindi quality depends on the free AI model and voice; occasional awkward phrasing or pronunciation of English names is possible. Hindi needs the correct font and text-shaping libraries (installed by the workflow).
- The AI voice is a synthetic voice and may sound less natural than a human.

## Publishing
- **A failed day is skipped, never made up.** If research is thin, the script fails review, the video cannot be fitted to 8-10 minutes, a check fails, or the upload fails, nothing is posted that day and the next day continues normally. A day is never retried on a later day.
- **What the system retries by itself:** it tries up to 3 subjects per run (if one fails before rendering), and three scheduled runs per day (17:45, 20:00 and 22:15 IST). Problems it cannot fix itself, and that need you: an expired or revoked YouTube login, a missing or invalid secret, Gemini quota used up for the whole day, or a YouTube account problem. In those cases you get a red run and a GitHub issue (label `daily-run-failed`); you must act on the first two.
- **Notification depends on GitHub emails.** The issue is created with GitHub's own token (no paid service). You see it only if GitHub notifications for the repository are on. Nothing is sent to your phone otherwise.
- **If the process dies mid-upload** the next run checks YouTube for today's video and records it instead of uploading again. If YouTube itself is unreachable at that moment, the run stops rather than risk a duplicate.
- **Late runs:** if a run is still rendering when the Indian date changes at midnight, it refuses to publish, because the video would belong to the wrong day.
- **Voice:** Piper (free, offline) is the default; the Gemini voice is opt-in because its free daily quota is tiny. See [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).
- **Unit tests are not run in the daily workflow** (they run on every change in `ci.yml`). The daily run only runs a setup check, so a development-only problem never stops a video.
- Because language and kind alternate by date, a skipped day also skips that slot.
- **Monetisation cannot be guaranteed** and is at real risk for fully automated channels, see [YOUTUBE.md](YOUTUBE.md). Views and subscribers cannot be guaranteed either.
- Custom thumbnails need a verified YouTube channel. The YouTube API rules, quota and token expiry may change (see [YOUTUBE.md](YOUTUBE.md)); the login token must be renewed by hand if it is ever revoked.
- Videos are not checked by a human before upload. You are responsible for the channel's content. Review the first videos closely and spot-check afterwards.
- Copyright and trademark claims are always possible, for example for names, logos or quotations.
