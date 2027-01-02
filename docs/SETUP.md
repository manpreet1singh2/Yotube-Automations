# Setup guide (about 30-40 minutes, one time)

## Quick start (Hinglish)

1. Poora system GitHub Actions par chalta hai. Aapke laptop ki roz koi zaroorat nahi; laptop band ho tab bhi video banta hai.
2. GitHub har ghante ek chhota check chalata hai. Video sirf shaam 17:30 se 23:30 (India time) ke beech banta hai, din mein zyada se zyada 3 koshish hoti hain, aur ek din mein sirf ek video jaata hai. Baaki checks kuch second mein hare (green) "skipped" dikhte hain: yeh normal hai.
3. Ek baar zaroor karein: Google Cloud > Google Auth Platform > Audience > **Publish app**. Status "In production" hona chahiye, warna YouTube login 7 din mein expire ho jaata hai.
4. Login expire ho jaye to GitHub issue "YouTube login expired: action needed" banta hai aur us din sirf practice video banta hai (upload nahi). Tab laptop par `python scripts/youtube_auth.py` chalayein, sign in karein, jo token print ho use GitHub Secret `YOUTUBE_REFRESH_TOKEN` mein daal dein. Issue agle safal upload par khud band ho jaata hai.
5. Web application wala OAuth client ho to `python scripts/youtube_auth.py --port 8080` chalayein.
6. Video aapke YouTube channel Beast-Punjab-5 par dikhega (YouTube Studio > Content). Test video ke liye Actions > Daily video > Run workflow (Dry run ticked), phir run page ke neeche Artifacts se download karein.
7. Kaam kaisa chal raha hai: repository ka **Actions** tab dekhein. Fail hone par GitHub issue "Daily video run failed" banta hai aur email aata hai.
8. Band karne ke liye: Settings > Secrets and variables > Actions > **Variables** > New variable `CHANNEL` = `off`. Dobara chalane ke liye variable delete karein.

You need: a Google account that owns the YouTube channel, the GitHub account that owns the repository `manpreet1singh2/Yotube-Automations`, and a computer with Python 3 (to run one helper script, now and again when the login must be renewed). Nothing here costs money. If any page asks for a credit card or a "free trial", stop: you are on the wrong page.

Secrets already set on the repository: `GEMINI_API_KEY`, `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`. Not set (optional): `PEXELS_API_KEY`, `PIXABAY_API_KEY`, `OPENVERSE_CLIENT_ID`, `OPENVERSE_CLIENT_SECRET`. If you only need to check the result or fix the login, go to "Sign in again" and "When a day fails" below.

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
5. Go to **Google Auth Platform > Audience** and click **Publish app**, then confirm. The status must say **In production**.
   - **Why this matters:** while the status is "Testing", Google expires the refresh token after about **7 days** and the channel stops uploading every week. "In production" removes that expiry.
   - Because the YouTube permissions are "sensitive", Google shows an "unverified app" warning when you sign in. For your own channel that is normal: click **Advanced > Go to Wealth Stories (unsafe)**. You do not need to submit the app for verification.
6. Under **Data Access** (Scopes) you may add `.../auth/youtube.upload` and `.../auth/youtube.force-ssl`. The helper script requests both anyway.

If you are not sure which status you have: open the same Audience page and read the **Publishing status**.

## Step 4. OAuth client and the refresh token

1. Go to **APIs & Services > Credentials > Create credentials > OAuth client ID**.
2. Choose one application type:
   - **Desktop app** (simplest): name it `desktop`. No redirect address is needed.
   - **Web application**: under **Authorised redirect URIs** add exactly `http://127.0.0.1:8080`. Then always run the script with `--port 8080`.
3. Click **Create**. Copy the **Client ID** and **Client secret** (you can find them again later in Credentials).
4. On your computer, open a terminal in the project folder and run:
   ```bash
   pip install requests
   python scripts/youtube_auth.py
   ```
   For a Web application client use `python scripts/youtube_auth.py --port 8080`.
5. Paste the Client ID and Client secret when asked (the secret is hidden while you type). Your browser opens: choose the Google account that **owns the YouTube channel** (if you have several channels, pick the right one on the next screen), click **Advanced > Go to ... (unsafe)**, then **Continue/Allow** for both permissions.
6. The terminal prints a long **refresh token**. Copy it. It is not saved anywhere unless you use `--save-env`. If you lose it, run the script again.

Script options:

| Option | What it does |
|---|---|
| `--port 8080` | Use port 8080 on your computer for the sign-in reply. Needed for a Web application client. |
| `--account you@example.com` | Pre-selects that Google account on the sign-in page (the one that owns the channel). |
| `--save-env` | Adds `YOUTUBE_REFRESH_TOKEN=...` to a git-ignored `.env` file in the project folder instead of printing it. This is for running on your own computer. GitHub does not read that file: you still must put the token into the GitHub secret. Use the plain run if you want to copy the token. |

