# Job Search AI — Project Guide (PROJECT_2.0)

> A personal job-hunting assistant that runs inside Telegram. Upload your resume, and the bot finds fresh jobs for your role, alerts you when recruiters write back, and drafts replies that are sent only after you approve them.

| | |
|---|---|
| **Version** | 1.0 (requirements and build plan) |
| **Date** | 8 December 2026 |
| **Interface** | Telegram bot (no web UI in version 1) |
| **Backend** | Python |
| **Budget** | ₹0: free tiers only |
| **Build tool** | Google Antigravity |

---

## Contents

1. Goal and scope
2. Functional requirements
3. Non-functional requirements
4. System architecture
5. Tech stack and versions
6. External services and free limits
7. Project structure
8. Data model (MongoDB)
9. Telegram commands and flows
10. Module design
11. Configuration (.env)
12. How to start: step-by-step setup
13. Build phases and Antigravity prompts
14. Testing checklist
15. Running it 24/7
16. Future development roadmap
17. Risks, limits and rules
18. Appendix: requirements.txt

---

## 1. Goal and scope

### 1.1 Problem
Searching job portals every day is slow and repetitive. Good jobs get many applicants within the first day, and recruiter replies get lost in a busy inbox.

### 1.2 What the system does
1. Reads your resume with AI and pulls out your skills, roles and experience.
2. Lets you correct or add any of these by hand.
3. Searches several job sources for jobs posted in the **last 24 hours** that match your role.
4. Sends new matching jobs to you on Telegram, without repeating jobs you've already seen.
5. Watches your Gmail inbox for recruiter replies (shortlists, interview calls, assessments) and alerts you on Telegram.
6. Drafts a reply with AI. It is **sent only when you tap Approve.**

### 1.3 In scope (version 1)
- Telegram bot as the only interface
- One user (you), locked by Telegram chat ID
- Free AI (Gemini API free tier) and free job sources
- Gmail read (IMAP) and send (SMTP)

### 1.4 Out of scope (version 1)
- Web dashboard (planned, see section 16)
- Automatic applying on LinkedIn, Naukri and similar sites (against their terms, and risky for your accounts)
- Multiple users

---

## 2. Functional requirements

| ID | Requirement | Priority | Phase |
|---|---|---|---|
| FR-01 | The bot responds only to the owner's Telegram chat ID and ignores everyone else. | Must | 1 |
| FR-02 | The user can upload a resume as a PDF in Telegram. | Must | 1 |
| FR-03 | The system extracts the resume text and uses AI to return structured JSON: name, total experience, primary roles, skills, keywords and preferred locations. | Must | 1 |
| FR-04 | The parsed profile is saved, and the AI is not called again unless a new resume is uploaded. | Must | 1 |
| FR-05 | The user can override roles, experience, skills and locations with commands. | Must | 1 |
| FR-06 | `/profile` shows the current profile. | Must | 1 |
| FR-07 | `/jobs` searches all enabled sources for jobs posted in the last 24 hours that match the profile. | Must | 2 |
| FR-08 | Jobs from different sources are normalised into one format and de-duplicated. | Must | 2 |
| FR-09 | Each job gets a match score (0–100) based on skill and keyword overlap, and results are sorted by score. | Should | 2 |
| FR-10 | Each job is shown as a Telegram message with title, company, location, salary (if known), source, posted time, score and an **Open** link button. | Must | 2 |
| FR-11 | Buttons on each job: **Save**, **Not relevant**, **Applied**. Status is stored. | Should | 2 |
| FR-12 | `/alerts on|off` turns scheduled searches on or off (default: every 6 hours). | Must | 3 |
| FR-13 | Scheduled searches send only jobs not sent before. | Must | 3 |
| FR-14 | The system checks Gmail for new mail every 10–15 minutes. | Must | 4 |
| FR-15 | A keyword pre-filter picks likely recruiter mails, then AI classifies them (shortlisted, interview, assessment, rejection, offer, other). | Must | 4 |
| FR-16 | Important mails trigger a Telegram alert with sender, subject, summary and category, plus **Draft reply** and **Ignore** buttons. | Must | 4 |
| FR-17 | **Draft reply** makes the AI write a reply using the mail and your profile. The draft is shown with **Send**, **Edit** and **Cancel** buttons. | Must | 5 |
| FR-18 | **Edit** lets you type instructions (for example "make it shorter" or "say I'm free on Friday"). The AI redrafts. | Should | 5 |
| FR-19 | **Send** sends the reply via Gmail SMTP as a proper reply in the same thread (`In-Reply-To` and `References` headers). | Must | 5 |
| FR-20 | No mail is ever sent without an explicit Approve or Send tap. | Must | 5 |
| FR-21 | `/stats` shows jobs found, saved and applied, plus mails received and replied. | Could | 5 |

