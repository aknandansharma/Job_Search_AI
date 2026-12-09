# Job Search AI

A Telegram bot that reads your resume with AI, finds matching jobs (company career pages, and LinkedIn / Naukri / Hirist job-alert emails) and sends them to you within 30 minutes, and watches your Gmail inbox for recruiter mail. It drafts replies for you, but a mail is sent only when you tap Send.

The full requirements and design are in [Doc/Job_Search_AI_Project_Guide.md](Doc/Job_Search_AI_Project_Guide.md).

## Build status

| Phase | What it adds | Status |
|---|---|---|
| 1 | Bot, owner lock, resume parsing, profile commands | ✅ Built |
| 2 | Job search (company career boards, Remotive, Remote OK; Adzuna optional), scoring, `/jobs`, `/saved` | ✅ Built |
| 3 | Scheduled job alerts with quiet hours, `/alerts on\|off` | ✅ Built |
| 4 | Gmail watcher and recruiter-mail alerts, `/mail on\|off` | ✅ Built (needs a Gmail app password to run) |
| 5 | AI reply drafts with Send / Edit / Cancel, `/stats` | ✅ Built (needs a Gmail app password to run) |
| 6 | Health check, JSON logs, AI usage warning, Docker, deployment | ✅ Built |
| 7 | LinkedIn / Naukri / Indeed jobs (JSearch), **Apply** buttons, apply by email with your resume, 📋 Job list, 📌 Applied jobs, menu buttons | ✅ Built (LinkedIn & Naukri need a free RapidAPI key) |
| 8 | Jobs from LinkedIn / Naukri / Hirist / Instahyre job-alert emails, searches every 30 minutes, SmartRecruiters boards (49 companies), 🆕 Newest jobs, live application updates | ✅ Built (needs job alerts turned on at each site) |
| 9 | LinkedIn "we're hiring" posts (Tavily web search), paste any hiring post to apply by email | ✅ Built (needs a free Tavily key) |

## What you need