## Step 5. Add the secrets to GitHub

1. Open https://github.com/manpreet1singh2/Yotube-Automations/settings/secrets/actions
   (or: repository > **Settings** > **Secrets and variables** > **Actions**).
2. Click **New repository secret** for each. The name must match exactly. To change an existing secret, click its pencil icon and paste the new value.

   | Name | Value | Needed |
   |---|---|---|
   | `GEMINI_API_KEY` | key from Step 1 | required |
   | `YOUTUBE_CLIENT_ID` | Client ID from Step 4 | required |
   | `YOUTUBE_CLIENT_SECRET` | Client secret from Step 4 | required |
   | `YOUTUBE_REFRESH_TOKEN` | token from Step 4 | required |
   | `CLOUDFLARE_API_TOKEN` | Step 6 | optional backup AI |
   | `CLOUDFLARE_ACCOUNT_ID` | Step 6 | optional backup AI |
   | `PEXELS_API_KEY` | Step 7 | optional more photos |
   | `PIXABAY_API_KEY` | Step 7 | optional more photos |
   | `OPENVERSE_CLIENT_ID` | Step 7 | optional more photos |
   | `OPENVERSE_CLIENT_SECRET` | Step 7 | optional more photos |

   These are the only secrets. `GITHUB_TOKEN` (used to open the failure issue and save history) is provided by GitHub automatically.

The repository is public, but secrets are hidden: nobody can read them, and they are not shown in logs.

Without all three YouTube secrets, a scheduled run makes one dry run per day (a test video you can download) and a manual non-dry run stops at once with a clear message.

## Step 6. Optional: Cloudflare Workers AI (backup when Gemini's free quota ends)

The scripts are written by Gemini first. When Gemini's free quota for the day is used up, the code continues with Cloudflare Workers AI. Without these two secrets the code skips Cloudflare silently and relies on Gemini alone.

1. Sign up free at https://dash.cloudflare.com/sign-up. Stay on the **Free** plan; never add a card.
2. Account ID: in the dashboard, open **Workers AI** (or **Workers & Pages**); the Account ID is shown on the page or in the right-hand side panel. Put it into `CLOUDFLARE_ACCOUNT_ID`.
3. Token: **My Profile > API Tokens > Create Token**, use the **Workers AI** template (permission: Account > Workers AI > Read/Edit). Leave **Client IP Address Filtering** empty: GitHub runs from a different address every time, and a token limited to your own address answers "401 Authentication error" there. Then **Continue to summary > Create Token**. Copy it at once (it is shown once). Put it into `CLOUDFLARE_API_TOKEN`.
4. The free plan gives 10,000 "neurons" a day and stops hard when they are used; nothing is billed. The code stops using Cloudflare for the day at 80% of that. Some models may be unavailable on the free plan; the code then skips them.
5. If Cloudflare answers "401 Authentication error", the token is wrong, revoked, expired or limited to an IP address: create a new one without IP filtering. The code then skips Cloudflare for that run and the video is still made with Gemini.

Names and menus in Cloudflare's dashboard change now and then; if a name differs, look for "Workers AI" and "API Tokens".

## Step 7. Optional: free picture keys (more real photos and clips)

Without these keys the channel still works: it uses Wikimedia Commons photos and short clips, and designed graphic cards. Measured without keys, real photos filled about 10 to 35 percent of a video and cards the rest. Free keys raise that.

- **Pexels:** sign up free at https://www.pexels.com/api/ and copy the key. Secret name `PEXELS_API_KEY`.
- **Pixabay:** sign up free at https://pixabay.com/api/docs/ and copy the key (shown on that page when logged in). Secret name `PIXABAY_API_KEY`.
- **Openverse** (openly licensed photos from many collections): without an application it allows only about 10 searches a day from one address, which GitHub's shared machines use up quickly. Registering an application is free and needs only an email address; the steps are in [MEDIA_LICENSES.md](MEDIA_LICENSES.md), section 1c. Secret names `OPENVERSE_CLIENT_ID` and `OPENVERSE_CLIENT_SECRET`.

Details and credits: [MEDIA_LICENSES.md](MEDIA_LICENSES.md).

## Step 8. Check that everything is connected (1 minute)