---

## 3. Non-functional requirements

| Area | Requirement |
|---|---|
| **Cost** | Runs on free tiers only. AI calls are kept low: the resume is parsed once, job scoring uses no AI, and only filtered mails go to the AI. |
| **Security** | Secrets live only in `.env`, which is never committed (`.gitignore`). The bot is locked to one chat ID. The Gmail app password is never stored in the database or logged. |
| **Privacy** | Only the resume text and the needed mail content go to the AI. Raw mails are not stored, only a summary and IDs. |
| **Reliability** | Every external call has a timeout and retries with backoff (tenacity). A failing source must not stop the others. |
| **Rate limits** | Respect each source's limits (see section 6). Cache results. |
| **Portability** | The AI provider is switched by changing `.env` only (Gemini today, OpenAI or another provider later). |
| **Logging** | Structured logs to console and file, with secrets masked. |
| **Code quality** | Type hints, small modules, and one responsibility per file. |

---

## 4. System architecture

```mermaid
flowchart LR
    U[You on Telegram] <--> B[Telegram Bot<br/>python-telegram-bot]
    B --> RP[Resume Parser<br/>pdfplumber + AI]
    B --> JS[Job Search Service]
    B --> MW[Mail Watcher]
    JS --> A1[Adzuna API]
    JS --> A2[Remotive API]
    JS --> A3[RemoteOK API]
    JS -.optional.-> A4[JSearch API]
    MW --> G1[Gmail IMAP<br/>read]
    MW --> AI[AI Client<br/>Gemini via OpenAI SDK]
    RP --> AI
    B --> MS[Mail Sender<br/>Gmail SMTP]
    RP --> DB[(MongoDB Atlas)]
    JS --> DB
    MW --> DB
    S[Scheduler<br/>PTB JobQueue] --> JS
    S --> MW
```

**Main flows**

1. **Resume flow:** PDF upload → text extraction → AI returns JSON → saved to `profiles` → summary sent to you.
2. **Job flow:** `/jobs` or the scheduler → each source queried in parallel → normalised → de-duplicated against `jobs` → scored → new jobs sent → saved.
3. **Mail flow:** scheduler → IMAP fetches unseen mails since the last check → keyword filter → AI classifies and summarises → Telegram alert → you tap **Draft reply** → AI drafts → you tap **Send** → SMTP sends in the same thread → status saved.

---

## 5. Tech stack and versions

Versions are the latest on PyPI as of 8 December 2026. Pin them in `requirements.txt` (appendix).

| Layer | Tool | Version | Why |
|---|---|---|---|
| Language | Python | 3.12 or 3.13 | Stable, and supported by every library below |
| Telegram bot | `python-telegram-bot[job-queue]` | 22.8 | Async; the built-in JobQueue handles scheduling, so no separate scheduler is needed |
| AI client | `openai` (Python SDK) | 3.66.0 | Works with Gemini through Google's OpenAI-compatible endpoint, so you can switch to OpenAI later |
| AI model | Gemini Flash (free tier) | Current Flash model in Google AI Studio | Fast and free. Set the exact model ID in `.env` |
| PDF text | `pdfplumber` | 0.11.11 | Reliable text extraction |
| HTTP | `httpx` | 0.29.0 | Async HTTP for the job APIs |
| Database | MongoDB Atlas M0 (free) + `pymongo` | 4.20.2 | Use PyMongo's built-in async client (`AsyncMongoClient`). Motor is deprecated. |
| Config | `pydantic-settings` | 2.16.4 | Typed `.env` loading with validation |
| Models | `pydantic` | 2.14.4 | Job, profile and mail schemas; validates AI JSON |
| Retries | `tenacity` | 9.2.1 | Backoff on 429 and timeouts |
| HTML cleanup | `beautifulsoup4` | 4.15.0 | Strips HTML from job descriptions and mails |
| `.env` | `python-dotenv` | 1.2.4 | Local development |
| Mail read | `imaplib` + `email` | Python standard library | Gmail IMAP with an app password |
| Mail send | `smtplib` | Python standard library | Gmail SMTP with an app password |
| API (Phase 6) | `fastapi` + `uvicorn` | 0.165.2 / 0.56.0 | Health check now; dashboard API later |
| IDE | Google Antigravity | Latest | AI-assisted building |

