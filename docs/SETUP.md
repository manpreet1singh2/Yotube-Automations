# Setup guide (about 30-40 minutes, one time)

You need: a Google account that owns the YouTube channel, the GitHub account that owns the repository `manpreet1singh2/Yotube-Automations`, and a computer with Python 3 (to run one helper script once). Nothing here costs money. If any page asks for a credit card or a "free trial", stop: you are on the wrong page.

## Step 1. Free Gemini API key (the AI)

1. Open https://aistudio.google.com/apikey and sign in with your Google account.
2. Click **Create API key**. If asked, choose **Create API key in new project**.
3. Copy the key. Do **not** click anything about billing or "Set up billing". The free tier works without it.
4. Keep it for Step 5 (secret name `GEMINI_API_KEY`).

More about how it is used: [GEMINI.md](GEMINI.md).

## Step 2. Google Cloud project with the YouTube API

1. Open https://console.cloud.google.com/ and accept the terms if asked. Do not activate any free trial or billing.
2. At the top, click the project picker, then **New project**. Name it `wealth-stories`. Click **Create** and make sure it is selected.
3. Open https://console.cloud.google.com/apis/library/youtube.googleapis.com (YouTube Data API v3) and click **Enable**.

## Step 3. OAuth consent screen (important: "In production")

1. Go to **APIs & Services > OAuth consent screen** (Google may call this section **Google Auth Platform**; click **Get started**).
2. App name: `Wealth Stories`. User support email and developer contact: your email.
3. Audience / User type: **External**.
4. Accept the policy and click **Create**.
5. Under **Audience** (or **Publishing status**), click **Publish app** and confirm. The status must say **In production**.
   - **Why this matters:** while the status is "Testing", Google expires the refresh token after **7 days** and the channel would stop uploading every week. "In production" removes that expiry.
   - Because the YouTube scopes are "sensitive", Google shows an "unverified app" warning when you sign in. That is normal for your own private use: you click **Advanced > Go to Wealth Stories (unsafe)**. You do not need to submit the app for verification to use your own account. (An unverified app is limited to 100 users in total; you are one user.)
6. Under **Data Access** (Scopes) you may add `.../auth/youtube.upload` and `.../auth/youtube.force-ssl`. The helper script requests them anyway.

## Step 4. OAuth client and the refresh token

1. Go to **APIs & Services > Credentials > Create credentials > OAuth client ID**.
2. Application type: **Desktop app**. Name: `desktop`. Click **Create**.
3. Copy the **Client ID** and **Client secret** shown (you can find them again later in Credentials).
4. On your computer, open a terminal in the project folder and run:
   ```
   pip install requests
   python scripts/youtube_auth.py
   ```
5. Paste the Client ID and Client secret when asked. Your browser opens: choose the Google account that **owns the YouTube channel** (if you have several channels, pick the right one on the next screen), click **Advanced > Go to ... (unsafe)**, then **Continue/Allow** for both permissions.
6. The terminal prints a long **refresh token**. Copy it. It is not saved anywhere. If you lose it, just run the script again.

## Step 5. Add the secrets to GitHub

1. Open https://github.com/manpreet1singh2/Yotube-Automations/settings/secrets/actions
   (or: repository > **Settings** > **Secrets and variables** > **Actions**).
2. Click **New repository secret** for each of these. The name must match exactly:

   | Name | Value |
   |---|---|
   | `GEMINI_API_KEY` | key from Step 1 |
   | `YOUTUBE_CLIENT_ID` | Client ID from Step 4 |
   | `YOUTUBE_CLIENT_SECRET` | Client secret from Step 4 |
   | `YOUTUBE_REFRESH_TOKEN` | token from Step 4 |
   | `PEXELS_API_KEY` | optional, Step 6 |
   | `PIXABAY_API_KEY` | optional, Step 6 |

   These are the only secrets. The first four are required. `GITHUB_TOKEN` (used to open the failure issue and save history) is provided by GitHub automatically; you add nothing for it.

The repository is public, but secrets are hidden: nobody can read them, and they are not shown in logs.

## Step 6. Optional free picture keys (more pictures and clips)

- **Pexels:** sign up free at https://www.pexels.com/api/ and copy the key.
- **Pixabay:** sign up free at https://pixabay.com/api/docs/ and copy the key (shown on that page when logged in).

Add them as `PEXELS_API_KEY` and `PIXABAY_API_KEY`. Without them the channel still works using Wikimedia Commons and designed graphics. See [MEDIA_LICENSES.md](MEDIA_LICENSES.md).

## Step 6b. Check that everything is connected (1 minute)

1. Actions tab > **Daily video** > **Run workflow**. Tick **Only check the setup (preflight)**, then run.
2. Open the run. The summary shows a table: each secret present, Gemini key valid (and which model it will use), YouTube login works (and the **name of your channel**), ffmpeg, voice models, fonts and Hindi text shaping.
3. Every line must say `pass`. A `FAIL` line says exactly what to fix (for example "secret YOUTUBE_REFRESH_TOKEN MISSING"). This check uploads nothing and uses almost no quota. Every daily run also does the same check first and shows it in its summary.