1. Actions tab > **Daily video** > **Run workflow**. Tick **Only check the setup (preflight); make no video**, then click the green **Run workflow** button.
2. Open the run. The summary shows a table: each secret present, Gemini key valid (and which model it will use), YouTube login works (and the **name of your channel**), ffmpeg, voice models, fonts and Hindi text shaping.
3. Every line must say `pass`. A `FAIL` line says what to fix (for example "secret YOUTUBE_REFRESH_TOKEN MISSING"). This check uploads nothing. Every daily run also does the same check first and shows it in its summary; in a daily run a failed check only reports, it does not stop the run.

## Step 9. First test: a dry run

1. Open the repository's **Actions** tab. If GitHub asks, click **I understand my workflows, go ahead and enable them**.
2. Click **Daily video** on the left, then **Run workflow**.
3. Inputs: **Dry run** (ticked by default: makes the video, uploads nothing), **Kind of video** (`auto`, `documentary`, `opportunity`), **Language** (`auto`, `en`, `hi`), **Only check the setup** (leave unticked). Click the green **Run workflow** button.
4. Wait (typically 20-60 minutes). Click the run to watch. A green tick means it worked.
5. Scroll to the bottom of the run page, **Artifacts**. Download **test-video** (the MP4 and thumbnail) and **run-details** (script, sources, checks, metadata). Artifacts are deleted after 3 days.
6. Watch the video and read the script and sources. A dry run uploads nothing and does not change the history.
7. Also try the other language, and "documentary" vs "opportunity".

If a run fails, open it, click the red step and read the last lines. A message "Not published: ..." is the safety system working: the video was not good enough or not supported by sources, so it was not uploaded.

## Step 10. Switching on

The channel publishes automatically once the three YouTube secrets and the Gemini key exist.

GitHub starts scheduled runs hours late on this repository (5 to 8 hours has been normal), so fixed times cannot be trusted. The workflow is therefore woken every hour and a small script looks at the clock in India time. These settings are near the top of `.github/workflows/daily.yml`:

| Setting | Default | Meaning |
|---|---|---|
| `WINDOW_START` | 17:30 | Before this time a scheduled check does nothing |
| `WINDOW_END` | 23:30 | From this time on it does nothing either |
| `MAX_ATTEMPTS` | 3 | Failed attempts allowed per day |
| `MIN_GAP_MINUTES` | 90 | Pause after a failed attempt |
| `LAST_CHANCE` | 20:30 | From this time, or on the third attempt, a spare script may be used |

The day's video is normally made by the first check after 17:30 and is on YouTube 20 to 60 minutes later. Every other hourly check ends green after a few seconds and is marked as skipped; many of those in the Actions list are normal. The channel day is decided when a run starts (India time). To test a real upload once, run the workflow manually and **untick Dry run** (manual runs ignore the clock). Check YouTube Studio afterwards.

GitHub switches off scheduled workflows after 60 days with no repository activity. The daily run commits `data/history.json` to `main`, which counts as activity. If a "Disabled" notice ever appears on the Actions tab, click **Enable workflow**.

## Sign in again (when the YouTube login stops working)

Symptom: a GitHub issue "YouTube login expired: action needed". The login is checked at the start of every run, before any AI quota is spent. While it is broken, scheduled runs make one practice video a day (artifact `dry-run-<date>`, kept 3 days) and upload nothing. The issue closes by itself after the next successful upload. Causes: the Google app was still in "Testing" (fix: Step 3, point 5), you changed the Google password, you removed the app at https://myaccount.google.com/permissions, or the token was unused for 6 months.

1. Check Step 3: the app status must be **In production**.
2. On your computer run `python scripts/youtube_auth.py` (add `--port 8080` for a Web application client; add `--account your@gmail.com` to pick the account).
3. Sign in with the account that owns the channel and allow both permissions. If Google does not give a token, remove the app at https://myaccount.google.com/permissions and run again.
4. Copy the printed token. Go to Settings > Secrets and variables > Actions, click the pencil next to `YOUTUBE_REFRESH_TOKEN`, paste, save.
5. Run **Daily video** with **Only check the setup** ticked. The "youtube login" line must say `pass` and show your channel name.
6. The next scheduled check inside the evening window works again. If today's window is over, tomorrow continues normally.

## Voice

The default voice is **Piper**: free, runs inside GitHub, no daily limit. The voice files (about 60 MB each) are downloaded on the first run and then cached. Google's **Gemini voice is opt-in** because its free tier allows only a few requests per day: to try it, change `engine_order` under `voice:` in `config/channel.yaml` to `["gemini", "piper"]`. Details: [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).

## When a day fails (what you will see)

The system retries by itself, so many problems never reach you:

1. **Another subject.** If a subject cannot make a good video (too few sources, no source outside Wikipedia and Wikidata for a documentary, the script fails its checks), the run tries the next subject, up to 3 per run.
2. **Another attempt.** If the whole run fails, a later check the same evening tries again (at least 90 minutes later, at most 3 attempts a day) and skips subjects that already failed that day.
3. **Self-repair.** If a video was uploaded but the run died before saving, the next run finds the video on YouTube and records it. It never uploads a second one.
4. **Spare script.** After a day's video is published, the run writes one spare documentary script, reviews it, checks its length with the real voice and keeps it in `data/reserve/` (at most 3, each usable for 21 days). If an attempt from 20:30 on, or the day's third attempt, cannot produce a new script (for example the free AI quota is gone), it makes and publishes the video from a spare script instead. This works even when the AI is completely unavailable. A spare in the day's planned language is preferred, otherwise the oldest is used; the history records `from_reserve`.

If all runs of the day fail, no video is posted that day and nothing is made up. You will see:

- A **red cross** on the run in the Actions tab.
- A **GitHub issue** "Daily video run failed" (label `daily-run-failed`) with the reason, the subjects tried and a link to the run. GitHub emails you when it is created (check https://github.com/settings/notifications). One issue is reused: later failures update it, and it is **closed automatically** after the next successful run.
- After every upload the run asks YouTube whether the video exists, is public and is processing, and each later run checks the previous video again. If YouTube removed, rejected, blocked or hid a video, an issue "A published video needs attention" says why. No second video is uploaded for that day.
- On every run, a **summary page**: subject, language, length, a table of checks, and the video link or the failure reason.
- In `data/history.json` the day is marked `published: false` with the reason. Failed-day records older than 60 days are removed. A failed record never blocks a retry and is replaced when a video is published.
- The written files of a failed run (script, research, checks, metadata, rejected subjects) are in **Artifacts > run-details** (kept 3 days). The video file of a failed run, if one was made, is in **test-video**.

| Reason shown | What to do |
|---|---|
| `Gemini is unavailable (quota or outage)` | Nothing first: free quota resets daily and later attempts retry. If it repeats for days, run the setup check and look at the Gemini key. |
| Issue "YouTube login expired: action needed" / `refresh token was rejected` | Sign in again (section above). |
| `secret ... MISSING` / `YouTube secrets missing` | Add the secret (Step 5). |
| `No subject could be turned into a video` | Usually temporary. Read the subjects tried and their reasons. Act only if it happens every day. |
| `The channel day changed ... not publishing a late video` | Nothing. The run ended after midnight IST; the next day continues normally. |
| `Final checks failed` | Nothing. The built video failed a quality check and was not uploaded. Open run-details > `qa.json` if you want the detail. |

## How to stop the channel

- **Quickest:** repository > **Settings > Secrets and variables > Actions > Variables > New repository variable**: name `CHANNEL`, value `off`. All runs are then skipped. Delete the variable (or set another value) to resume.
- Or: Actions tab > **Daily video** > the `...` menu > **Disable workflow**.
- Stopping does not remove videos already on YouTube; delete or hide them in YouTube Studio.

## Changing things

Edit `config/channel.yaml` on GitHub (click the file, the pencil icon, then **Commit changes**):

- **Language:** `channel.language_mode`: `alternate`, `en` or `hi`.
- **Kind of video:** `channel.kind_mode`: `alternate` (documentary / opportunity on a 4-day cycle) or fix one.
- **Privacy:** `publish.privacy`: `public`, `unlisted` or `private`. Use `unlisted` for your first real tests.
- **Tags:** `publish.default_tags`.
- **Script repairs:** `writing.max_revisions` (default 3): how many times a script that fails its review is repaired and reviewed again before the subject is thrown away. A repair round costs about 2 to 6 AI requests, a new subject about 20, so a higher number saves free quota on a bad day. `writing.holistic_block_above` (default 3) is how many matter-of-taste issues (story flow, filler) are tolerated; unsupported facts always block.
- **Backup reviewer:** if every strong reviewing model is out of free quota for the day (or the AI service is down), a lighter model (Gemma, `llm.light_review_chain`) reviews the script instead, so that the day is not lost. It is used only in that case, it needs no extra key or setup (it uses the same Gemini key), and it is asked more pointed questions because it is less strict. Clearing the list switches it off. Details: [GEMINI.md](GEMINI.md), "Light reviewers".
- **AI disclosure label:** `publish.contains_synthetic_media` (default `true`), see [YOUTUBE.md](YOUTUBE.md).
- **Time of day:** change `WINDOW_START`, `WINDOW_END` and `LAST_CHANCE` near the top of `.github/workflows/daily.yml` (India time, see Step 10). Leave the `cron:` line alone: it only wakes the check every hour.

More: [YOUTUBE.md](YOUTUBE.md), [LIMITATIONS.md](LIMITATIONS.md), [VOICE_AND_VIDEO.md](VOICE_AND_VIDEO.md).
