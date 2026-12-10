# Resume Tailoring & HITL Apply Agent

Automated job discovery, resume-grounded BM25 prefiltering, JSON-ID modular resume bank tailoring with deterministic 1-page LaTeX rendering, grounded answer drafting, and human-in-the-loop (HITL) application prefill for Windows 10/11.

## Why Use This?

Most LLM resume tools rewrite your bullets from scratch, producing generic AI phrasing, hallucinated metrics, and broken layouts. This pipeline treats resume tailoring as a **selection and layout problem**, not a text-generation problem.

* **Zero AI Slop (100% Human Prose):** Instead of maintaining one static resume, you build a modular bank of roles, projects, tiered skills, and multiple angle-specific bullets per entry through a local web UI (or by importing an existing `.tex` file). The LLM never edits your words. It only returns IDs selecting the best subset for each role.
* **Deterministic 1-Page LaTeX:** Python renders the chosen entries into a fixed template (the default single-column layout or your own custom `.tex`) and compiles with `pdflatex`. If a resume overflows or leaves excess whitespace, the fitter deterministically trims or promotes backup bullets and core skills to guarantee a clean single page.
* **Two-Stage Filtering Funnel:** Discovery pulls from direct company ATS feeds, remote boards, and aggregators, then runs fast deterministic filters (titles, keywords, location, experience) before spending tokens on LLM fit scoring. Only high-scoring matches proceed to resume assembly.
* **Local Job Board (Human-in-the-Loop):** Every matched listing lands in a local dashboard with its fit score, direct posting link, and tailored PDF ready on hand. You review and submit on your own terms instead of blindly spamming applications.

## Quota Usage
This project hooks into your own Google Antigravity CLI to use its agentic AI - it is designed to be used with a monthly Gemini plan. Therefore, running the agentic portions of the project will consume some of your Gemini quota. It is hard to quantify exactly how many tokens are used, and how this impacts your quota. If you rely on Gemini in Antigravity for other work, you should keep in mind that running this tool could interfere with your usage limits.

By default, the model used is Gemini 4 Hydrogen (Low), which consumes very little AI quota. In one test run, fit-scoring about 450 jobs and tailoring resumes for the resulting 130 good-fit jobs consumed about 20% of the 5-hour Gemini quota on a Pro plan as of December 2, 2026, which was less than 5% of the total weekly limit. This is no guarantee of performance, but can be used as a general reference point.

## Project Layout
- Root (`*.bat`, `README.md`, `requirements.txt`): user-facing Windows CLI entrypoints.
- `.githooks/`: local `pre-commit` privacy hook blocking accidental commits of `user_data/` paths or personal contact tokens.
- `resume_agent/`: internal Python package grouped into `core/`, `discovery/`, `tailoring/`, `apply/`, and `ops/`.
- `docs/`: developer reference docs ([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)) and customizable dashboard homepage ([docs/dashboard_home.md](docs/dashboard_home.md)).
- `templates/` (tracked): sanitized `resume_bank/`, `jobs.example.txt`, and `templates/config/*.example.yaml`.
- `user_data/` (gitignored): your private `resume_bank/`, `jobs.txt`, and live `user_data/config/*.yaml` (override location via `RESUME_AGENT_USER_DIR`).
- `data/`, `queue/`, `sandbox/`, `tailored_resumes/`: gitignored runtime directories.

## Prerequisites (Windows 10 / Windows 11)
1. Python 3.10+ (`pip install -r requirements.txt`)
2. MiKTeX (`pdflatex`, discovered via `PATH` or `%LOCALAPPDATA%` / `%ProgramFiles%` fallbacks)
3. Antigravity CLI (`agy`) on `PATH` (or `%LOCALAPPDATA%\agy\bin`)
4. Patchright browser binaries (`patchright install chromium`, optionally Google Chrome or Microsoft Edge)

## First-Time Setup
1. Run `setup_init.bat` to create `user_data/`, `user_data/resume_bank/`, and `user_data/config/`, copy missing files from `templates/`, enable `.githooks`, and sync your name, contact info, links, education, and skills from `user_data/resume_bank/` into `profile.yaml` and `filters.yaml`:
   ```bat
   setup_init.bat
   ```
   Or import an existing single-column `.tex` resume (including `%`-commented project pools) verbatim:
   ```bat
   setup_init.bat --import-resume path\to\your_resume.tex
   ```
