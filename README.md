# Job Radar

Watches the careers pages of **258 companies across 11 sectors** (consulting,
aviation, hospitality & travel, FMCG, retail & e-commerce, tech, BFSI, auto &
manufacturing, logistics, pharma, media) and sends new openings that match your
filters to Telegram (and/or email). It runs free on GitHub Actions. Gemini AI
is optional.

You only give each company's careers page. On its first visit the agent works out
which job platform the page uses (Workday, Oracle, Greenhouse, Lever, Ashby,
SmartRecruiters) and reads that platform's data feed directly. For any other
site, it opens the page in a headless browser and reads the job listings off it.

```
config.yaml  ──►  fetch each company's jobs  ──►  keep matches  ──►  skip ones already seen
                                                                   │
              Telegram / email  ◄──  (optional) Gemini fit score ◄──┘
```

Supported careers sites:

| `type`            | Sites                                    | How it reads them                     |
|-------------------|------------------------------------------|---------------------------------------|
| `greenhouse`      | boards.greenhouse.io/…                   | official public API                   |
| `lever`           | jobs.lever.co/…                          | official public API                   |
| `ashby`           | jobs.ashbyhq.com/…                       | official public API                   |
| `smartrecruiters` | jobs.smartrecruiters.com/…               | official public API                   |
| `workday`         | ….myworkdayjobs.com/…                    | the JSON feed behind the careers page |
| `oracle`          | ….oraclecloud.com/hcmUI/CandidateExperience/… | the JSON feed behind the careers page |
| `page`            | any other careers page                   | Gemini reads the page (or a keyword fallback reads its links) |

How often: companies on the platforms above are checked **5 times a day**. Plain
careers pages are slower to read, so they're checked **once a day**.

---

## Setup (about 20 minutes, plus one long automatic check)

### 1. Make a Telegram bot

1. In Telegram, open **@BotFather** and send `/newbot`. Pick any name.
2. BotFather replies with a **token** like `7012345678:AAH…`. Keep it.
3. Open your new bot and send it any message, e.g. `hi`.
4. In a browser, open
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
   and find `"chat":{"id":123456789` — that number is your **chat ID**.
   (Or run `TELEGRAM_BOT_TOKEN=<token> python -m job_radar.telegram_setup`.)

### 2. (Optional) Get a free Gemini key

Go to **aistudio.google.com**, choose **Get API key**, and create a key. This
lets the agent read careers pages that aren't on a standard platform, and rate
how well each new job fits you. Without it, those features are skipped.

### 3. Put the code on GitHub

Create a new repository on github.com. Make it **Public**: GitHub Actions is
unlimited and free on public repos, and with 258 companies this setup needs more
minutes than a private repo's free quota. What's visible: the company list,
filters and the role-preference text in `config.yaml`. Your Telegram/Gemini keys
are stored as secrets and are never visible. (If you'd rather go private, cut the
list to ~80 companies and change the schedule to 2 runs a day.)

Then upload all files from this folder, keeping the folder structure
(including the `.github` folder):

- **Web:** on the empty repo page, click **uploading an existing file** and drag
  the *contents* of the `job-radar` folder in. If the hidden `.github` folder
  doesn't come along, use **Add file → Create new file**, name it
  `.github/workflows/job-radar.yml` and paste that file's contents.
- **Or command line:**
  ```bash
  cd job-radar
  git init && git add . && git commit -m "Job Radar"
  git branch -M main
  git remote add origin https://github.com/<you>/<repo>.git
  git push -u origin main
  ```

### 4. Add your secrets

In the repo: **Settings → Secrets and variables → Actions → New repository secret**.

| Secret               | Value                                        | Needed?  |
|----------------------|----------------------------------------------|----------|
| `TELEGRAM_BOT_TOKEN` | token from BotFather                         | yes*     |
| `TELEGRAM_CHAT_ID`   | your chat ID                                 | yes*     |
| `GEMINI_API_KEY`     | key from AI Studio                           | optional |
| `EMAIL_ADDRESS`      | your Gmail address                           | optional |
| `EMAIL_APP_PASSWORD` | a Gmail **app password** (not your normal one; needs 2-step verification on) | optional |
| `EMAIL_TO`           | where to send, if not the same Gmail         | optional |

