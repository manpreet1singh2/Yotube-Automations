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

The repository is public, but secrets are hidden: nobody can read them, and they are not shown in logs.

## Step 6. Optional free picture keys (more pictures and clips)

- **Pexels:** sign up free at https://www.pexels.com/api/ and copy the key.
- **Pixabay:** sign up free at https://pixabay.com/api/docs/ and copy the key (shown on that page when logged in).

Add them as `PEXELS_API_KEY` and `PIXABAY_API_KEY`. Without them the channel still works using Wikimedia Commons and designed graphics. See [MEDIA_LICENSES.md](MEDIA_LICENSES.md).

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

The channel publishes automatically once the secrets exist: every day the workflow starts at about 17:45 IST (so the upload lands around 18:30 IST) and tries again at 20:00 IST if needed. GitHub can delay scheduled runs by many minutes. To test the real upload once, run the workflow manually and **untick Dry run**. The first real video goes out immediately. Check YouTube Studio afterwards.

GitHub switches off scheduled workflows after 60 days with no repository activity. The daily run commits `data/history.json` back to `main`, which counts as activity, so this should not happen while videos are being made. If a "Disabled" notice ever appears on the Actions tab, click **Enable workflow**.

## Stop switch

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