2. Edit `user_data/resume_bank/` and review any remaining `FILL_ME` or `PAUSE_FOR_HUMAN` values in `user_data/config/*.yaml`, then verify your setup:
   ```bat
   setup_init.bat --check
   run_daily.bat --dry-run
   apply_batch.bat --dry-run
   launch_dashboard.bat --check
   ```

---

## Quick Start

Choose either the **CLI** workflow or the **Dashboard** workflow below.

### CLI

Once `user_data/` is configured, run the full pipeline from Command Prompt inside the project folder and open the interactive web GUI:

1. **Initialize and verify your workspace** (skip if already verified; run `reset_data.bat --dry-run` and `reset_data.bat` first if clearing prior test/runtime data):
   ```bat
   setup_init.bat
   setup_init.bat --check
   ```
2. **Preview and run the end-to-end pipeline** (backup, job discovery, prefiltering, stale-link check, 1-page resume tailoring, question harvesting and answer pre-drafting, ghost check, and daily digest):
   ```bat
   run_daily.bat --dry-run
   run_daily.bat
   ```
   *(Or run stages individually: `discover_and_prep.bat` or `prep_batch.bat`, then `run_agent.bat`, then `draft_answers.bat`, and `apply_batch.bat` for CLI apply; use `run_maintenance.bat` for cleanup/backups and `setup_scheduler.bat` for daily scheduling.)*
3. **Review outcomes and launch applications in the web dashboard** (`http://127.0.0.1:8765`):
   ```bat
   launch_dashboard.bat
   ```

### Dashboard

You can run the entire job search pipeline from the local web dashboard (`http://127.0.0.1:8765`) without running terminal commands after launching it once:

1. **Launch & Verify Setup**:
   - Double-click `launch_dashboard.bat` (or run `launch_dashboard.bat` once) to open `http://127.0.0.1:8765`.
   - Open the **Operations** tab and click **Check Setup** under **Setup Health Check** to verify Python, `pdflatex`, `agy` CLI, Patchright, and your config files.
2. **Set Up Profile & Settings**:
   - Open **Profile** to edit your **Header** (including **Pinned Sections** and **Restore Defaults**), **Experience**, **Education**, **Publications**, **Skills**, **Projects**, and **Template** (using the compact rich/raw LaTeX editor or **Import Existing Single-Column .tex Resume**), then click **Preview PDF** in **Base Resume Preview**.
   - Open **Profile -> App Profile** to review inherited fields (`Pulled from Resume`) and set work authorization, Equal Employment defaults, and `never_auto_fill` topics.
   - Open **Settings** to configure **AI & Pipeline**, **AI Instructions** (custom prompt overrides with **Save** / **Reset to Default**), **Browser** (including **Auto-Draft Unmatched Questions (AI)**), **Detection**, and **System**.
3. **Configure Sources & Filters**:
   - Open **Sources** to add or bulk-import boards (**Boards** + **Bulk Import Company Career Pages**), paste manual job URLs (**Manual Job Links (`jobs.txt`)** -> **Save Links** / **Import Links Now**), and configure **Feeds & APIs**, **JobSpy**, and **Discovery**. (You can also jump directly to **Sources -> Boards** by clicking the **Active Boards** topbar KPI tile.)
   - Open **Filters** to create, activate, and save filter presets (role titles, skills, blocked words, experience, locations, and minimum fit score).
4. **Find Jobs**:
   - Click the **Find Jobs** topbar Quick-Action tile to discover across all enabled sources, or open **Operations -> Find Jobs (Discovery Only)** to choose a specific source (`All Sources`, `ATS Boards`, `JobSpy`, `Remote Feeds`, `API Aggregators`) and monitor progress in **Live Task Monitor**.
5. **Filter Jobs**:
   - Click the **Filter** topbar Quick-Action tile, or click **Refilter** in the **Jobs** tab to apply your active **Filters** preset.
