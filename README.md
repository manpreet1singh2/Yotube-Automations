# Wealth Stories: an automatic YouTube channel

**YouTube channel:** [Beast-Punjab-5](https://www.youtube.com/channel/UCkbPDF9Fry1o937f98Lgfkw) — the daily videos made by this repository are published here.

Every day this project makes one 8-10 minute YouTube video and uploads it, with no one needing to press a button. The videos are:

- **Documentaries** about how rich people and great companies built their wealth.
- **Practical wealth videos** built from the latest business news ("what could this mean for ordinary people?").

Videos alternate between **English and Hindi**. Everything runs for free on GitHub Actions, uses the free Google Gemini tier for the AI, and uses only free, properly licensed pictures and clips. No paid service and no free trial is needed.

## How one daily run works

1. **News and topic.** It reads free news feeds and picks today's subject. It skips subjects used in the last year.
2. **Research.** It collects Wikipedia, Wikidata and news article text. Every fact in the video must be supported by these sources. Wikipedia and Wikidata count as one source, so at least one news or official source outside them is also required.
3. **Script.** Gemini writes the script; a second Gemini pass reviews it for unsupported claims. If it fails the review, the day is skipped. Nothing is made up.
4. **Voice.** An AI voice reads the script. The length is measured and the script is shortened or extended to land inside 8-10 minutes.
5. **Pictures.** Real photos and clips with usable licences (Wikimedia Commons, optionally Pexels and Pixabay), plus designed graphics for numbers and timelines.
6. **Video and checks.** It builds the MP4, captions and thumbnail, then runs automatic quality checks.
7. **Self-healing.** If a subject fails, the next-best one is tried (up to 3). If the whole run fails, the later runs of the same day (20:00 and 22:15 IST) try again. If a video was uploaded but not recorded, the next run finds it on YouTube and records it. A failed day is recorded and never made up.
8. **Upload.** Only if every check passes, the video is uploaded with a description that has chapters, sources and picture credits. It will never upload twice on the same day.
9. **Remember.** `data/history.json` is updated so the same subject is not repeated.

## What the owner sees

- **Every run:** a summary page (open the run in the Actions tab): subject, language, length, quality-check table, video link or the reason it failed.
- **A failed day:** a red run **and** one GitHub issue "Daily video run failed" (label `daily-run-failed`) with the reason; GitHub emails you. It closes by itself after the next success.
- **Nothing else to watch.** The daily history commit keeps GitHub's scheduler awake.

## Secrets (exact names)

`GEMINI_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` (required); `PEXELS_API_KEY`, `PIXABAY_API_KEY` (optional). Nothing else. The voice is **Piper** (free, offline) by default; the Gemini voice is opt-in ([docs/VOICE_AND_VIDEO.md](docs/VOICE_AND_VIDEO.md)).

## 5-minute overview for the owner

1. Do the one-time setup in [docs/SETUP.md](docs/SETUP.md) (about 30-40 minutes, mostly clicking).
2. Run the **preflight** (Actions > Daily video > Run workflow > tick "Only check the setup"), then a **dry run**, and watch the test video.
3. Switch the daily schedule on (it is already on once the secrets exist).
4. **To stop everything at any time**, set the repository variable `CHANNEL` to `off` (Settings > Secrets and variables > Actions > Variables). Delete it to resume.

## Documentation

- [docs/SETUP.md](docs/SETUP.md): step-by-step setup, secrets, first test, switching on and off.
- [docs/YOUTUBE.md](docs/YOUTUBE.md): YouTube API rules, quota, AI disclosure, monetisation risks.
- [docs/LIMITATIONS.md](docs/LIMITATIONS.md): what cannot be done for free or cannot be guaranteed. Please read it.
- [docs/GEMINI.md](docs/GEMINI.md): how the free Gemini AI is used.
- [docs/MEDIA_LICENSES.md](docs/MEDIA_LICENSES.md): which pictures are allowed and how credit is given.
- [docs/VOICE_AND_VIDEO.md](docs/VOICE_AND_VIDEO.md): voices and video building.
- [CONTRACT.md](CONTRACT.md): technical interface between the code modules (for developers).

## Settings

All channel settings (language, video length, privacy, tags) are in [config/channel.yaml](config/channel.yaml). Secrets are never stored in the repository; they live in GitHub Secrets. [.env.example](.env.example) lists the secret names.

## For developers

```
pip install -r requirements-dev.txt
python -m pytest -q
python -m wealthdocs run --mock --dry-run      # offline end-to-end test, needs ffmpeg
python -m wealthdocs check [--offline]         # preflight: secrets, Gemini key, YouTube login, ffmpeg, voices, fonts
```
