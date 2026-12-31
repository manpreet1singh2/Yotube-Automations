# Wealth Stories: an automatic YouTube channel

Every day this project makes one 8-10 minute YouTube video and uploads it, with no one needing to press a button. The videos are:

- **Documentaries** about how rich people and great companies built their wealth.
- **Practical wealth videos** built from the latest business news ("what could this mean for ordinary people?").

Videos alternate between **English and Hindi**. Everything runs for free on GitHub Actions, uses the free Google Gemini tier for the AI, and uses only free, properly licensed pictures and clips. No paid service and no free trial is needed.

## How one daily run works

1. **News and topic.** It reads free news feeds and picks today's subject. It skips subjects used in the last year.
2. **Research.** It collects Wikipedia, Wikidata and news article text. Every fact in the video must come from these sources.
3. **Script.** Gemini writes the script; a second Gemini pass reviews it for unsupported claims. If it fails the review, the day is skipped. Nothing is made up.
4. **Voice.** An AI voice reads the script. The length is measured and the script is shortened or extended to land inside 8-10 minutes.
5. **Pictures.** Real photos and clips with usable licences (Wikimedia Commons, optionally Pexels and Pixabay), plus designed graphics for numbers and timelines.
6. **Video and checks.** It builds the MP4, captions and thumbnail, then runs automatic quality checks.
7. **Upload.** Only if every check passes, the video is uploaded with a description that has chapters, sources and picture credits. It will never upload twice on the same day.
8. **Remember.** `data/history.json` is updated so the same subject is not repeated.

## 5-minute overview for the owner

1. Do the one-time setup in [docs/SETUP.md](docs/SETUP.md) (about 30-40 minutes, mostly clicking).
2. Run a **dry run** from the GitHub Actions tab and watch the test video.
3. Switch the daily schedule on (it is already on once the secrets exist).
4. To stop everything at any time, set the repository variable `CHANNEL` to `off`.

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
```