6. **Review & Score Jobs**:
   - Open **Jobs** to search, sort, and filter by Status, ATS Type, Min Fit, or Login; toggle **Convert pay to annual** to normalize hourly/monthly compensation in the **Pay** column.
   - Select any job to inspect its **Job Posting**, split **Fit Assessment** (**Deterministic Fit Score** with **Recalculate Deterministic Fit**, and **AI Fit Assessment** with **Recalculate AI Fit**), and **Notes & Follow-Up** (**Follow-Up Date**, **Personal Notes**, **Save Notes**).
   - Use **+ Add Job** for ad-hoc URLs or `===JOB===-`separated descriptions, select checkboxes to run **Bulk Actions** (**Skip Selected**, **Defer Selected**, **Tailor Selected**, **Delete Selected**), or click **Export Spreadsheet** to download a CSV.
7. **Batch Tailor Resumes**:
   - Click the **Batch Tailor** topbar Quick-Action tile, or open **Operations -> Batch Tailoring** and choose `Tailor 5`, `Tailor 10`, `Tailor 20`, `Tailor All`, or **Run Custom**.
   - To tailor or regenerate a single job, click **Generate** (or **Regenerate**) in its **Tailored Resume PDF** panel.
8. **Review Q&A Answers**:
   - Click the **Review Answers** topbar Quick-Action tile or open the **Q&A** tab to search the **Answer Pool**, filter by tag (`All Tags`, `Human`, `Auto`), add new entries (**+ Add Answer**), or edit `Auto` answers (which automatically promotes them to `Human`).
9. **Batch Apply**:
   - Click the **Batch Apply** topbar Quick-Action tile, or open **Operations -> Batch Apply**, set **Job Limit** and **Parallel Tabs**, and click **Batch Apply** (or click **Apply** on an individual job under **Review Actions**).
   - Review each prefilled browser window, submit manually if ready, and record the result in **Review Actions** (**Submitted**, **Defer**, **Skip**, **Failed**).
10. **Track Outcomes & Analytics**:
    - Update **Application Outcome & Follow-Up** (**Lifecycle Status**, **Follow-Up Date**, **Interview Stage**, **Outcome Notes**, and **Prefer** / **Block** company overrides) in the **Jobs** detail pane.
    - Open **Analytics** to inspect the **Pipeline Conversion Funnel**, **Daily Pipeline Runs**, **Latest Daily Digest** (with the **Past Digests** date picker), **Fit Score Tiers**, and **Source & ATS Breakdown**.
    - Watch the topbar **Notifications** tile for alerts (such as `profile_outdated` after editing your Resume Bank) and the **AI Quota** bar for 5-hour / weekly usage across your configured model families.
11. **Run Maintenance, Scheduling & Backups**:
    - Click the **Maintenance** topbar Quick-Action tile, or open **Operations -> Pipeline Maintenance** to run **Run All Maintenance**, **Check Broken Links**, **Mark Ghosted**, or **Clean Up Old Files** (toggle **Preview Only (Dry Run)** first to simulate).
    - Use **Operations -> Database Backups & Restore** (**Backup DB**, restore, or delete snapshots), **Settings -> System -> Windows Task Scheduler** (**Check Status**, **Enable Schedule**, **Disable Schedule**), and **Operations -> Danger Zone** when you need to reset data.

---

## User Manual

Run `.bat` commands from Command Prompt inside this project folder (double-clicking a `.bat` file in Windows Explorer also keeps the window open when finished).

### 1. Initialize & Sync Workspace (`setup_init.bat`)

Creates missing `user_data/` files from `templates/`, activates the `.githooks` privacy guard, and imports `.tex` resumes into `resume_bank/`. Contact details, links, education, and skills are inherited directly from `user_data/resume_bank/` at runtime unless overridden in `profile.yaml` or `filters.yaml`.

- Initialize missing files:
  ```bat
  setup_init.bat
  ```