> **Note on Nodemailer:** Nodemailer is a Node.js library. This project is Python, so it uses `smtplib` (send) and `imaplib` (read), which do the same job.

---

## 6. External services and free limits

| Service | Used for | Cost | Key needed | Limits and rules |
|---|---|---|---|---|
| **Telegram Bot API** | Chat interface | Free | Bot token from @BotFather | Very generous for one user |
| **Gemini API** (Google AI Studio) | Resume parsing, mail classification, reply drafting | Free tier, no billing needed | `GEMINI_API_KEY` | Per-minute and per-day request limits (check AI Studio → Rate limits). Free-tier data may be used by Google to improve products. |
| **Adzuna API** | Indian and global job listings | Free key | `ADZUNA_APP_ID`, `ADZUNA_APP_KEY` | Endpoint `/v1/api/jobs/in/search/{page}`. Use `what`, `where`, `max_days_old=1`, `results_per_page` (up to 50) |
| **Remotive API** | Remote jobs | Free, no key | — | Small, delayed feed. Remotive asks for **at most 4 fetches a day**, blocks more than 2 requests a minute, and requires attribution (a link back). |
| **RemoteOK API** | Remote jobs | Free, no key | — | `https://remoteok.com/api`. Requires attribution and a link back. Cache the results. |
| **JSearch** (optional) | LinkedIn, Indeed, Glassdoor via Google for Jobs (`date_posted=today`) | Small free plan | RapidAPI key | RapidAPI may ask for a **credit card** even for the free plan. Add it only if you're OK with that. |
| **Gmail** | Read and send mail | Free | Gmail address + 16-character **app password** | Needs 2-Step Verification on. IMAP `imap.gmail.com:993`, SMTP `smtp.gmail.com:465` (SSL) |
| **MongoDB Atlas M0** | Database | Free | Connection string | 512 MB storage, which is plenty |

**Why not scrape LinkedIn or Naukri directly?** They have no open public API, scraping breaks often, and it can get your account restricted. The aggregator APIs above are the safe route.

---

## 7. Project structure