## Step 7. First test: a dry run

1. Open the repository's **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Daily video** on the left, then **Run workflow**.
3. Leave **Dry run** ticked (it is the default), choose kind/language or leave `auto`, and click the green **Run workflow** button.
4. Wait (typically 20-60 minutes). Click the run to watch. A green tick means it worked.
5. Scroll to the bottom of the run page, **Artifacts**: download **test-video** (the MP4 and thumbnail) and **run-details** (script, sources, checks). Artifacts are deleted after 3 days.
6. Watch the video. Read the script and sources. If you are happy, go on. A dry run uploads nothing and does not change the history.
7. Also try the other language, and "documentary" vs "opportunity".

If a run fails, open it, click the red step and read the last lines. A message "Not published: ..." is the safety system working, not a bug: the day is skipped on purpose.

## Step 8. Switching on

The channel publishes automatically once the secrets exist: every day the workflow starts at about 17:45 IST (so the upload lands around 18:30 IST) and tries again at 20:00 IST and 22:15 IST if the earlier run failed. GitHub can delay scheduled runs by many minutes. To test the real upload once, run the workflow manually and **untick Dry run**. The first real video goes out immediately. Check YouTube Studio afterwards.

GitHub switches off scheduled workflows after 60 days with no repository activity. The daily run commits `data/history.json` back to `main`, which counts as activity, so this should not happen while videos are being made. If a "Disabled" notice ever appears on the Actions tab, click **Enable workflow**.

## Voice

The default voice is **Piper**: free, runs inside GitHub, no daily limit. The voice files (about 60 MB each) are downloaded on the first run and then cached. Google's **Gemini voice is opt-in** because its free tier allows only a few requests per day: to try it, change `engine_order` under `voice:` in `config/channel.yaml` to `["gemini", "piper"]`. Details: [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).

## When a day fails (what you will see)

The system is built to fix itself, so most problems never reach you:

1. **Another subject.** If today's subject cannot make a good video (too few sources, the AI fact-check rejects the script) it silently tries the next-best subject, up to 3 per run.
2. **Another run.** If the whole run fails, the next scheduled slot the same day (20:00 and 22:15 IST) tries again and skips subjects that already failed.
3. **Self-repair.** If a video was uploaded but the run died before saving, the next run finds the video on YouTube and records it. It never uploads a second one.

If all three runs fail, no video is posted that day and nothing is made up. You will then see:

- A **red cross** on the run in the Actions tab.
- A **GitHub issue** called "Daily video run failed" (label `daily-run-failed`) with the reason, the subjects tried and a link to the run. GitHub emails you when it is created (make sure email notifications for your repository are on at https://github.com/settings/notifications). One issue is reused: it is updated by later failures and **closed automatically** after the next successful run.
- On every run, a **summary page** (open the run): subject, language, length, a table of quality checks, and the video link or the failure reason.
- In `data/history.json` the day is marked `published: false` with the reason. That never blocks a retry and is replaced when a video is published.

Common reasons and your action:

| Reason shown | What to do |
|---|---|
| `Gemini is unavailable (quota or outage)` | Nothing: free quota resets daily and later slots retry. If it repeats for days, check the key (run the preflight). |
| `refresh token was rejected` | Run `scripts/youtube_auth.py` again and replace the `YOUTUBE_REFRESH_TOKEN` secret (Step 4-5). |
| `secret ... MISSING` | Add the secret (Step 5). |
| `No subject could be turned into a video` | Usually temporary. Look at the subjects tried; nothing to do unless it happens daily. |

## How to stop the channel

- **Quickest:** repository > Settings > Secrets and variables > Actions > **Variables** > New variable: `CHANNEL` = `off`. All runs are skipped (they show as "skipped"). Delete the variable to resume.
- Or: Actions tab > **Daily video** > the `...` menu > **Disable workflow**.
- To make YouTube stop showing videos, change `publish.privacy` or delete videos in YouTube Studio; stopping the workflow does not remove existing videos.

## Stop switch (details)

Repository > **Settings > Secrets and variables > Actions > Variables > New repository variable**: name `CHANNEL`, value `off`. The daily workflow then skips everything. Delete the variable (or set another value) to resume. You can also disable the workflow in the Actions tab.

## Changing things

Edit `config/channel.yaml` on GitHub (click the file, then the pencil icon, then **Commit changes**):

- **Language:** `channel.language_mode`: `alternate`, `en` or `hi`.
- **Kind of video:** `channel.kind_mode`: `alternate` (documentary / opportunity on a 4-day cycle) or fix one.
- **Privacy:** `publish.privacy`: `public`, `unlisted` or `private`. Use `unlisted` for your first real tests.
- **Tags:** `publish.default_tags`.
- **AI disclosure label:** `publish.contains_synthetic_media` (default `true`), see [YOUTUBE.md](YOUTUBE.md).
- **Time of day:** edit the two `cron:` lines in `.github/workflows/daily.yml`. They use UTC (IST = UTC + 5:30). Keep the second one at least a couple of hours after the first.

More: [YOUTUBE.md](YOUTUBE.md), [LIMITATIONS.md](LIMITATIONS.md), [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).