- Common options:
  - `setup_init.bat --import-resume <tex_path> [--output <dir>] [--smart]` (convert a single-column `.tex` resume verbatim into `resume_bank/` YAML files; add `--smart` for a single LLM structural pass on unfamiliar templates)
  - `setup_init.bat --check` (read-only check of Python, MiKTeX, `agy`, Patchright, `resume_bank/` validity, and remaining `FILL_ME` fields in enabled config sections)
  - `setup_init.bat --force` (overwrite existing `user_data/` files with fresh templates)
  - `setup_init.bat --no-git-hooks` (skip configuring local `.githooks`)
- Files in `user_data/` to review:
  - `resume_bank/`: Modular YAML resume bank (`bank.yaml`, optional `template.tex` falling back to `templates/resume_bank/template.tex`, `experience.yaml`, `education.yaml`, `skills.yaml`, and `projects/*.yaml`).
  - `jobs.txt`: Optional manual job links or pasted descriptions separated by `===JOB===`.
  - `config/profile.yaml`: Country/postal code, work authorization, Equal Employment defaults, `never_auto_fill` topics, and optional overrides for contact info, links, and education (omitted or blank fields inherit from `user_data/resume_bank/` at runtime). Replace any remaining `FILL_ME` values. Keep `PAUSE_FOR_HUMAN` on fields you always want to answer yourself.
  - `config/filters.yaml`: Role titles, required skills (empty `keywords_any: []` defaults to `resume_bank/skills.yaml` at runtime), blocked words, max years of experience, allowed/disallowed locations (`allowed_locations`, optional `disallowed_locations`), geo-locked remote filtering, degree check (`enforce_degree_match`), resume match threshold (`min_resume_match_score`), and minimum fit score (`1`-`10`).
  - `config/sources.yaml`: Company job boards (Greenhouse global/EU, Lever global/EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday with bounded pagination, Pinpoint, Breezy HR, Personio `.de`/`.com`, and Teamtailor), free remote JSON feeds (`public_feeds`: Himalayas, Remotive, Jobicy), optional env-var API aggregators (`api_aggregators`: Adzuna `ADZUNA_APP_ID`/`ADZUNA_APP_KEY`, JSearch `JSEARCH_API_KEY`), board harvesting, and multi-site JobSpy queries (with optional `proxies` and LinkedIn pacing/fallback settings).
  - `config/settings.yaml`: Unified runtime settings for `llm` (centralized `cli_command` and `default_model` with optional stage overrides), `pipeline` (daily tailoring cap `max_tailor_per_run`, `tailor_batch_size`, parallel worker counts), `browser` & `pacing`, `safety`, `eligibility_guard`, `answer_drafting` (opt-in `enabled: false` toggle controlling AI auto-drafting of unmatched questions into `answer_pool`), `custom_site_assist` (including `allow_authenticated_portals`), `dashboard`, `lifecycle`, `maintenance`, and `scheduler`.

---

### 2. Full Daily Run (`run_daily.bat`)

Runs your daily workflow in one step: backs up data, finds jobs, filters and ranks them against your resume, closes dead job links, builds tailored 1-page resumes up to your daily cap, pulls custom application questions for newly tailored jobs and pre-writes answers, marks 30-day unanswered applications as ghosted, and writes (or appends to) today's report.

- Run everything:
  ```bat
  run_daily.bat
  ```
- Preview without saving changes:
  ```bat
  run_daily.bat --dry-run
  ```
- Common options:
  - `run_daily.bat --max-tailor 5` (limit resumes built today)
  - `run_daily.bat --discover-only` (find, filter, and queue jobs only)
  - `run_daily.bat --no-tailor` (skip resume building)
  - `run_daily.bat --no-draft` (skip question harvesting and answer writing)
  - `run_daily.bat --ats-only` (check company boards only)
  - `run_daily.bat --jobspy-only` (check job search sites only)
  - `run_daily.bat --feeds-only` (check free remote JSON feeds only)
  - `run_daily.bat --apis-only` (check optional env-var API aggregators only)
  - `run_daily.bat --no-feeds` / `--no-apis` (skip public feeds or API aggregators)
  - `run_daily.bat --no-harvest` (do not add new company boards)
  - `run_daily.bat --profile <name>` (use another filter preset)

---