```
job-search-ai/
├── app/
│   ├── main.py                 # Entry point: builds the bot, registers handlers and jobs
│   ├── config.py               # pydantic-settings: reads .env
│   ├── logging_setup.py
│   ├── bot/
│   │   ├── auth.py             # owner-only decorator (ALLOWED_CHAT_ID)
│   │   ├── handlers_profile.py # /start, resume upload, /profile, /set*
│   │   ├── handlers_jobs.py    # /jobs, /alerts, job buttons
│   │   ├── handlers_mail.py    # mail alerts, draft/send/edit buttons
│   │   └── formatters.py       # Telegram message text and keyboards
│   ├── services/
│   │   ├── ai_client.py        # one OpenAI-SDK client (Gemini/OpenAI by .env)
│   │   ├── resume_parser.py
│   │   ├── matcher.py          # match score 0–100
│   │   ├── mail_reader.py      # IMAP
│   │   ├── mail_classifier.py  # keyword filter + AI
│   │   ├── reply_drafter.py
│   │   └── mail_sender.py      # SMTP
│   ├── sources/
│   │   ├── base.py             # JobSource interface + Job model
│   │   ├── adzuna.py
│   │   ├── remotive.py
│   │   ├── remoteok.py
│   │   └── jsearch.py          # optional, off by default
│   ├── scheduler/
│   │   └── jobs.py             # job_search_task, mail_check_task
│   ├── db/
│   │   ├── mongo.py            # AsyncMongoClient, indexes
│   │   └── repositories.py     # profile/jobs/mails CRUD
│   └── models/
│       ├── profile.py
│       ├── job.py
│       └── mail.py
├── prompts/
│   ├── resume_parse.md
│   ├── mail_classify.md
│   └── reply_draft.md
├── tests/
├── data/                       # downloaded resumes (git-ignored)
├── logs/                       # git-ignored
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

---

## 8. Data model (MongoDB)

Database: `job_search_ai`

### 8.1 `profiles` (one document)
```json
{
  "_id": "owner",
  "chat_id": 123456789,
  "name": "Your Name",
  "total_experience_years": 3.3,
  "primary_roles": ["Full Stack Developer", "Node.js Developer", "SDE-1"],
  "skills": ["Node.js", "React", "Next.js", "MongoDB", "TypeScript", "AWS"],
  "keywords": ["MERN", "REST", "Redux"],
  "preferred_locations": ["Kolkata", "Bengaluru", "Remote"],
  "min_exp": 2, "max_exp": 4,
  "resume_file_id": "<telegram file id>",
  "alerts_enabled": true,
  "updated_at": "2026-12-08T10:00:00Z"
}
```

### 8.2 `jobs`
| Field | Type | Notes |
|---|---|---|
| `_id` | string | `"{source}:{source_id}"` |
| `fingerprint` | string | sha1 of normalised `title + company + city`; unique index; catches the same job from two sources |
| `source` | string | adzuna / remotive / remoteok / jsearch |
| `title`, `company`, `location` | string | |
| `is_remote` | bool | |
| `salary_min`, `salary_max`, `currency` | number / string | optional |
| `description` | string | plain text, first ~2,000 characters |
| `url` | string | apply / view link |
| `posted_at` | datetime | |
| `score` | int | 0–100 |
| `status` | string | new / sent / saved / not_relevant / applied |
| `sent_at`, `created_at` | datetime | |

Indexes: `fingerprint` (unique), `status`, `posted_at` (descending), and a TTL index on `created_at` (60 days) to keep the database small.

### 8.3 `mails`
| Field | Notes |
|---|---|
| `_id` | Gmail `Message-ID` |
| `thread_refs` | `References` header (to reply in the same thread) |
| `from_addr`, `subject`, `received_at` | |
| `category` | shortlisted / interview / assessment / rejection / offer / other |
| `summary` | 1–2 lines from AI (the raw body is not stored) |
| `draft` | latest AI draft (text) |
| `status` | alerted / ignored / drafted / sent |

### 8.4 `state`
Stores `last_imap_uid`, `last_job_run` and per-source `last_fetch_at` (to respect Remotive's 4-per-day rule).

---

## 9. Telegram commands and flows

| Command | What it does |
|---|---|
| `/start` | Welcome message and a short guide |
| *(send a PDF)* | Parses the resume and shows the extracted profile |
| `/profile` | Shows the current profile |
| `/setrole Full Stack Developer, Node.js Developer` | Replaces roles |
| `/setexp 3` | Sets years of experience |
| `/setskills Node.js, React, MongoDB` | Replaces skills |
| `/setlocation Kolkata, Bengaluru, Remote` | Sets locations |
| `/jobs` | Runs a search now (last 24 hours) |
| `/alerts on` / `/alerts off` | Turns automatic searches on or off |
| `/saved` | Lists saved jobs |
| `/mail on` / `/mail off` | Turns inbox watching on or off |
| `/stats` | Shows counts |
| `/help` | Lists commands |

### 9.1 Job message example
```
🟢 92% match · Full Stack Developer (MERN)
🏢 Acme Tech · 📍 Bengaluru (Hybrid)
💰 ₹12–18 LPA · 🕒 posted 5h ago · via Adzuna
Skills matched: Node.js, React, MongoDB, AWS
[Open job] [⭐ Save] [👎 Not relevant] [✅ Applied]
```

### 9.2 Mail alert and approval flow
```
📩 Interview invite — HR at Acme Tech
"Shortlisted for Full Stack Developer; asks for slots this week."
[✍️ Draft reply] [Ignore]
        ↓ Draft reply
AI draft shown in full
[✅ Send] [✏️ Edit] [❌ Cancel]
        ↓ Edit → you type "say I'm free Thu/Fri after 6 pm"
New draft shown → [✅ Send] ...
        ↓ Send
