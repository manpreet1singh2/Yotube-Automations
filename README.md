# Wealth Stories: an automatic YouTube channel

Channel: [Beast-Punjab-5](https://www.youtube.com/channel/UCkbPDF9Fry1o937f98Lgfkw)

- Makes and uploads one 8-10 minute video a day. No one presses a button.
- Two kinds: documentaries on how rich people and companies built wealth, and "how you can build wealth" videos from the latest business news.
- English and Hindi, alternating by date.
- Runs only on GitHub Actions in this repository (`manpreet1singh2/Yotube-Automations`). Your laptop is not needed.
- Free services only: GitHub Actions, free Gemini AI, free Cloudflare Workers AI as a backup, a free offline voice (Piper), free licensed pictures.

## How a day works

1. GitHub wakes a short check every hour. GitHub starts scheduled runs hours late on this repository, so the check goes by the clock instead: the day's video is made only between 17:30 and 23:30 India time. Every other hourly check ends after a few seconds, green and marked as skipped.
2. A run first checks whether today's video already exists. If yes, it does nothing.
3. It reads free news feeds, picks a subject and collects sources (Wikipedia, Wikidata, news articles).
4. The AI writes a script. Checks in code remove or reject anything the sources do not support. A script that fails review is repaired and reviewed again (up to 3 times, setting `writing.max_revisions`) before the subject is given up. If every strong reviewing model is out of free quota, a backup reviewer with its own quota checks every sentence against a source quote; a script is still never published unreviewed (see [docs/GEMINI.md](docs/GEMINI.md)).
5. The voice reads it, pictures are found, the video is built and checked.
6. If every check passes, the video is uploaded, the run asks YouTube to confirm it is there and public, and `data/history.json` is updated. The run then writes one spare documentary script into `data/reserve/` for a bad day.
7. If a subject fails, the run tries another (up to 3 per run). If the whole run fails, a later check the same evening tries again: at least 90 minutes later, at most 3 attempts a day. From 20:30, or on the third attempt, a run that cannot make a new script publishes a video made from a stored spare script. If that is not possible either, that day has no video and nothing is made up.

## Is it running?

- Repository > **Actions** tab > **Daily video**. Each run has a summary page: subject, language, length, a table of checks, and the video link or the reason for failure.
- Most runs in the list are short green checks that were skipped. That is normal. The run that made the video is the long one (20 to 60 minutes).
- A green run that says "Video published" has a YouTube link in the summary.
- Check the channel in YouTube Studio (Content).
- `data/history.json` in the repository lists each day with `published: true` or `published: false` and a reason.
- A red run also opens a GitHub issue "Daily video run failed" (GitHub emails you). It closes by itself after the next successful run. Two other issues can appear: "YouTube login expired: action needed" and "A published video needs attention" (YouTube removed, rejected or hid a video).

## What you must do

1. **Once: finish the setup** in [docs/SETUP.md](docs/SETUP.md). The four YouTube and Gemini secrets are required.
2. **Once: publish the Google app.** Google Cloud > Google Auth Platform > **Audience** > **Publish app**. The status must say **In production**. If it says Testing, the YouTube login stops after about 7 days.
3. **When the YouTube login stops working** (a GitHub issue "YouTube login expired: action needed" appears; until it is fixed only a practice video is made each day): run `python scripts/youtube_auth.py` on your computer, sign in, and put the printed token into the GitHub secret `YOUTUBE_REFRESH_TOKEN`. Steps: [docs/SETUP.md](docs/SETUP.md), "Sign in again".
4. **Optional:** add free `PEXELS_API_KEY` and `PIXABAY_API_KEY` secrets (and a free Openverse application) for more real photos in videos. Without them most of a video is designed cards.
5. **To stop:** Settings > Secrets and variables > Actions > **Variables** > New repository variable `CHANNEL` = `off`. Delete it to resume.
6. **To test without uploading:** Actions > **Daily video** > **Run workflow**, leave **Dry run** ticked. Download the video from **Artifacts** at the bottom of the run page (kept 3 days).

## When something breaks

- Open the red run and the issue. The reason is written in both.
- Most problems fix themselves on the next attempt or the next day (free AI quota resets daily).
- Problems you must fix: expired or revoked YouTube login, missing or wrong secret.
- A day that failed is not made up later.
- Details and a table of reasons: [docs/SETUP.md](docs/SETUP.md), "When a day fails".

## Documents

- [docs/SETUP.md](docs/SETUP.md): setup, secrets, first test, stopping, changing settings.
- [docs/YOUTUBE.md](docs/YOUTUBE.md): YouTube rules, quota, login expiry, AI label, monetisation risk.
- [docs/LIMITATIONS.md](docs/LIMITATIONS.md): what cannot be promised. Please read.
- [docs/GEMINI.md](docs/GEMINI.md): the AI models and the Cloudflare backup.
- [docs/MEDIA_LICENSES.md](docs/MEDIA_LICENSES.md): allowed pictures and credits.
- [docs/VOICE_AND_VIDEO.md](docs/VOICE_AND_VIDEO.md): voices and video building.
- [CONTRACT.md](CONTRACT.md): interfaces between code parts (for developers).
- [config/channel.yaml](config/channel.yaml): channel settings. [.env.example](.env.example): secret names.

## For developers

```bash
pip install -r requirements-dev.txt
python -m pytest -q
python -m wealthdocs run --mock --dry-run      # offline end-to-end test, needs ffmpeg
python -m wealthdocs check [--offline]         # setup check: secrets, keys, YouTube login, ffmpeg, voices, fonts
python -m wealthdocs reserve                   # write one spare script (only after today's video is published)
```