### 3. Find & Filter Jobs (`discover_and_prep.bat`)

Finds jobs from company boards (Greenhouse global & EU, Lever global & EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday with paginated CXS polling, Pinpoint, Breezy HR, Personio, and Teamtailor), free structured remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), and job search sites (with optional `proxies`, automatic LinkedIn pacing/429 circuit-breaker, and search-engine fallback), discovers new company boards, filters out sponsorship/clearance, PhD, and geo-locked remote knockouts, scores how closely each job matches `user_data/resume_bank/` (`min_resume_match_score`), streams unbuffered stage progress/ETA, and queues matching jobs for tailoring.

- Run discovery and queue matches:
  ```bat
  discover_and_prep.bat
  ```
- Preview counts without saving:
  ```bat
  discover_and_prep.bat --dry-run
  ```
- Common options:
  - `discover_and_prep.bat --ats-only` (company boards only)
  - `discover_and_prep.bat --jobspy-only` (search sites only)
  - `discover_and_prep.bat --feeds-only` (free remote JSON feeds only)
  - `discover_and_prep.bat --apis-only` (optional env-var API aggregators only)
  - `discover_and_prep.bat --no-feeds` / `--no-apis` (skip public feeds or API aggregators)
  - `discover_and_prep.bat --harvest-only` (only find new company boards)
  - `discover_and_prep.bat --harvest-search` (also search the web for new company boards)
  - `discover_and_prep.bat --no-harvest` (skip new board search)
  - `discover_and_prep.bat --company <name>` (check one company)
  - `discover_and_prep.bat --ats <provider>` (check one ATS provider)
  - `discover_and_prep.bat --query <name>` (run one search query)
  - `discover_and_prep.bat --profile <name>` (use another filter preset)

---

### 4. Add Jobs Manually (`prep_batch.bat`)

Loads job links (including Greenhouse, Lever, Ashby, and company career pages) or pasted job descriptions from `user_data/jobs.txt`, ignores `#` comment lines, filters listings, and queues matches for tailoring.

1. Open `user_data/jobs.txt`.
2. Paste one or more job URLs or full job descriptions, separated by `===JOB===` on its own line.
3. Run:
   ```bat
   prep_batch.bat
   ```
- Optional filter preset: `prep_batch.bat --profile <name>`

---

### 5. Tailor Resumes (`run_agent.bat`)

Scores queued jobs in concurrent 10-job batches against `user_data/resume_bank/`, enforces hard geo-residency checks, skips low-scoring jobs, and selects priority-ordered experience/project/bullet/skill IDs in JSON using direct `stdin` prompts and configurable 3-job selection batches (`tailor_batch_size: 3`, daily cap `max_tailor_per_run: 5`), then deterministically renders `.tex` (preserving original YAML bullet order) and fits verified 1-page PDFs with live progress and rolling ETA.

- Tailor all queued jobs:
  ```bat
  run_agent.bat
  ```
- Tailor one specific job by database ID (bypasses `min_llm_fit_score` and resets status to `TAILORED`; prompts before regenerating already-submitted jobs unless `--yes` is passed):
  ```bat
  run_agent.bat --job-id <id>
  ```
- Common options:
  - `run_agent.bat --workers 4` (override `tailor_max_workers` parallel workers, default `3`)
  - `run_agent.bat --batch-size 3` (override `tailor_batch_size` jobs per selection call, default `3`)
  - `run_agent.bat --job-id <id> --yes` (regenerate a specific job without interactive submitted-job prompt)
  - `run_agent.bat --skip-fit-prepass` (skip batch fit pre-scoring and score during tailoring)
- Results are saved in `tailored_resumes/` alongside `batch_summary.csv`.

---

### 6. Pre-Write Application Answers (`draft_answers.bat`)

Pulls custom application questions for tailored Greenhouse, Lever, and Ashby jobs and resolves them against the centralized **Answer Pool** (`answer_pool` table with `Human` and `Auto` tags) using exact normalized-text matching plus compact LLM semantic fit (`resume_agent/apply/answer_matcher.py`). When `answer_drafting.enabled` is `true` (via `config/settings.yaml` or **Settings -> Browser -> Auto-Draft Unmatched Questions (AI)**), unmatched questions get concise grounded generic answers saved into `answer_pool` tagged `Auto`; when `false` (default), unmatched questions remain blank for manual review. Always skips sensitive topics listed in `never_auto_fill`.