\* Telegram or email: at least one.

### 5. Test notifications

1. Open the **Actions** tab. If asked, click **I understand… enable them**.
2. Click **Job Radar → Run workflow**, tick **Only send a test notification**, run.
   You should get "✅ Job Radar test" in Telegram within a minute.

### 6. Run discovery once (important with a big list)

Click **Job Radar - discover → Run workflow**. It visits all 258 careers pages,
detects each one's job platform, and commits **`discovery_report.md`** to the repo.
It takes about 1–2 hours. Open the report when it's done:

- ✅ rows are working.
- ⚠️ **0 jobs found** usually means the url is a "life at…" page rather than the
  page listing openings. Open the company's site, click through to its job
  search, and paste *that* address into `url:` in `config.yaml`.
- ❌ rows couldn't be opened (wrong address, or the site blocks bots).
  Fix the url, or set `enabled: false`.

Expect a good number of ⚠️/❌ rows on the first pass. Careers sites move and
many block automated visitors. You can send the report to Claude to fix the
urls in bulk.

### 7. Let it run

The regular schedule now takes over. On each company's first check you get one
"👀 Now tracking" summary (current openings are saved, not sent). After that you
only hear about **new** matching jobs.

If the "Save seen jobs" step fails with a permission error: **Settings → Actions →
General → Workflow permissions → Read and write permissions → Save.**

---

## Everyday use

- **Add a company:** edit `config.yaml` on GitHub (pencil icon) and add a line
  under `companies:`, e.g.
  `- {name: "Vistara", sector: "Aviation & Aerospace", url: "https://…/careers"}`.
  The platform is detected automatically on the next run.
- **Change filters:** edit `include_keywords`, `exclude_keywords`, `locations`.
- **Change times:** edit the `cron` line in `.github/workflows/job-radar.yml`
  (UTC; IST = UTC + 5:30).
- **Pause:** Actions → Job Radar → ⋯ → Disable workflow.

### Trying it on your laptop first (optional)

```bash
pip install -r requirements.txt
python -m job_radar --dry-run --show-all --only "IndiGo"
```

`--dry-run` prints instead of sending and doesn't save anything. `--show-all` lists
every job fetched with ✓ next to the ones your filters keep, which is the
quickest way to tune keywords.

---

## Good to know

- **First run per company is quiet:** existing openings are saved, not sent.
  Set `alert_existing_on_first_run: true` if you want them.
- **Broken sites tell you:** if a company fails 3 runs in a row (site changed,
  blocked, wrong URL), you get a ⚠️ message naming it.
- **Big Workday employers:** add `search:` terms so it pulls only relevant jobs
  instead of paging through thousands.
- **`type: page` sites** get a new ID if a job's title or link changes, which
  can occasionally re-alert the same job. The API-based types don't have this issue.
- **Gemini quota:** with a key, up to 40 careers pages per run are read by AI;
  the rest use keyword link-matching, which is usually good enough. Raise
  `max_calls_per_run` only if your free quota allows.
- **Long runs:** a run stops reading at 45 minutes (`max_run_minutes`), and
  anything it didn't reach is picked up by the next run.
- **Not supported on purpose:** LinkedIn, Naukri, Indeed. Their terms forbid
  scraping and they block bots. Use their built-in job alerts instead.
- **Be polite:** five checks a day is light. Don't set the schedule to every few minutes.
- **Keep-alive:** GitHub pauses scheduled workflows in repos with no activity for
  60 days. This repo commits `state/seen_jobs.json` at least once a day, so it
  stays active.

## Files

```
config.yaml                     your watchlist, filters, AI settings
job_radar/sources.py            one fetcher per careers-site type
job_radar/discover.py           detects each company's job platform; writes the report
job_radar/filters.py            keyword / location matching
job_radar/ai.py                 Gemini: read pages, score fit
job_radar/notify.py             Telegram + email
job_radar/state.py              remembers seen jobs
job_radar/__main__.py           runs everything
.github/workflows/job-radar.yml the schedule
.github/workflows/discover.yml  one-click check of the whole watchlist
state/seen_jobs.json            memory between runs (auto-updated)
tests/                          offline tests (pytest)
```