"Sent ✅" (stored as status = sent)
```

---

## 10. Module design

### 10.1 `ai_client.py`
- One `AsyncOpenAI(base_url=AI_BASE_URL, api_key=AI_API_KEY)` client.
- `async def complete_json(system, user, schema: type[BaseModel]) -> BaseModel` asks for JSON only (`response_format={"type": "json_object"}`), validates it with Pydantic, and retries once with "fix to valid JSON" if validation fails.
- `async def complete_text(system, user) -> str`.
- Tenacity retry on 429 and 5xx: exponential backoff, 4 attempts.
- Daily call counter in `state` to warn before hitting free-tier limits.

### 10.2 `resume_parser.py`
1. Download the file from Telegram and reject files that aren't PDFs or are over 5 MB.
2. Extract the text with `pdfplumber`. If the text is under 200 characters, reply "Looks like a scanned PDF. Please send a text-based PDF."
3. Send the text to the AI with the prompt `prompts/resume_parse.md` and get back:
```json
{ "name": "", "total_experience_years": 0, "primary_roles": [],
  "skills": [], "keywords": [], "preferred_locations": [] }
```
4. Clean the result (remove duplicates, trim to 20 skills) and save it.

### 10.3 Job sources (`sources/*.py`)
Each source implements:
```python
class JobSource(Protocol):
    name: str
    async def search(self, roles: list[str], locations: list[str]) -> list[Job]: ...
```
| Source | Query | Recency filter |
|---|---|---|
| Adzuna | `GET /v1/api/jobs/in/search/1?what={role}&where={city}&max_days_old=1&results_per_page=50` (one call per role × city, capped at 6 calls a run) | `max_days_old=1` |
| Remotive | `GET https://remotive.com/api/remote-jobs?category=software-dev&search={keyword}`, at most 4 times a day | Filter `publication_date` ≥ now − 24h in code |
| RemoteOK | `GET https://remoteok.com/api`, filtered by tags in code | Filter `date` ≥ now − 24h |
| JSearch (optional) | `query="{role} in India"`, `date_posted=today` | API filter |

All sources run together with `asyncio.gather(..., return_exceptions=True)`, so one failure doesn't stop the rest.

### 10.4 `matcher.py` (no AI, so it costs nothing)
```
score = 60 × (matched_skills / min(len(skills), 10))
      + 25 × (title contains any primary role ? 1 : partial-word ratio)
      + 15 × (experience fits min_exp–max_exp, or not mentioned)
```
Jobs scoring below 40 are hidden by default (`MIN_SCORE` in `.env`). An optional later upgrade: AI re-ranks the top 10.

### 10.5 De-duplication
- `_id` stops the same job from the same source being saved twice.
- `fingerprint` stops the same job from appearing via two sources.
- Only jobs with `status = new` are sent. After sending, the status becomes `sent`.

### 10.6 `mail_reader.py` + `mail_classifier.py`
1. Use `IMAP4_SSL("imap.gmail.com")` to log in with the app password and select `INBOX`.
2. Search `UID {last_uid+1}:*` and save the highest UID. Fetch headers and body without marking mails as read (`BODY.PEEK[]`).
3. **Keyword pre-filter** (free): the subject or body must contain words such as `interview`, `shortlist`, `application`, `assessment`, `round`, `offer`, `HR`, `recruit` or `position`. Skip newsletters (`List-Unsubscribe` header) and no-reply portal blasts.
4. Send only the filtered mails to the AI, which returns `{category, summary, needs_reply, important}`.
5. If `important` is true, send a Telegram alert.

### 10.7 `reply_drafter.py` + `mail_sender.py`
- The draft prompt includes the original mail, your profile, and any instructions from **Edit**. The reply must be polite, short and professional, signed with your name, and must not invent facts. Where something is unknown, the AI writes `[placeholder]`.
- Sending uses `smtplib.SMTP_SSL("smtp.gmail.com", 465)`. Use `EmailMessage` with `Subject: Re: ...` and the `In-Reply-To` and `References` headers so Gmail keeps it in the same thread.
- The send function takes `approved_by_user: bool` and refuses to send if it is False (FR-20).

### 10.8 Scheduler (`scheduler/jobs.py`)
Uses `application.job_queue`:
- `run_repeating(job_search_task, interval=6h, first=60s)` (only if alerts are on)
- `run_repeating(mail_check_task, interval=15min, first=30s)` (only if mail is on)

---

## 11. Configuration (`.env`)

```dotenv
# Telegram
TELEGRAM_BOT_TOKEN=123456:ABC...
ALLOWED_CHAT_ID=123456789

# AI (Gemini free tier via OpenAI-compatible endpoint)
AI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
AI_API_KEY=your_gemini_key
AI_MODEL=gemini-<current-flash-model>   # copy the exact ID from AI Studio
# To switch to OpenAI later:
# AI_BASE_URL=https://api.openai.com/v1
# AI_API_KEY=sk-...
# AI_MODEL=<openai model>

# Database
MONGO_URI=mongodb+srv://user:pass@cluster0.xxxx.mongodb.net
MONGO_DB=job_search_ai

# Job sources
ADZUNA_APP_ID=
ADZUNA_APP_KEY=
ADZUNA_COUNTRY=in
JSEARCH_ENABLED=false
RAPIDAPI_KEY=
JOB_SEARCH_INTERVAL_HOURS=6
MIN_SCORE=40

# Gmail
GMAIL_ADDRESS=you@gmail.com
GMAIL_APP_PASSWORD=xxxxxxxxxxxxxxxx
MAIL_CHECK_MINUTES=15

# App
LOG_LEVEL=INFO
TIMEZONE=Asia/Kolkata
```

`.gitignore` must include: `.env`, `data/`, `logs/`, `__pycache__/` and `.venv/`.

---

## 12. How to start: step-by-step setup

### Step 1: Install the basics
1. Install **Python 3.12 or 3.13** from python.org and tick "Add to PATH" on Windows.
2. Install **Git**.
3. Open **Antigravity** and create a folder called `job-search-ai`.

### Step 2: Create the Telegram bot
1. In Telegram, open **@BotFather** and send `/newbot`.
2. Choose a name and a username ending in `bot`, then copy the **token**.
3. Open **@userinfobot** and copy your numeric **chat ID**.

### Step 3: Get a free Gemini API key
1. Go to **aistudio.google.com**, sign in, and choose **Get API key** → **Create API key**.
2. Note the current **Flash** model ID from the models list and put it in `AI_MODEL`.

### Step 4: Create the free database
1. Go to **mongodb.com/atlas** → create a free **M0** cluster.
2. Database Access → add a user. Network Access → add your IP (or `0.0.0.0/0` while testing).
3. Connect → Drivers → copy the `mongodb+srv://` URI.

### Step 5: Get job API keys
1. **Adzuna:** register at developer.adzuna.com and copy the `app_id` and `app_key`.
2. **Remotive and RemoteOK:** no key needed.
3. **JSearch (optional):** RapidAPI account → subscribe to the free plan → copy the key.

### Step 6: Set up Gmail access
1. Google Account → Security → turn on **2-Step Verification**.
2. Go to `myaccount.google.com/apppasswords`, create one named "JobSearchAI" and copy the 16 characters.
3. Gmail → Settings → Forwarding and POP/IMAP → make sure **IMAP is enabled**.

### Step 7: Create the project
```bash
cd job-search-ai
python -m venv .venv
# Windows:  .venv\Scripts\activate
# Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env      # Windows (use cp on Mac/Linux)
# fill in .env
```

### Step 8: Build Phase 1 in Antigravity
Paste the Phase 1 prompt from section 13, review the code it writes, and run:
```bash
python -m app.main
```
Send `/start` to your bot, then upload your resume PDF.

### Step 9: Continue phase by phase
Finish each phase's checklist in section 14 before starting the next one.

---

## 13. Build phases and Antigravity prompts

> Give Antigravity this whole guide as context first (drag the `.md` file into the chat), then paste one phase prompt at a time.

### Phase 1: Bot, resume parsing, profile (about 1–2 days)
```
Read Job_Search_AI_Project_Guide.md. Build Phase 1 only.
Create the folder structure from section 7 (empty stubs are fine for later phases).
Implement: config.py (pydantic-settings), logging_setup.py, db/mongo.py using
pymongo AsyncMongoClient with indexes from section 8, bot/auth.py owner-only
decorator, ai_client.py (section 10.1), resume_parser.py (section 10.2),
handlers for /start, /help, PDF upload, /profile, /setrole, /setexp,
/setskills, /setlocation. Use python-telegram-bot 22.x async.
Prompt file prompts/resume_parse.md must force strict JSON.
Add requirements.txt from the appendix, .env.example from section 11,
.gitignore and a README with run steps. Handle errors: non-PDF, scanned PDF,
AI 429/timeout, invalid JSON.
```

### Phase 2: Job search (about 2–3 days)
```
Build Phase 2 from the guide. Implement sources/base.py (Job pydantic model +
JobSource protocol), adzuna.py, remotive.py, remoteok.py (jsearch.py behind
JSEARCH_ENABLED). Respect the limits in section 6 (Remotive max 4 fetches/day
tracked in the state collection). Run sources concurrently with
asyncio.gather(return_exceptions=True). Implement matcher.py (section 10.4),
de-duplication (section 10.5), formatters for the job message (section 9.1)
with inline buttons Open / Save / Not relevant / Applied, and /jobs, /saved.
Show at most 10 jobs per run, sorted by score. Add attribution links for
Remotive and RemoteOK.
```

### Phase 3: Scheduled alerts (about 1 day)
```
Build Phase 3. Use application.job_queue.run_repeating for job_search_task
every JOB_SEARCH_INTERVAL_HOURS. Add /alerts on|off saved in the profile.
Send only jobs with status=new, then mark them sent. Avoid sending between
23:00 and 07:00 Asia/Kolkata (queue them for the morning).
```

### Phase 4: Gmail watcher (about 2 days)
```
Build Phase 4. Implement mail_reader.py (imaplib, app password, UID-based
incremental fetch using BODY.PEEK so mails stay unread), the keyword pre-filter
and newsletter skip from section 10.6, mail_classifier.py with
prompts/mail_classify.md returning {category, summary, needs_reply, important}.
Send Telegram alerts with [Draft reply] [Ignore] buttons. Store only summary
and headers (section 8.3). Add /mail on|off. Never log mail bodies or the
app password.
```

### Phase 5: AI reply drafts and approval (about 2 days)
```
Build Phase 5. Implement reply_drafter.py with prompts/reply_draft.md
(polite, short, no invented facts, [placeholder] for unknowns) and
mail_sender.py using smtplib.SMTP_SSL with In-Reply-To and References headers.
Buttons: Send / Edit / Cancel. Edit uses a ConversationHandler to collect
instructions and redraft. send() must refuse unless approved_by_user is True.
Add /stats. Write tests for matcher, de-duplication and the send-approval guard.
```

### Phase 6: Hardening and deployment (about 1–2 days)
```
Add a FastAPI app with GET /health, structured logs with rotation, a daily
AI-call counter warning at 80% of the free limit, a Dockerfile, and a
docker-compose.yml. Update the README with deployment steps.
```

---

## 14. Testing checklist

**Phase 1**

- [ ] A message from another Telegram account gets no reply.
- [ ] Uploading a PDF resume returns the correct roles and skills.
- [ ] Uploading a JPG or DOCX gives a friendly error.
- [ ] A scanned PDF gives a "scanned PDF" message.
- [ ] `/setexp 3` then `/profile` shows 3.
- [ ] After a bot restart, the profile is still there and the AI isn't called again.

**Phase 2**

- [ ] `/jobs` returns jobs only from the last 24 hours.
- [ ] Running `/jobs` twice doesn't repeat jobs.
- [ ] If one source fails (wrong key), the other sources still return jobs.
- [ ] Save, Not relevant and Applied update the status.

**Phase 3**

- [ ] With alerts on and a 1-minute interval set for testing, new jobs arrive and no duplicates follow.
- [ ] `/alerts off` stops them.

**Phase 4**

- [ ] A test mail with "Interview invitation" in the subject triggers an alert within 15 minutes.
- [ ] A newsletter doesn't trigger an alert.
- [ ] The mail stays **unread** in Gmail.

**Phase 5**

- [ ] The draft appears, Edit changes it, and Send delivers it in the **same Gmail thread**.
- [ ] Cancel sends nothing.
- [ ] A unit test confirms `send()` raises an error when `approved_by_user=False`.

---

## 15. Running it 24/7

| Option | Cost | Notes |
|---|---|---|
| Your laptop or PC | Free | Simplest. Alerts only run while it's on. Good for development and testing. |
| Old Android phone + Termux | Free | Runs Python and stays on charge. Fine for one user. |
| Free cloud VM (always-free tier from a cloud provider) | Free | Best for 24/7. Run with Docker or a `systemd` service. Check the provider's current free-tier terms. |
| Paid VPS later | about ₹300–500 a month | When you want reliability |

The bot uses **long polling**, so it needs no public URL, domain or HTTPS certificate. It works behind home Wi-Fi.

---

## 16. Future development roadmap

### Version 1.1: Smarter matching
- AI re-ranks the top 10 jobs with a one-line reason ("matches your MERN + AWS, wants 3 years").
- Salary filter and minimum CTC in the profile.
- Company blocklist and preferred-company list.
- Weekly summary every Sunday: jobs seen, applied, replies and response rate.

### Version 1.2: Application helpers
- **Tailored cover letter** for a selected job (button: ✍️ Cover letter).
- **Resume gap check:** compares the job description with your resume and lists missing keywords.
- **Cold email to HR:** if a job lists an HR email, the AI drafts an application mail with your resume attached. It still needs your approval.
- Follow-up reminder 5 days after applying if there's no reply.

### Version 1.3: More sources
- More company career pages through public ATS job feeds (Greenhouse, Lever, Ashby, Workday boards) for target companies.
- RSS feeds where boards provide them.
- Telegram job channels you already follow (read-only, through your own account, if their rules allow it).

### Version 2.0: Web dashboard (Next.js + TypeScript)
- FastAPI REST API: `/profile`, `/jobs`, `/applications`, `/mails`, `/stats`.
- Next.js (latest, App Router) dashboard with a TypeScript and MUI or Tailwind UI.
- **Kanban application tracker:** Saved → Applied → Interview → Offer → Rejected.
- Charts: applications a week and response rate by source.
- Login with a Telegram Login Widget or a magic link.

### Version 2.1: Interview preparation
- When an interview mail arrives, generate likely questions from the job description, the company and your stack.
- Calendar event creation (Google Calendar API) for interview slots you confirm.
- Mock interview over Telegram voice notes (speech-to-text, then AI feedback).

### Version 3.0: Multi-user product
- Several users, each with their own profile and encrypted Gmail OAuth (replacing app passwords).
- Gmail API with OAuth 2.0 and Pub/Sub push instead of IMAP polling.
- Usage limits, admin panel and a payment plan.
- Deploy with Docker on a VPS or Kubernetes, with Redis for queues (Celery or ARQ) and caching.

---

## 17. Risks, limits and rules

| Risk | Mitigation |
|---|---|
| Free AI limits are reached | Parse the resume once, filter mails by keyword, score jobs without AI, keep a daily counter, and retry with backoff |
| A job API changes or shuts down | Each source is a separate plug-in. One failing source doesn't stop the others. |
| Few India-specific listings from remote boards | Adzuna (India) is the main source. Add JSearch or ATS feeds later. |
| Wrong mail sent by AI | **Never send automatically**: always show the draft first and require a Send tap. Use placeholders for unknowns. |
| App password leak | Keep it in `.env` only, never commit it, and revoke it at `myaccount.google.com/apppasswords` if it leaks |
| Bot used by a stranger | Owner-only chat ID check on every handler |
| Terms of service | No scraping of LinkedIn or Naukri. Follow each API's attribution and rate rules. |
| Google turns off app passwords in future | Move to the Gmail API with OAuth (planned for version 3.0) |

---

## 18. Appendix: requirements.txt

```txt
python-telegram-bot[job-queue]==22.8
openai==3.66.0
pdfplumber==0.11.11
httpx==0.29.0
pymongo==4.20.2
pydantic==2.14.4
pydantic-settings==2.16.4
python-dotenv==1.2.4
tenacity==9.2.1
beautifulsoup4==4.15.0
# Phase 6
fastapi==0.165.2
uvicorn==0.56.0
# Dev
pytest
pytest-asyncio
```

---

*End of guide. Build one phase at a time and test each one before moving on.*