- Draft answers for all pending questions:
  ```bat
  draft_answers.bat
  ```
- Common options:
  - `draft_answers.bat --dry-run` (preview what would be reused, skipped, or drafted)
  - `draft_answers.bat --job-id <id>` (draft for one job)
  - `draft_answers.bat --force` (replace existing answers on open jobs)
  - `draft_answers.bat --no-harvest-questions` (skip fetching new questions from ATS boards)

---

### 7. Fill & Review Applications (`apply_batch.bat`)

Opens a visible browser window, uploads your tailored PDF (plus a short grounded cover letter only when a form marks cover letter as required), navigates embedded ATS iframes and multi-step `Next` / `Continue` pages, fills work/education sections and known profile fields, and fills matched **Answer Pool** entries (or AI-drafted `Auto` answers when `answer_drafting.enabled` is `true`, marking `Auto` answers with `[REVIEW]` in the prompt card).

Safety rules:
- It **never** clicks final Submit for you, and stops immediately if a CAPTCHA appears.
- LinkedIn always opens as a quick-copy info sheet (and copies your PDF path to the clipboard) without browser automation.
- Login-gated portals (`workday`, `icims`, `taleo`) stay manual unless you set `allow_authenticated_portals: true` under `custom_site_assist` in `settings.yaml` and pass `--include-login-required` (or `--job-id <id>`), in which case it pauses for you to sign in inside the browser before prefilling.

- Start applying (up to 10 jobs by default):
  ```bat
  apply_batch.bat
  ```
- Common options:
  - `apply_batch.bat --dry-run` (list ready jobs, adapters, and PDF status)
  - `apply_batch.bat --job-id <id>` (open one specific job)
  - `apply_batch.bat --limit 5` (open at most 5 jobs)
  - `apply_batch.bat --parallel-tabs 3` (prefill up to 3 browser tabs side-by-side before reviewing them one by one)
  - `apply_batch.bat --ats all --enable-custom-ai` (also AI-fill custom company sites and SmartRecruiters)
  - `apply_batch.bat --no-custom-ai` (disable AI form filling on custom sites)
  - `apply_batch.bat --include-manual` (include manual-only sites)
  - `apply_batch.bat --include-login-required` (include sites needing login)

#### Prompt Controls During Each Application
After the form is prefilled, review the browser page, click Submit yourself if ready, then type a letter in Command Prompt:
- `s` : Mark **Submitted**
- `c` : **Capture** custom answers you typed on the page into the centralized **Answer Pool** (`Human`) to reuse later
- `d` : **Draft** answers for blank custom questions into the **Answer Pool** (`Auto`) and optionally type `y` to fill them into the page
- `r` : **Defer** for later review
- `x` : Mark **Closed / Skip**
- `f` : Mark **Failed** (saves an error screenshot)
- `q` : **Quit** session without changing the current job

---

### 8. Review & Track Dashboard (`launch_dashboard.bat`)

Opens a local web page (`http://127.0.0.1:8765`) to add jobs, trigger runs, review resumes, launch applications, edit reusable answers, and track interviews.

- Start dashboard:
  ```bat
  launch_dashboard.bat
  ```
- Common options:
  - `launch_dashboard.bat --no-browser` (start server without opening a tab)
  - `launch_dashboard.bat --port 8800` (use another port)
  - `launch_dashboard.bat --check` (verify dashboard setup without modifying data and exit)
- Press `Ctrl+C` in Command Prompt to stop the dashboard.

#### Dashboard Tabs (**Pause-Resume**)
Click **Pause-Resume** at the top-left anytime to return to the default **Homepage** (renders customizable Markdown from `docs/dashboard_home.md`). The topbar includes summary KPI shortcuts (including the clickable **Active Boards** tile and the **Notifications** alert tile), 6 one-click **Quick Actions** tiles (**Find Jobs**, **Filter**, **Batch Tailor**, **Batch Apply**, **Review Answers**, **Maintenance**), a live **AI Quota** bar (5-hour and weekly remaining percentages), and light/dark theme and refresh icons at the top-right.