- Python 3.12 or 3.13 (or Docker, see [Running it 24/7](#running-it-247))
- A Telegram bot token from @BotFather, and your numeric chat ID from @userinfobot
- An OpenAI API key from [platform.openai.com](https://platform.openai.com/api-keys) (paid, billed per use). Any OpenAI-compatible provider, such as Gemini's free tier, also works.
- A free MongoDB Atlas M0 cluster and its `mongodb+srv://` connection string
- For mail alerts (optional): a Gmail address with 2-Step Verification on, and an app password

Section 12 of the guide walks through getting each of these.

## Setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # Windows: copy .env.example .env
```

Fill in `.env`. These are required:

| Variable | Where it comes from |
|---|---|
| `TELEGRAM_BOT_TOKEN` | @BotFather |
| `ALLOWED_CHAT_ID` | @userinfobot (your numeric ID) |
| `AI_API_KEY` | OpenAI → API keys |
| `AI_MODEL` | `gpt-6.2-sol` (accurate, about 7 s per resume) or `gpt-5.4-mini` (faster and cheaper, about 2 s) |
| `AI_DAILY_LIMIT` | A daily request count. At 80% and 100% you get a Telegram warning; the bot keeps working |
| `MONGO_URI` | Atlas → Connect → Drivers |

MongoDB Atlas only accepts connections from IP addresses on its list (Atlas → Security → **Network Access**). If your internet IP changes, the bot fails to start with `SSL: TLSV1_ALERT_INTERNAL_ERROR`; add your new IP there, or `0.0.0.0/0` to allow any IP (the password still protects the data).

Job search works without any keys:

| Variable | What it does |
|---|---|
| `COMPANY_BOARDS` | Company career boards to check (Lever, Greenhouse, Ashby, SmartRecruiters). Unset = a starter list of 49 companies with tech jobs in India (Bosch, Freshworks, Swiggy, Zscaler, Experian, MongoDB, Okta, Databricks, Sarvam AI...). Add the companies you want to work for. |
| `COMPANY_BOARDS_MAX_AGE_DAYS` | How old a company-board job may be when first seen. Default 7 |
| `MIN_SCORE` | Jobs scoring below this (0–100) are hidden. Default 40 |
| `JOB_SEARCH_INTERVAL_HOURS` | How often job alerts search. Default 0.5 (30 minutes). Sources with tight limits (Remotive, JSearch) pace themselves whatever this is. Use `0.0167` (1 minute) only for testing |
| `QUIET_HOURS_START`, `QUIET_HOURS_END` | No job alerts between these hours (default 23 and 7, in `TIMEZONE`). Set both to the same hour to turn quiet hours off |
| `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Optional. Adzuna's API now needs a card and a paid plan (as of December 2026), so it is skipped while these are empty |

Remotive and Remote OK need no keys.

**LinkedIn, Naukri, Indeed and Glassdoor jobs** come through JSearch, an API over Google's job search (no scraping, no login). Its free plan has 200 requests a month with a hard limit, so it can't charge you:

1. Sign up at [rapidapi.com](https://rapidapi.com), open the **JSearch** API (by OpenWeb Ninja / letscrape) → **Pricing** → subscribe to **Basic ($0.00)**.
2. Copy your **X-RapidAPI-Key** and put it in `.env` as `RAPIDAPI_KEY=...` (with `JSEARCH_ENABLED=true`), then restart or redeploy.

| Variable | What it does |
|---|---|
| `JSEARCH_MONTHLY_LIMIT`, `JSEARCH_DAILY_LIMIT` | The bot stops asking JSearch at these counts (default 190 a month, 6 a day), so it stays inside the free 200. Each run asks about one of your roles, in turn |
| `JSEARCH_DATE_POSTED` | `today`, `3days` (default) or `week` |
| `APPLY_DAILY_LIMIT` | At most this many application emails a day (default 15), to protect your Gmail's reputation |

### Gmail (for mail alerts and replies)

1. Turn on **2-Step Verification** for your Google account.
2. Open [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords), create an app password named "JobSearchAI" and copy the 16 letters.
3. In Gmail → Settings → **Forwarding and POP/IMAP**, make sure IMAP is enabled.
4. Put the values in `.env` and restart the bot:

| Variable | Value |
|---|---|
| `GMAIL_ADDRESS` | your Gmail address |
| `GMAIL_APP_PASSWORD` | the 16-letter app password (spaces are fine) |
| `MAIL_CHECK_MINUTES` | how often the inbox is checked. Default 15 |

Without these, everything else works and `/mail` explains how to set it up. The app password lives only in `.env`: it is never stored in the database or written to the logs. If it leaks, revoke it on the same Google page.

### LinkedIn "we're hiring" posts (Tavily)

Many LinkedIn posts are public, and search engines index them. The bot asks [Tavily](https://tavily.com), a web search API, for recent hiring posts for one of your roles at a time ("site:linkedin.com/posts hiring Full Stack Developer India"). No LinkedIn login, no scraping. Free plan: 1,000 searches a month, no card.

1. Sign up at [tavily.com](https://tavily.com) and copy the API key (`tvly-...`).
2. Put it in `.env` as `TAVILY_API_KEY=...`, then restart or redeploy.

| Variable | What it does |
|---|---|
| `TAVILY_API_KEY` | Your Tavily key. Empty = LinkedIn posts are skipped |
| `LINKEDIN_POSTS_MONTHLY_LIMIT`, `LINKEDIN_POSTS_DAILY_LIMIT` | The bot stops at these counts (default 900 a month, 28 a day), inside the free 1,000. The daily share is spread over the waking day (28 a day = one every 34 minutes) |
| `LINKEDIN_POSTS_ENABLED` | `false` turns it off |

A post is free text, so the role, company and place are read with patterns ("Siemens is hiring a Full Stack Developer", "Role: SDE-2", "Location: Pune"); posts without a tech role, from job seekers (#OpenToWork) or not about India are dropped. A post's time comes from its LinkedIn id, which holds the moment it was published. Search engines index posts a few days late, so posts up to 7 days old are kept, and each card shows its exact age. When the post has the recruiter's email, the card has **📧 Apply by email**.

**Paste a post.** Copy any hiring post (LinkedIn, WhatsApp, Telegram...) and paste it into the chat. The bot reads the role, place and recruiter email from it and sends a job card with 📧 Apply by email. Text you type while editing a draft is never taken for a post.

### LinkedIn, Naukri, Hirist and Instahyre jobs without a key (job-alert emails)

These sites don't allow bots to read their pages, but they email you new jobs. With Gmail connected, the bot reads those emails (read-only; nothing is marked read or deleted) and turns every job card into a Telegram job with its Apply link. Set it up once on each site, **using the Gmail address in `GMAIL_ADDRESS`**:

- **LinkedIn**: Jobs → search for a role (e.g. "Node.js Developer", location India) → turn on **Set alert**. Repeat for each role. In Settings → Notifications → Job alerts, choose email.
- **Naukri**: Jobs → **Create job alert** with your keywords, experience and cities.
- **Hirist, Instahyre, iimjobs, foundit, Cutshort, Wellfound**: turn on job-alert emails in each site's settings.

If those alerts go to another email address, forward them to this Gmail with a Gmail filter (the original sender is kept).

| Variable | What it does |
|---|---|
| `JOB_ALERT_MAILS` | `true` (default) reads job-alert emails during every search. `false` turns it off |

Only senders from these sites are read (LinkedIn's job-alert addresses, naukri.com, hirist.com, instahyre.com...). The jobs are stored; the emails are not.

## Run

```bash
python -m app.main
```

Then, in Telegram:

1. Send `/start` to your bot.
2. Send your resume as a PDF file. The bot replies with the profile it extracted.
3. Check it with `/profile` and correct anything:
   - `/setrole Full Stack Developer, Node.js Developer`
   - `/setexp 3`
   - `/setskills Node.js, React, MongoDB`
   - `/setlocation Kolkata, Bengaluru, Remote`

4. Send `/jobs` to search all sources now. Each match arrives as its own message with **Open job**, **⭐ Save**, **👎 Not relevant** and **✅ Applied** buttons. `/saved` lists the jobs you saved.
5. Job alerts then arrive on their own every 30 minutes. `/alerts` shows when the next check is; `/alerts off` stops them.
6. With Gmail set up, recruiter mails arrive as alerts with **✍️ Draft reply** and **🙈 Ignore**. `/mail off` stops them.
7. `/stats` shows jobs found, saved and applied, mails received and replied, and today's AI calls.

The bot uses long polling, so it needs no public URL. Stop it with Ctrl+C. Only one copy of the bot can run at a time: a second copy makes Telegram reject both with a "Conflict" error.

## How Phase 1 behaves

- **Owner only.** Messages from any chat other than `ALLOWED_CHAT_ID` are dropped before any handler runs, and every handler checks again.
- **One AI call per resume.** The profile is stored in MongoDB. Uploading the same PDF again does not call the AI. Only a different file does.
- **Your edits are kept where possible.** A new resume replaces roles, skills, keywords and experience. Locations you set by hand are kept if the new resume names none.
- **Friendly errors** for Word files, images, files over 5 MB, damaged or password-protected PDFs, scanned PDFs, AI rate limits and timeouts, and AI replies that aren't valid JSON. Invalid JSON gets one automatic retry asking the AI to fix it.
- **Secrets stay out of logs.** Logs go to the console and to `logs/app.log` (rotated at 1 MB, 5 files kept). The bot token, API keys, Mongo password and Gmail app password are masked.
- The last uploaded resume is saved to `data/resume.pdf`. Both `data/` and `logs/` are git-ignored.

## How job search behaves (Phase 2)

- **Sources run in parallel.** If one fails (wrong key, timeout), the others still return jobs, and the summary message says which one failed.
- **Company career boards** (guide section 16, version 1.3): public Greenhouse, Lever, Ashby and SmartRecruiters feeds. Free, no key, posted by the company itself. Only jobs in India, or remote and open to India, are kept. Find a company's board name in its careers links (`jobs.lever.co/<board>`, `boards.greenhouse.io/<board>`, `jobs.ashbyhq.com/<board>`, `jobs.smartrecruiters.com/<Company>`) and add it to `COMPANY_BOARDS`.
- **Job-alert emails**: LinkedIn, Naukri, Hirist, Instahyre, iimjobs, foundit, Cutshort, Wellfound, Indeed and Glassdoor alert emails in your Gmail. Each site's job links are recognised by their address (tracking redirects are unwrapped), and the card around the link gives the title, company, place, experience and salary. A job's time is the email's time. LinkedIn, Indeed, Glassdoor and Wellfound jobs outside India are dropped.
- **Freshness.** Adzuna: posted in the last 24 hours. JSearch: the last 3 days (each role is asked about every day or two). Company boards: last 7 days (few companies post daily, and you still only see each job once). Remotive and Remote OK: last 48 hours, because their free feeds are deliberately delayed by about a day (Remotive's terms say "Jobs displayed are delayed by 24 hours"). With a strict 24-hour window they would never return anything.
- **Remote jobs must be open to India.** Remote jobs limited to other regions ("US Only", "Europe", and so on) are dropped. Worldwide, Asia, APAC and India are kept.
- **Match score 0–100, no AI** (section 10.4): 60 points for your skills found in the job, 25 for the title matching one of your roles, 15 if the job's experience range fits yours (or isn't stated). Spelling variants count: "Node.js", "NodeJS" and "node.js" all match, and a stack counts as its parts ("MERN" = MongoDB, Express, React, Node.js). Jobs below `MIN_SCORE` are hidden.
- **Job-alert cards are scored on what they show**, since there's no description: 60 for the title (your role, or one of your skills in it; a partial title match is squared, so "Java Developer" doesn't pass for "Node.js Developer"; non-tech titles get 0), 25 for skills named on the card or in its link, 15 for experience.
- **Never shown twice.** Jobs are stored with an id per source plus a fingerprint (title + company + city), so the same job from two sources, or from two runs, is shown once.
- **At most 10 per run**, best score first. Any extras wait for the next `/jobs`.
- **Profile edits apply straight away.** Unsent jobs are re-scored against your current profile on every run.
- **Rate rules respected.** Company boards: one request per board, plus one per fresh tech job in India on Greenhouse and SmartRecruiters (cached). Adzuna: at most 6 calls per run (role × city). Remotive: at most 4 checks a day, 4 hours apart. Remote OK: results cached for an hour. JSearch: its daily share is spread over the waking day (6 a day = one every 2 h 40 min). Remotive and Remote OK jobs link back to their pages and name them as the source, as both require.

## Applying (Phase 7)

Every job card has **Apply** buttons:

- **📧 Apply by email (resume attached)** appears when the post gives a recruiter address ("share your CV at hr@acme.com"). The bot writes the application: with AI when it can, otherwise from a plain template (you're told which). You see the whole email, the recipient and the attachment first.
  - **✅ Send with resume** sends it from your Gmail with your resume PDF attached. Nothing is sent without this tap (FR-20); a second tap can't send twice.
  - **✏️ Edit text**: send your own text. **🤖 AI rewrite**: tell the AI what to change. **❌ Cancel** discards it.
  - Only real recruiter addresses are used: job-board, no-reply, privacy and accessibility addresses are ignored. One application per job, and at most `APPLY_DAILY_LIMIT` a day.
- **🚀 Apply on LinkedIn / Naukri.com / the site ↗** opens the post. Apply there, then tap **✅ Applied** so it's tracked. (Applying on LinkedIn or Naukri automatically is against their terms, so the bot never does it.)

The buttons under the message box:

| Button | Command | What you get |
|---|---|---|
| 🔎 Find new jobs | `/jobs` | Searches now and sends new matches. If nothing is new, the job list follows |
| 🆕 Newest jobs | `/newest` | Every tech job in India from the last 3 days, newest first, whatever its score (sales, HR and teaching roles are left out). 10 per page, with ◀ Back / More ▶ |
| 📋 Job list | `/list` | Your best matches from the last 7 days that you haven't applied to or dismissed, 10 per page. Tap a number to open a job with its Apply buttons |
| 📌 Applied jobs | `/applied` | Everything you applied to: by email (to whom) or on the site, with dates, and the latest news on each |
| ⭐ Saved jobs | `/saved` | Jobs you saved |

**Live application updates.** When a new email is about one of your applications, its alert starts with "📌 About your application: <job> at <company>", and 📌 Applied jobs shows the latest update. Such mail is always alerted, even a portal notification ("Your application was viewed by Acme") or while the AI has no credits. An email is linked when it replies to the application email the bot sent, comes from the address or company domain you applied to, or names the company in the sender's name or in a subject about your application.

Your resume PDF is stored in MongoDB when you send it (even if the AI can't read it at that moment), so the server always has it to attach. A resume kept only in `data/resume.pdf` by an older version is moved into MongoDB when the bot starts.

## How job alerts behave (Phase 3)

- **Every `JOB_SEARCH_INTERVAL_HOURS`** (default 30 minutes), starting one minute after the bot starts. The search is the same as `/jobs`, and the two never run at the same time.
- **Only new jobs** (FR-13). A job already sent by an alert or by `/jobs` is never sent again. When nothing new matches, you get no message at all.
- **Quiet hours.** Between 23:00 and 07:00 nothing is sent; a check that falls in that window moves to 07:00.
- **`/alerts on|off`** is saved in your profile, so it survives restarts. Turning alerts on runs a check straight away.

## How mail alerts and replies behave (Phases 4–5)

- **Checked every `MAIL_CHECK_MINUTES`** over IMAP. The inbox is opened read-only and mails are fetched with `BODY.PEEK`, so **they stay unread** in Gmail. On the very first check, only mails from the last 24 hours are looked at, never your whole inbox history.
- **Free keyword filter first** (section 10.6). Only mails mentioning words such as interview, shortlist, application, assessment, offer, HR or recruiter go to the AI. Newsletters (mailing-list headers), job-portal blasts (no-reply mail from Naukri, LinkedIn, Indeed and others), auto-replies and your own mails are skipped without an AI call.
- **The AI sorts each one**: shortlisted, interview, assessment, rejection, offer or other, with a one-or-two-line summary, and decides whether it is important and needs a reply. Only important mails send you an alert. If the AI is down, the mail is alerted anyway rather than lost.
- **Alerts between 23:00 and 07:00 arrive silently** (no notification sound).
- **Privacy.** Only headers, IDs, the AI summary and your draft are stored. The mail body is never stored or logged; when you ask for a draft, the bot reads the mail from Gmail again.
- **✍️ Draft reply** asks the AI for a short, polite reply that uses only facts from your profile and leaves `[placeholders]` for anything it doesn't know (time slots, notice period, CTC…). The draft is shown with **✅ Send**, **✏️ Edit** and **❌ Cancel**.
- **✏️ Edit**: type what to change ("make it shorter", "say I'm free Thu/Fri after 6 pm") and a new version replaces the old one. `/cancel` keeps the current draft.
- **✅ Send** sends the reply over Gmail SMTP as a proper reply in the same thread (`In-Reply-To` and `References`). It goes to the sender (or their Reply-To address), not to everyone on the mail.
- **Nothing is ever sent without your Send tap** (FR-20). The sender refuses to send unless it is told you approved, and the bot only says so from the Send button. Send is also refused when the draft still has `[placeholders]`, when the button belongs to an older version of the draft, or when the reply was already sent, so a double tap cannot send twice.
- **❌ Cancel** discards the draft and sends nothing. **🙈 Ignore** marks the mail as ignored; you can still draft a reply later.

## Health check and logs (Phase 6)

- **`GET /health`** on `http://127.0.0.1:8765/health` (`HEALTH_HOST`, `HEALTH_PORT`; `HEALTH_PORT=0` turns it off). It returns 200 with `"status": "ok"` when Telegram polling and MongoDB both work, and 503 otherwise, plus the times of the last job search and mail check. It never shows secrets, your chat ID or mail details. If the port is taken, the bot logs a warning and keeps running.
- **Logs** rotate at 1 MB (5 files). `LOG_FORMAT=json` writes one JSON object per line, which Docker uses. Secrets are masked in both formats.
- **AI usage warning.** The bot counts AI calls per day and sends you a Telegram message at 80% and at 100% of `AI_DAILY_LIMIT`.

## Running it in the background on your Mac

Instead of keeping a terminal open, let macOS run the bot as a background service (`launchd`). It starts at every login and restarts by itself after a crash or a failed start (for example when the network isn't up yet):

```bash
scripts/mac_service.sh install     # install and start (stops a copy already running from this folder first)
scripts/mac_service.sh status      # running? plus the health check
scripts/mac_service.sh restart     # after changing .env or the code
scripts/mac_service.sh logs        # follow logs/app.log (Ctrl+C stops following, not the bot)
scripts/mac_service.sh uninstall   # stop it (and a copy started by hand) and remove it from login
```

The service writes its logs only to `logs/app.log` (rotated). If it can't start at all, for example because of a bad `.env`, the reason is in `logs/service.log`. macOS may ask once whether Python may access the Documents folder; allow it, because the project lives there. The bot pauses while the Mac sleeps and carries on when it wakes.

## Running it 24/7

On your Mac, the bot only runs while the Mac is on and awake. To keep it running all the time, even with the laptop off, run it on an always-on Linux server. The bot needs no open ports and no domain: it talks to Telegram, MongoDB Atlas, Gmail and OpenAI only by connecting out.

### 1. Get a server (one time)

Any Ubuntu or Debian server with 1 GB of RAM or more works:

- **A Google Cloud e2-micro VM** (free tier). Google's free tier includes one e2-micro VM in `us-central1`, `us-west1` or `us-east1`. You need a Google account and a card for verification.
  1. Go to [console.cloud.google.com](https://console.cloud.google.com), open **Compute Engine → VM instances**, and click **Create instance**.
  2. Set **Region** to `us-central1` and **Machine type** to `e2-micro`.
  3. Under **Boot disk**, click **Change**. Pick **Ubuntu 24.04 LTS** and **Standard persistent disk** (the default "Balanced" disk is not free), with 30 GB or less.
  4. Click **Create**. You don't need the HTTP/HTTPS firewall boxes.
  5. Add your Mac's SSH key under **Compute Engine → Metadata → SSH keys → Add item**: paste the output of `cat ~/.ssh/id_ed25519.pub`. Google uses the last word of that line as your username on the server.
  6. Copy the VM's **External IP** from the VM list.
  7. Set a budget alert under **Billing → Budgets & alerts** (for example ₹100), so any charge shows up at once. Google's pricing pages differ on whether the VM's public IP address is free.
- **Or a paid VPS** (about ₹300–500 a month). Use any provider with Ubuntu, and add your SSH key when you create it.

Check that you can log in: `ssh USER@IP` (type `exit` to come back).

MongoDB Atlas → **Network Access** must allow the server's IP (or `0.0.0.0/0`).

### 2. Deploy (one command from your Mac)

```bash
scripts/deploy_server.sh USER@IP
```

This does the following:

1. Installs Docker on the server the first time, and adds swap space on 1 GB machines.
2. Copies the last git commit and your `.env`. Only the server user can read the `.env` copy.
3. Builds the bot.
4. Stops the bot on your Mac, because only one copy can poll Telegram.
5. Starts the bot on the server and waits for its health check.

From then on, it restarts by itself after a crash or a server reboot.

```bash
scripts/deploy_server.sh USER@IP status   # container state and /health
scripts/deploy_server.sh USER@IP logs     # follow the logs; Ctrl+C stops following, not the bot
scripts/deploy_server.sh USER@IP stop     # stop it on the server
```

**To update later:** commit your change and run `scripts/deploy_server.sh USER@IP` again. Run it again after editing `.env` too.

Your profile, jobs and mails are in MongoDB, so nothing needs to be uploaded again. Don't start the bot on the Mac while the server copy runs.

### By hand (without the script)

**With Docker:**

1. Install Docker and the Compose plugin on the server.
2. Copy the project folder there, and copy `.env` separately (for example with `scp`). Never commit `.env`.
3. Stop the bot on your Mac.
4. Run:

   ```bash
   docker compose up -d --build
   docker compose ps                         # STATUS shows "healthy" after about a minute
   curl -s http://127.0.0.1:8765/health      # {"status":"ok",...}
   ```

**Without Docker** (a `systemd` service), after the [Setup](#setup) steps in `/opt/job-search-ai`:

```ini
# /etc/systemd/system/job-search-ai.service
[Unit]
Description=Job Search AI Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/opt/job-search-ai
ExecStart=/opt/job-search-ai/.venv/bin/python -m app.main
Restart=always
RestartSec=10
User=jobsearch

[Install]
WantedBy=multi-user.target
```

Then run `sudo systemctl enable --now job-search-ai`. To follow the logs, run `journalctl -u job-search-ai -f`.

## Tests

```bash
python -m pytest
```

The tests run offline: Telegram, MongoDB, Gmail (IMAP and SMTP) and the AI are replaced by fakes.

## Project layout

```
app/
  main.py              entry point (python -m app.main)
  config.py            settings from .env
  logging_setup.py     console + rotating file logs (text or JSON), secrets masked
  health.py            GET /health (FastAPI, served inside the bot)
  bot/                 Telegram handlers, owner lock, message formatting and sending
  services/            AI client, resume parser, matcher, job search, mail reader/classifier/watcher,
                       reply drafter, mail sender
  sources/             job sources
  scheduler/           job alerts and inbox checks (PTB JobQueue)
  db/                  MongoDB client, indexes, repositories
  models/              pydantic schemas
prompts/               AI prompts
scripts/mac_service.sh   run the bot in the background on macOS (launchd)
scripts/deploy_server.sh deploy and manage the bot on a Linux server (24/7)
tests/
Dockerfile, docker-compose.yml
```

## Notes

- `httpx` is pinned to 0.28.1, not the guide's 0.29.0: python-telegram-bot 22.8 requires `httpx<0.29`.
- On Intel Macs, `cryptography` (pulled in by pdfplumber) is pinned to 48.0.1, the last release with a prebuilt Intel-Mac wheel. Newer releases would be compiled from source with Rust, which is slow and usually stalls. Other platforms get the latest version.
- What goes to the AI: your resume text, and the text of mails that pass the keyword filter (to classify them and draft replies). Job matching does not use AI. OpenAI does not train on API data by default.