- **Jobs**: Add jobs via **+ Add Job** (with a **Filter Preset** selector), run manual **Refilter**, click **Export Spreadsheet** for CSV export, toggle **Convert pay to annual** for the **Pay** column, select rows for **Bulk Actions** (**Skip Selected**, **Defer Selected**, **Tailor Selected**, **Delete Selected**), inspect capped 5-location rows (`and another X`) and collapsible **Job Posting** text, review split **Fit Assessment** (**Deterministic Fit Score** + **Recalculate Deterministic Fit**, **AI Fit Assessment** + **Recalculate AI Fit**), save **Notes & Follow-Up**, **Generate** / **Regenerate** tailored PDFs on demand, click **Apply** to launch `apply_batch.bat`, mark **Prefer** / **Block** on companies (updates only the active preset in `filters.yaml`), and track interview outcomes and follow-up dates.
- **Analytics**: View your cumulative **Pipeline Conversion Funnel** chart, **Daily Pipeline Runs** table, **Latest Daily Digest** with the **Past Digests** date picker, **Fit Score Tiers**, and **Source & ATS Breakdown**.
- **Q&A**: Search, filter by tag (`All Tags`, `Human`, `Auto`), add (`+ Add Answer`), edit (editing an `Auto` answer automatically promotes it to `Human`), or delete reusable generic answers in the centralized **Answer Pool** (`/api/answer-pool`, with `/api/answer-vault` alias).
- **Profile**: View, edit, import (`.tex` paste verbatim/smart), and preview your modular resume (`Header` with **Pinned Sections** and **Restore Defaults**, `Experience`, `Education`, `Publications`, `Skills`, `Projects`, `Template` with a compact rich/raw LaTeX editor) in **Base Resume Preview** (`default` 1-page selection, `Show all entries`, or **Preview** unsaved edits), plus edit `user_data/config/profile.yaml` in **App Profile** (shows `Pulled from Resume` inherited fields with optional overrides and `PAUSE_FOR_HUMAN` controls). Saving Resume Bank changes triggers a non-dismissible `profile_outdated` notification instead of auto-resetting existing jobs; saving **App Profile** does not affect tailored jobs.
- **Filters**: Visually create, switch, activate, delete, and edit presets in `user_data/config/filters.yaml` (with automatic resume-skill fallback preview when `keywords_any` is empty). Saving updates `filters.yaml` without auto-refiltering; click **Refilter** in **Jobs** (or the **Filter** Quick-Action tile) when ready.
- **Sources**: Manage `user_data/config/sources.yaml` and tracked boards across 5 sub-tabs: **Boards** (inline top-row **Add** with `Pinned` dropdown, enable/disable, block/unblock, remove, 12 ATS platforms, **Manual Job Links (`jobs.txt`)** editor/importer, and **Bulk Import Company Career Pages**), **Feeds & APIs** (Himalayas, Remotive, Jobicy, plus structured Adzuna/JSearch query cards with env-var status badges), **JobSpy**, **Discovery** (board harvesting and polling settings), and **Runs** (recent discovery history).
- **Operations**: Toggle **Preview Only (Dry Run)**, monitor streaming stdout/stderr in **Live Task Monitor** (**Clear** / **Stop**), run **Full Daily Pipeline**, **Find Jobs (Discovery Only)**, **Batch Tailoring** (`Tailor 5`/`10`/`20`/`All` or **Run Custom**), **Batch Apply** (**Job Limit** & **Parallel Tabs**), **Pipeline Maintenance** (`Run All Maintenance`, `Check Broken Links`, `Mark Ghosted`, `Clean Up Old Files`), **Setup Health Check** (`Check Setup`), **Database Backups & Restore** (`Backup DB`, restore/delete snapshots), and the red **Danger Zone** resets via `/api/ops/reset/*`.
- **Settings**: Manage unified `user_data/config/settings.yaml` across 5 sub-tabs: **AI & Pipeline** (models, `max_tailor_per_run`, `tailor_batch_size`, workers), **AI Instructions** (custom prompt overrides in `data/prompts/` with a token/cost warning banner and **Save** / **Reset to Default** controls), **Browser** (browser/pacing, **Auto-Draft Unmatched Questions (AI)** toggle synced to `answer_drafting.enabled`, custom site assist, and locked safety indicators), **Detection** (unified pill tag editor for closed and knockout phrases), and **System** (dashboard loopback host/port, lifecycle thresholds, retention, and **Windows Task Scheduler** controls: **Check Status**, **Enable Schedule**, **Disable Schedule**).

---

### 9. Clean Up & Back Up Data (`run_maintenance.bat`)

Checks open jobs for closed links (including Ashby board status and active-form checks), marks 30-day unanswered submissions as ghosted, prunes stored full posting text (`raw_text`) from `REJECTED_RULES` and `REJECTED_LLM` jobs to save disk space, refreshes `batch_summary.csv`, backs up your job database, and deletes expired error screenshots and old digests.

- Run all cleanup tasks:
  ```bat
  run_maintenance.bat
  ```
- Preview without changing anything:
  ```bat
  run_maintenance.bat --dry-run
  ```
- Run single tasks:
  - `run_maintenance.bat --check-links`
  - `run_maintenance.bat --mark-ghosted`
  - `run_maintenance.bat --backup`
  - `run_maintenance.bat --cleanup`

---

### 10. Schedule Daily Runs (`setup_scheduler.bat`)

Creates or removes a daily Windows Task Scheduler job that runs `run_daily.bat` automatically (configured to run on battery and catch up automatically as soon as your PC wakes from sleep).

- Show the schedule commands (makes no changes):
  ```bat
  setup_scheduler.bat --print-command
  ```
- Turn on daily automatic runs:
  ```bat
  setup_scheduler.bat --install
  ```
- Set a custom 24-hour time when installing:
  ```bat
  setup_scheduler.bat --install --time 07:30
  ```
- Check current schedule status:
  ```bat
  setup_scheduler.bat --status
  ```
- Remove the daily schedule:
  ```bat
  setup_scheduler.bat --uninstall
  ```

---

### 11. Reset Pipeline Data (`reset_data.bat` & Dashboard Danger Zone)

The lock-checked, path-jailed reset engine in `resume_agent/ops/reset_data.py` supports 4 reset modes:
- **Reset All Pipeline Data** (`reset_data.bat` CLI or **Operations -> Danger Zone** -> `POST /api/ops/reset/pipeline-data`): deletes `data/jobs.db`, backups, digests, logs, error screenshots, lockfiles, `queue/`, `sandbox/`, `tailored_resumes/`, and stray root LaTeX build files while keeping pipeline source code, `user_data/` (`resume_bank/`, `jobs.txt`, `config/*.yaml`), and your Patchright `data/browser_profile/` login session intact by default.
- **Clear Pipeline Metadata** (**Danger Zone** -> `POST /api/ops/reset/pipeline-metadata`): clears `discovery_runs`, `pipeline_runs`, `job_events`, `failed_board_candidates`, `ats_boards`, and `company_overrides` while keeping `jobs`, `answer_pool`, and `user_data/`.
- **Clear All Data & User Data** (**Danger Zone** -> `POST /api/ops/reset/user-data`): wipes all pipeline runtime data and `user_data/`, then restores blank template files from `templates/`.
- **Reset Answer Pool** (**Danger Zone** -> `POST /api/ops/reset/answer-pool`): clears all saved `Human` and `Auto` entries in `answer_pool` while keeping `jobs`, pipeline metadata, and `user_data/`.

CLI options (`reset_data.bat`):
- Preview what would be deleted without changing disk:
  ```bat
  reset_data.bat --dry-run
  ```
- Reset generated data (prompts to type `RESET`):
  ```bat
  reset_data.bat
  ```
- Common options:
  - `reset_data.bat --yes` (skip confirmation prompt)
  - `reset_data.bat --include-browser-profile` (also delete `data/browser_profile/` browser cookies/session)
