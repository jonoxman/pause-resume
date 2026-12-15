# Resume Tailoring & HITL Apply Agent

Automated job discovery, resume-grounded BM25 prefiltering, standalone AI fit filtering, JSON-ID modular resume bank tailoring with deterministic LaTeX rendering, grounded answer drafting, and human-in-the-loop (HITL) application prefill for Windows 10/11.

## Why Use This?

Most LLM resume tools rewrite your bullets from scratch, producing generic AI phrasing, hallucinated metrics, and broken layouts. This pipeline treats resume tailoring as a **selection and layout problem**, not a text-generation problem.

* **Zero AI Slop (100% Human Prose):** Instead of maintaining one static resume, you build a modular bank of roles, projects, publications, tiered skills, and multiple angle-specific bullets per entry through a local web UI (or by importing an existing `.tex` file). The LLM never edits your words. It only returns IDs selecting the best subset for each role.
* **Deterministic LaTeX Fitting:** Python renders the chosen entries into a fixed template (the default single-column layout or your own custom `.tex`) and compiles with `pdflatex`. If a resume overflows or leaves excess whitespace, the fitter deterministically trims or promotes backup bullets and core skills to hit your configured page limit (1 page by default, or optional 2-5 pages).
* **Decoupled Multi-Stage Filtering Funnel:** Discovery pulls from direct company ATS feeds, remote boards, and aggregators with bounded caps and a 14-day ingested-jobs cache, then runs fast deterministic pre-filtering (titles, keywords, location, experience, BM25) before spending tokens on standalone AI fit scoring. Only high-scoring matches proceed to resume assembly.
* **Local Job Board (Human-in-the-Loop):** Every matched listing lands in a local dashboard with its fit scores, direct posting link, and tailored PDF ready on hand. You review and submit on your own terms instead of blindly spamming applications.

## Quota Usage
This project hooks into your own Google Antigravity CLI to use its agentic AI - it is designed to be used with a monthly Gemini plan. Therefore, running the agentic portions of the project will consume some of your Gemini quota. It is hard to quantify exactly how many tokens are used, and how this impacts your quota. If you rely on Gemini in Antigravity for other work, you should keep in mind that running this tool could interfere with your usage limits.

By default, the model used is Gemini 4 Hydrogen (Low), which consumes very little AI quota. In one test run, fit-scoring about 450 jobs and tailoring resumes for the resulting 130 good-fit jobs consumed about 20% of the 5-hour Gemini quota on a Pro plan as of December 2, 2026, which was less than 5% of the total weekly limit. This is no guarantee of performance, but can be used as a general reference point.

## Project Layout
- Root numbered scripts (`00_launch_dashboard.bat` through `06_maintenance.bat`) and utility scripts (`setup_init.bat`, `run_pipeline.bat`, `reset_data.bat`): user-facing Windows CLI entrypoints.
- `scripts/setup_scheduler.bat`: Windows Task Scheduler helper wrapper for daily automatic runs.
- `.githooks/`: local `pre-commit` privacy hook blocking accidental commits of `user_data/` paths or personal contact tokens.
- `resume_agent/`: internal Python package grouped into `core/` (`db/`, `resume_bank/`, `config_loader/`, `llm_client.py`, `http_client.py`, `latex_text.py`, `models.py`), `discovery/` (`ats_providers/`), `filtering/`, `tailoring/` (`prompt_builder.py`, `page_fitter.py`), `apply/` (`draft_prompts.py`, `field_rules.py`, `hitl_prompt.py`, `adapters/{dom_snapshot,action_executor}.py`), and `ops/` (`ai_autopopulate.py`, `dashboard_context.py`, `dashboard_schemas.py`, `routes_*.py`, plus zero-CDN/zero-bundler `dashboard_static/` assets).
- `tests/`: domain-organized pytest suite under `tests/{core,discovery,tailoring,apply,ops,ui}/` with shared fixtures in `tests/conftest.py`.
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
   run_pipeline.bat --dry-run
   05_apply.bat --dry-run
   00_launch_dashboard.bat --check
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
2. **Preview and run the end-to-end pipeline** (backup, job discovery, deterministic pre-filtering, AI fit filtering, stale-link check, resume tailoring, question harvesting and answer pre-drafting, ghost check, and daily digest):
   ```bat
   run_pipeline.bat --dry-run
   run_pipeline.bat
   ```
   *(Or run stages individually: `01_find_jobs.bat`, `02_pre_filter.bat`, `03_ai_filter.bat`, `04_tailor.bat`, and `05_apply.bat` for CLI apply; use `06_maintenance.bat` for cleanup/backups and `scripts/setup_scheduler.bat` for daily scheduling.)*
3. **Review outcomes and launch applications in the web dashboard** (`http://127.0.0.1:8765`):
   ```bat
   00_launch_dashboard.bat
   ```

### Dashboard

Use the slim 2-row header (navigation tabs, AI quota, notifications, and the **Settings** gear icon on Row 1; the top action buttons bar on Row 2) to run the full pipeline at `http://127.0.0.1:8765`:

1. Run `00_launch_dashboard.bat` to open the dashboard at `http://127.0.0.1:8765`.
2. Open the **Settings** gear icon in the top-right header to review your AI model, browser, and pipeline defaults, and check **Operations** -> **Setup Health** if initializing your workspace.
3. Open **Profile** to import or edit your modular resume, and open **Form Responses** to fill in **Application Profile** (`Save All Profile Changes`).
4. Open **Sources** to manage career boards and discovery feeds, and open **Filters** to set job criteria (**Save & Use These Filters**).
5. In the top action buttons bar, click **Find Jobs** (twice within 2 seconds to confirm) to pull openings, click **Run Whole Pipeline** to run all stages in sequence, or click a button's dropdown arrow to adjust stage settings.
6. Click **Keyword Filter** and **AI Filter** in the top action buttons bar to screen and AI-score matching jobs.
7. Open **Jobs** to review matched roles and fit scores, then click **Tailor** in the action buttons bar to build tailored PDFs.
8. Open **Form Responses** to review or add answers in the **Answer Pool**, then click **Apply** in the action buttons bar to launch a **Batch Apply** session.
9. Open **Analytics** for conversion funnels and digests, **Operations** for **Run Logs**, **Setup Health**, and backups, and click **Maintenance** in the action buttons bar to clean up and back up.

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
  - `resume_bank/`: Modular YAML resume bank (`bank.yaml`, optional `template.tex` falling back to `templates/resume_bank/template.tex`, `experience.yaml`, `education.yaml`, `publications.yaml`, `skills.yaml`, and `projects/*.yaml`).
  - `jobs.txt`: Optional manual job links or pasted descriptions separated by `===JOB===`.
  - `config/profile.yaml`: Country/postal code, work authorization, Equal Employment defaults, `never_auto_fill` topics (edited in **Settings -> Apply**), and optional overrides for contact info, links, and education (omitted or blank fields inherit from `user_data/resume_bank/` at runtime). Replace any remaining `FILL_ME` values. Keep `PAUSE_FOR_HUMAN` (**Force Manual Fill**) on fields you always want to answer yourself.
  - `config/filters.yaml`: Role titles, required skills (empty `keywords_any: []` defaults to `resume_bank/skills.yaml` at runtime), blocked words, max years of experience, allowed/disallowed locations (`allowed_locations`, optional `disallowed_locations`), geo-locked remote filtering, degree check (`enforce_degree_match`), whole-number `1-10` resume match threshold (`min_resume_match_score`), and minimum fit score (`1`-`10`).
  - `config/sources.yaml`: Company job boards (Greenhouse global/EU, Lever global/EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday with bounded pagination, Pinpoint, Breezy HR, Personio `.de`/`.com`, and Teamtailor), free remote JSON feeds (`public_feeds`: Himalayas, Remotive, Jobicy), optional env-var API aggregators (`api_aggregators`: Adzuna `ADZUNA_APP_ID`/`ADZUNA_APP_KEY`, JSearch `JSEARCH_API_KEY`), board harvesting, and multi-site JobSpy queries (with optional `proxies` and LinkedIn pacing/fallback settings).
  - `config/settings.yaml`: Unified runtime settings for `llm` (canonical single `llm.default_model` + `llm.cli_command`, with no per-stage model keys on disk), `pipeline` (discovery caps `discover_max_new_jobs` / `discover_max_runtime_sec`, 14-day ingested-jobs cache `ingested_cache_ttl_days`, AI fit cap `ai_filter_max_jobs`, daily tailoring cap `max_tailor_per_run`, `tailor_batch_size`, optional multi-page resume settings `allow_multi_page_resume` / `max_resume_pages`, parallel worker counts), `browser` & `pacing`, `safety`, `eligibility_guard`, `answer_drafting` (opt-in `enabled: false` toggle controlling AI auto-drafting of unmatched questions into `answer_pool`), `custom_site_assist` (including `allow_authenticated_portals`), `dashboard`, `lifecycle`, `maintenance`, and `scheduler`.
- **Dashboard**: Run **Operations -> Setup Health -> Initialize Workspace** (or **Check Setup**, equivalent to `setup_init.bat --check`), import or edit your resume in **Profile** (hidden internal IDs, optional default-loaded **Template** note, collapsed **Advanced Layout**, **Publications**, **Pinned Sections**, **Restore Defaults**, cross-tab edit caching with unified **Save**, and red overflow field highlights), and configure `profile.yaml`, `filters.yaml`, `sources.yaml`, and `settings.yaml` in **Form Responses -> Application Profile**, **Filters**, **Sources**, and **Settings** (**Pipeline**, **AI Settings**, **Browser**, **Detection**, **System**).

---

### 2. Full Daily Run (`run_pipeline.bat`)

Runs your daily workflow in one step: backs up data, discovers jobs, runs deterministic pre-filtering, runs AI fit filtering, closes dead job links, builds tailored resumes up to your daily cap, pulls custom application questions for newly tailored jobs and pre-writes answers (when enabled), marks 30-day unanswered applications as ghosted, and writes (or appends to) today's report.

- Run everything:
  ```bat
  run_pipeline.bat
  ```
- Preview without saving changes:
  ```bat
  run_pipeline.bat --dry-run
  ```
- Common options:
  - `run_pipeline.bat --max-ai-filter 20` (limit jobs AI-scored today)
  - `run_pipeline.bat --max-tailor 5` (limit resumes built today)
  - `run_pipeline.bat --discover-only` (find and queue jobs only)
  - `run_pipeline.bat --no-ai-filter` (skip AI fit filtering)
  - `run_pipeline.bat --no-tailor` (skip resume building)
  - `run_pipeline.bat --no-draft` (skip question harvesting and answer writing)
  - `run_pipeline.bat --ats-only` (check company boards only)
  - `run_pipeline.bat --jobspy-only` (check job search sites only)
  - `run_pipeline.bat --feeds-only` (check free remote JSON feeds only)
  - `run_pipeline.bat --apis-only` (check optional env-var API aggregators only)
  - `run_pipeline.bat --no-feeds` / `--no-apis` (skip public feeds or API aggregators)
  - `run_pipeline.bat --no-harvest` (do not add new company boards)
  - `run_pipeline.bat --profile <name>` (use another filter preset)
- **Dashboard**: Click **Run Whole Pipeline** in **Quick Actions** (2-click confirm) and monitor streaming output, **Run Logs**, and **Session Action Logs** in **Operations -> Live Task Monitor**. Inspect results in **Analytics** (**Latest Daily Digest** with the **Past Digests** date picker) and watch topbar **Notifications** and **AI Quota**.

---

### 3. Find Jobs (`01_find_jobs.bat`)

Discovers jobs from company boards (Greenhouse global & EU, Lever global & EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday with paginated CXS polling, Pinpoint, Breezy HR, Personio, and Teamtailor), free structured remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), and job search sites (with optional `proxies`, automatic LinkedIn pacing/429 circuit-breaker, and search-engine fallback), harvests new company boards, skips previously seen postings early via the 14-day disk-backed ingested-jobs cache (`data/ingested_jobs_cache.json`, configurable via `ingested_cache_ttl_days`), enforces optional discovery caps (`discover_max_new_jobs`, `discover_max_runtime_sec`), and records new openings as `DISCOVERED`.

- Run discovery:
  ```bat
  01_find_jobs.bat
  ```
- Preview counts without saving:
  ```bat
  01_find_jobs.bat --dry-run
  ```
- Common options:
  - `01_find_jobs.bat --max-new-jobs 50` (stop after inserting N new unique jobs)
  - `01_find_jobs.bat --max-runtime-sec 300` (stop discovery cleanly after N seconds)
  - `01_find_jobs.bat --ats-only` (company boards only)
  - `01_find_jobs.bat --jobspy-only` (search sites only)
  - `01_find_jobs.bat --feeds-only` (free remote JSON feeds only)
  - `01_find_jobs.bat --apis-only` (optional env-var API aggregators only)
  - `01_find_jobs.bat --no-feeds` / `--no-apis` (skip public feeds or API aggregators)
  - `01_find_jobs.bat --harvest-only` (only find new company boards)
  - `01_find_jobs.bat --harvest-search` (also search the web for new company boards)
  - `01_find_jobs.bat --no-harvest` (skip new board search)
  - `01_find_jobs.bat --company <name>` (check one company)
  - `01_find_jobs.bat --ats <provider>` (check one ATS provider)
  - `01_find_jobs.bat --query <name>` (run one search query)
  - `01_find_jobs.bat --profile <name>` (use another filter preset)
- **Manual Job Links (`user_data/jobs.txt`)**: Add individual manual job links strictly in **Jobs -> + Add Job** (or run `python -m resume_agent.discovery.prep_queue [--profile <name>]` from CLI for `user_data/jobs.txt`).
- **Dashboard**: Adjust pop-out settings (**Max New**, **Time Limit**, **Cache Expiry**, **Mark Stale**) on the **Find Jobs** split-button tile in **Quick Actions** and click twice within 2 seconds to run across all enabled sources. Manage company boards in **Sources -> Boards** (single careers URL add via `POST /api/boards/from-url` and collapsed **Advanced Sources**), inspect **Runs**, and use the AI auto-populate button (`POST /api/sources/ai-populate`) for **Feeds & APIs**, **JobSpy**, and **Discovery**.

---

### 4. Pre-Filter Jobs (`02_pre_filter.bat`)

Applies deterministic rules from your active `user_data/config/filters.yaml` preset (merged with SQLite `company_overrides`), filters out sponsorship/clearance, PhD, and geo-locked remote knockouts, and scores each job against `user_data/resume_bank/` using BM25 + skill overlap on the whole-number `1-10` Resume Match scale (`min_resume_match_score`, `resume_match_score`), marking jobs `PREFILTER_PASSED` or `REJECTED_RULES`.

- Re-evaluate discovered and open jobs:
  ```bat
  02_pre_filter.bat
  ```
- Common options:
  - `02_pre_filter.bat --profile <name>` (run using a specific filter preset)
- **Dashboard**: Set pop-out **Batch**, **Profile**, and **Min Score** settings on the **Keyword Filter** tile in **Quick Actions** (2-click confirm), use the AI auto-populate button beneath **Target Role Summary** in **Filters** (`POST /api/filters/ai-populate`), or click **Refilter** in **Jobs**.

---

### 5. AI Fit Filtering (`03_ai_filter.bat`)

Runs standalone batched AI fit scoring (`llm.default_model`, default `gemini-4-hydrogen-low`, `fit_batch_size: 10`, `fit_max_workers: 2`) on `PREFILTER_PASSED` jobs grounded on `user_data/resume_bank/`, enforcing hard geo-residency checks and promoting matching jobs (`>= min_llm_fit_score`) to `AI_FILTER_PASSED` (or marking low matches `REJECTED_LLM`).

- Run AI fit filtering (up to `ai_filter_max_jobs`, default 20):
  ```bat
  03_ai_filter.bat
  ```
- Common options:
  - `03_ai_filter.bat --max-jobs 50` (or `0` for all `PREFILTER_PASSED` jobs)
  - `03_ai_filter.bat --dry-run` (preview eligible jobs without calling the LLM)
  - `03_ai_filter.bat --batch-size 10 --workers 2 --timeout-sec 120` (override batching/concurrency)
- **Dashboard**: Set pop-out **Batch**, **Profile**, and **Min Fit** settings on the **AI Filter** tile (marked with an AI sparkle icon) in **Quick Actions** (2-click confirm). You can also inspect and recalculate individual scores in **Jobs -> Fit Assessment** (**Recalculate Deterministic Fit** / **Recalculate AI Fit**).

---

### 6. Tailor Resumes (`04_tailor.bat`)

Tailors resumes for `AI_FILTER_PASSED` jobs (plus `PREFILTER_PASSED` jobs only when `allow_tailor_without_ai_filter` is enabled) by selecting priority-ordered experience/project/publication/bullet/skill IDs in JSON using direct `stdin` prompts and configurable 3-job selection batches (`tailor_batch_size: 3`, daily cap `max_tailor_per_run: 5`), then deterministically renders `.tex` (preserving original YAML bullet order) and fits verified 1-page (or configured 2-5 page) PDFs with live progress and rolling ETA.

- Tailor queued `AI_FILTER_PASSED` jobs:
  ```bat
  04_tailor.bat
  ```
- Tailor one specific job by database ID (bypasses `min_llm_fit_score` and resets status to `TAILORED`; prompts before regenerating already-submitted jobs unless `--yes` is passed):
  ```bat
  04_tailor.bat --job-id <id>
  ```
- Common options:
  - `04_tailor.bat --workers 4` (override `tailor_max_workers` parallel workers, default `3`)
  - `04_tailor.bat --batch-size 3` (override `tailor_batch_size` jobs per selection call, default `3`)
  - `04_tailor.bat --job-id <id> --yes` (regenerate a specific job without interactive submitted-job prompt)
  - `04_tailor.bat --run-fit-prepass` (opt-in legacy inline fit pre-pass before tailoring)
- Results are saved in `tailored_resumes/` alongside `batch_summary.csv`.
- **Dashboard**: Set the pop-out **Batch** setting on the **Tailor** tile (marked with an AI sparkle icon) in **Quick Actions** (2-click confirm), or select rows in **Jobs** for **Bulk Actions -> Tailor Selected**. For a single job, open it in **Jobs** and click **Generate** / **Regenerate** in **Tailored Resume PDF**.

---

### 7. Pre-Write & Reuse Application Answers (Form Responses / Answer Pool)

Custom application questions for tailored Greenhouse, Lever, and Ashby jobs are resolved against the centralized **Answer Pool** (`answer_pool` table with `Human` and `Auto` tags) using exact normalized-text matching plus compact LLM semantic fit (`resume_agent/apply/answer_matcher.py`). When `answer_drafting.enabled` is `true` (via `config/settings.yaml`, the pop-out **AI Draft** control on the **Apply** Quick Action tile, or **Settings -> AI Settings -> Auto-Draft Unmatched Questions (AI)**), unmatched questions get concise grounded generic answers saved into `answer_pool` tagged `Auto`; when `false` (default), unmatched questions remain blank for manual review. Always skips sensitive topics listed in `never_auto_fill` (managed in **Settings -> Apply -> Never Auto-Fill Topics**).

- Run standalone answer drafting from CLI (optional; also runs inside `run_pipeline.bat` when enabled):
  ```bat
  python -m resume_agent.apply.draft_answers
  ```
- Common CLI options: `--dry-run`, `--job-id <id>`, `--force`, `--no-harvest-questions`.
- **Dashboard**: Open the 2-column **Form Responses** view to manage the **Answer Pool** (search, filter `All Tags` / `Human` / `Auto`, `+ Add Answer`, edit to promote `Auto` to `Human`, delete) and **Application Profile** (editable fields including Education, `Pulled from Resume` / `Manually Entered` / `Not Set in Resume` badges, `Yes`/`No`/`Force Manual Fill` controls, **Reset to Resume Defaults** via `POST /api/profile/reset-defaults`, and unified **Save All Profile Changes**), and toggle **AI Draft** on the **Apply** Quick Action tile or **Settings -> AI Settings -> Auto-Draft Unmatched Questions (AI)**.

---

### 8. Fill & Review Applications (`05_apply.bat`)

Opens a visible browser window, uploads your tailored PDF (plus a short grounded cover letter only when a form marks cover letter as required), navigates embedded ATS iframes and multi-step `Next` / `Continue` pages, fills work/education sections and known profile fields, and fills matched **Answer Pool** entries (or AI-drafted `Auto` answers when `answer_drafting.enabled` is `true`, marking `Auto` answers with `[REVIEW]` in the prompt card).

Safety rules:
- It **never** clicks final Submit for you, and stops immediately if a CAPTCHA appears.
- LinkedIn always opens as a quick-copy info sheet (and copies your PDF path to the clipboard) without browser automation.
- Login-gated portals (`workday`, `icims`, `taleo`) stay manual unless you set `allow_authenticated_portals: true` under `custom_site_assist` in `settings.yaml` and pass `--include-login-required` (or `--job-id <id>`), in which case it pauses for you to sign in inside the browser before prefilling.

- Start applying (up to 10 jobs by default):
  ```bat
  05_apply.bat
  ```
- Common options:
  - `05_apply.bat --dry-run` (list ready jobs, adapters, and PDF status)
  - `05_apply.bat --job-id <id>` (open one specific job)
  - `05_apply.bat --limit 5` (open at most 5 jobs)
  - `05_apply.bat --parallel-tabs 3` (prefill up to 3 browser tabs side-by-side before reviewing them one by one)
  - `05_apply.bat --ats all --enable-custom-ai` (also AI-fill custom company sites and SmartRecruiters)
  - `05_apply.bat --no-custom-ai` (disable AI form filling on custom sites)
  - `05_apply.bat --include-manual` (include manual-only sites)
  - `05_apply.bat --include-login-required` (include sites needing login)

#### Prompt Controls During Each Application
After the form is prefilled, review the browser page, click Submit yourself if ready, then type a letter in Command Prompt:
- `s` : Mark **Submitted**
- `c` : **Capture** custom answers you typed on the page into the centralized **Answer Pool** (`Human`) to reuse later
- `d` : **Draft** answers for blank custom questions into the **Answer Pool** (`Auto`) and optionally type `y` to fill them into the page
- `r` : **Defer** for later review
- `x` : Mark **Closed / Skip**
- `f` : Mark **Failed** (saves an error screenshot)
- `q` : **Quit** session without changing the current job
- **Dashboard**: Configure pop-out **Batch** and **AI Draft** settings on the **Apply** split-button tile in **Quick Actions** (2-click confirm), or click **Apply** on a job in **Jobs**. Update job state via the single status control with friendly status labels and save **Notes & Follow-Up** in the single bottom card in **Jobs**.

---

### 9. Review & Track Dashboard (`00_launch_dashboard.bat`)

Opens a local web page (`http://127.0.0.1:8765`) to add jobs, trigger runs, review resumes, launch applications, edit reusable answers, and track interviews.

- Start dashboard:
  ```bat
  00_launch_dashboard.bat
  ```
- Common options:
  - `00_launch_dashboard.bat --no-browser` (start server without opening a tab)
  - `00_launch_dashboard.bat --port 8800` (use another port)
  - `00_launch_dashboard.bat --check` (verify dashboard setup without modifying data and exit)
- Press `Ctrl+C` in Command Prompt to stop the dashboard.

#### Dashboard Topbar, Quick Actions & Tabs (**Pause-Resume**)
Click **Pause-Resume** at the top-left anytime to return to the default **Homepage** (renders customizable Markdown from `docs/dashboard_home.md`).
- **Slim 2-Row Header**:
  - **Row 1**: Single-line navigation tabs ordered left-to-right (`Jobs`, `Profile`, `Filters`, `Sources`, `Form Responses`, `Analytics`, `Operations`) plus right-aligned `[AI Quota] [Notifications] [Settings Gear, Theme & Refresh]` controls (the 8-box KPI strip has been removed). **AI Quota** displays the provider name with 5-hour clock and 7-day calendar SVG icons, a clickable popover with relative reset times, and responsive single-line header collapse on narrow viewports. **Notifications** displays a hover-cleared pulse dot for new alerts, auto-expands single alerts, and opens clickable full-text notification tiles that navigate to the relevant dashboard section. The **Settings** gear icon (`#topbar-settings-btn`) opens **Settings**.
  - **Row 2 (7 Split-Button Quick Action Tiles)**: `Find Jobs -> Keyword Filter -> AI Filter -> Tailor -> Apply -> Maintenance -> Run Whole Pipeline` (**Initialize Workspace** moved to **Operations -> Setup Health**). Each tile is a split button with a hover-highlighted settings dropdown containing all relevant per-stage settings synced bidirectionally with **Settings** and **Filters** via `PATCH /api/ops/quick-settings`, 2-click (2-second) confirm & interrupt, concurrent execution of non-conflicting stages, higher-contrast light/dark status colors with red blocker notices on unmet prerequisites, dynamic relative-time hover tooltips, high-contrast dark-theme AI sparkle icons on AI stages (**AI Filter**, **Tailor**, **Apply**), and live eligible counts.
- **FIFO Confirmation Queue & In-App Modals**: Directly beneath the header sits the dedicated global inline confirmation bar (`#action-notice-bar`), a session-only FIFO queue (max 10 messages, `(+N)` counter for queued notices, duplicate-message suppression, dismissible, with a faded idle placeholder when empty). Destructive or reset confirmations across all tabs use the in-app `window.uiConfirm` modal instead of browser `confirm`/`alert` popups.
- **Modular Zero-CDN Frontend**: Built with vanilla HTML/CSS/JS modules in `resume_agent/ops/dashboard_static/` (`common.js`, `shell.js`, `jobs_tab.js`, `qa_tab.js`, `analytics_tab.js`, `resume_bank_tab.js`, `notifications_widget.js`, `quick_actions.js`, `quota_widget.js`, `settings_sections.js`, `settings_prompts.js`, `tokens.css`, `base.css`) with zero external CDN or bundler dependencies and AI-friendly user copy (zero `LLM` mentions in dashboard UI).

#### Main Dashboard Tabs
- **Jobs**: Add individual manual job links strictly here via **+ Add Job** (with a **Filter Preset** selector), run manual **Refilter**, click **Export Spreadsheet** for CSV export, toggle **Convert pay to annual** for the **Pay** column, configure **Per Page** and page through results with **Jobs pagination**, select rows for **Bulk Actions** (**Skip Selected**, **Defer Selected**, **Tailor Selected**, **Delete Selected**), inspect capped 5-location rows (`and another X`) and collapsible **Job Posting** text, review split **Fit Assessment** (**Deterministic Fit Score** on the whole-number `1-10` scale + **Recalculate Deterministic Fit**, **AI Fit Assessment** + **Recalculate AI Fit**), manage status through a single progression-ordered Status dropdown (`New`..`Offer`, non-progression terminal statuses, `Skipped` right before `Failed`, and `Failed` at the bottom) with friendly status labels, save **Notes & Follow-Up** in the single bottom card, **Generate** / **Regenerate** tailored PDFs on demand, click **Apply** to launch `05_apply.bat`, and mark **Prefer** / **Block** on companies (updates only the active preset in `filters.yaml`).
- **Profile**: View, edit, import (`.tex` paste verbatim/smart), and preview your modular resume (`Header` with **Pinned Sections** and **Restore Defaults**, `Experience`, `Education`, `Publications`, `Skills`, `Projects`, `Template` with optional default-loaded Template note and a compact rich/raw LaTeX editor) in **Base Resume Preview** (`default` selection, `Unrestricted Preview`, or **Preview** unsaved edits), with hidden internal IDs and collapsed **Advanced Layout**. Unsaved edits are cached across Resume Bank subtabs so clicking **Save** on any Resume Bank subtab saves all resume sections atomically (`PUT /api/resume-bank/all`). Layout overflows highlight the exact offending subtabs and individual fields in red. Saving Resume Bank changes triggers a non-dismissible `profile_outdated` notification instead of auto-resetting existing jobs; saving **Application Profile** does not affect tailored jobs.
- **Filters**: Visually create, switch, activate, delete, and edit presets in `user_data/config/filters.yaml` using the whole-number `1-10` Resume Match scale (`min_resume_match_score`, with automatic resume-skill fallback preview when `keywords_any` is empty), plus an AI auto-populate button beneath **Target Role Summary** (`POST /api/filters/ai-populate`) with a review disclaimer. Displays an inactive saved filter banner when viewing a non-active preset and saves via a single **Save & Use These Filters** button without auto-refiltering; click **Refilter** in **Jobs** (or **Keyword Filter** in **Quick Actions**) when ready.
- **Sources**: Manage `user_data/config/sources.yaml` and tracked boards across primary **Boards** (single careers URL board add via `POST /api/boards/from-url`, collapsed **Advanced Sources**) and **Runs** subtabs, plus a separate AI-powered container for **Feeds & APIs**, **JobSpy**, and **Discovery** with an AI auto-populate button (`POST /api/sources/ai-populate`, skipping API-key aggregators such as Adzuna and JSearch).
- **Form Responses**: Side-by-side 2-column collapsible layout with **Answer Pool** on the left (search, filter by `All Tags` / `Human` / `Auto`, `+ Add Answer`, edit to auto-promote `Auto` to `Human`, or delete via `/api/answer-pool` and `/api/answer-vault` alias) and **Application Profile** on the right (editable fields including Education, faded placeholder hints, `Pulled from Resume` / `Manually Entered` / `Not Set in Resume` origin badges, `Yes`/`No`/`Force Manual Fill` controls, **Reset to Resume Defaults** via `POST /api/profile/reset-defaults`, and unified **Save All Profile Changes**; collapses automatically to one column on narrow viewports with strip restore controls; **Never Auto-Fill Topics** moved to **Settings -> Apply**).
- **Analytics**: View your cumulative **Pipeline Conversion Funnel** chart (raw counts only), **Latest Daily Digest** with the **Past Digests** date picker, **Fit Score Tiers**, and **Source & ATS Breakdown** (**Run Logs** moved to **Operations**).
- **Operations**: Streamlined ops center (no Dry Run toggle or duplicate stage launchers; **Initialize Workspace** in **Setup Health** alongside **Check Setup**; **Run Logs** moved from **Analytics**), **Live Task Monitor** with streaming stdout/stderr and **Session Action Logs** (**Clear** / **Stop**), **Database Backups & Restore** (`Backup DB`, restore/delete single snapshots, and **Delete All** via `DELETE /api/ops/backups`), and a 2-button red **Danger Zone** (**Reset All Pipeline Data** via `POST /api/ops/reset/pipeline-data` and **Reset Job History** via `POST /api/ops/reset/job-history`).
- **Settings** (opened via the header gear icon): Manage unified `user_data/config/settings.yaml` across 5 sub-tabs:
  - **Pipeline**: Aligned directly with the Quick Actions stages (**Find Jobs** caps & 14-day ingested-jobs cache, **Keyword Filter**, **AI Filter**, **Tailor** including multi-page resume toggle, **Apply** including **Never Auto-Fill Topics**, **Maintenance** lifecycle & retention).
  - **AI Settings**: **AI Configuration** (canonical single `llm.default_model` + `llm.cli_command` with no per-stage model keys on disk), **Answer Drafting** (**Auto-Draft Unmatched Questions (AI)** toggle synced to `answer_drafting.enabled`, word/similarity/em-dash controls), and collapsed **Advanced: AI Instructions** (`data/prompts/` overrides with token/cost warning banner and **Save** / **Reset to Default** controls).
  - **Browser**: **Preferred Browser** selector, **Help Fill Custom Company Sites** switch, locked safety indicators, browser/pacing settings, and error screenshots.
  - **Detection**: Unified pill tag editors for closed-job and knockout phrases.
  - **System**: Streamlined System/Workflow UI preserving hidden knobs on disk (**Dashboard Server** loopback host/port, **Pipeline Execution & Paths**, and **Windows Task Scheduler** controls: **Check Status**, **Enable Schedule**, **Disable Schedule**).

---

### 10. Clean Up & Back Up Data (`06_maintenance.bat`)

Checks open jobs for closed links (including Ashby board status and active-form checks), marks 30-day unanswered submissions as ghosted, prunes stored full posting text (`raw_text`) from `REJECTED_RULES` and `REJECTED_LLM` jobs to save disk space, refreshes `batch_summary.csv`, backs up your job database, and deletes expired error screenshots and old digests.

- Run all cleanup tasks:
  ```bat
  06_maintenance.bat
  ```
- Preview without changing anything:
  ```bat
  06_maintenance.bat --dry-run
  ```
- Run single tasks:
  - `06_maintenance.bat --check-links`
  - `06_maintenance.bat --mark-ghosted`
  - `06_maintenance.bat --backup`
  - `06_maintenance.bat --cleanup`
- **Dashboard**: Pick tasks and thresholds from the pop-out settings on the **Maintenance** split-button tile in **Quick Actions** (2-click confirm), and manage snapshots in **Operations -> Database Backups & Restore** (**Backup DB**, restore, delete single snapshots, or **Delete All** via `DELETE /api/ops/backups`).

---

### 11. Schedule Daily Runs (`scripts/setup_scheduler.bat`)

Creates or removes a daily Windows Task Scheduler job that runs `run_pipeline.bat` automatically (configured to run on battery and catch up automatically as soon as your PC wakes from sleep).

- Show the schedule commands (makes no changes):
  ```bat
  scripts/setup_scheduler.bat --print-command
  ```
- Turn on daily automatic runs:
  ```bat
  scripts/setup_scheduler.bat --install
  ```
- Set a custom 24-hour time when installing:
  ```bat
  scripts/setup_scheduler.bat --install --time 07:30
  ```
- Check current schedule status:
  ```bat
  scripts/setup_scheduler.bat --status
  ```
- Remove the daily schedule:
  ```bat
  scripts/setup_scheduler.bat --uninstall
  ```
- **Dashboard**: Manage the schedule in **Settings -> System -> Windows Task Scheduler** (**Check Status**, **Enable Schedule**, **Disable Schedule**).

---

### 12. Reset Pipeline Data (`reset_data.bat` & Dashboard Danger Zone)

The lock-checked, path-jailed reset engine in `resume_agent/ops/reset_data.py` supports CLI reset modes via `reset_data.bat` and the streamlined 2-button **Operations -> Danger Zone** in the Dashboard:
- **Reset All Pipeline Data** (`reset_data.bat` CLI or **Operations -> Danger Zone** -> `POST /api/ops/reset/pipeline-data`): deletes `data/jobs.db`, backups, digests, logs, error screenshots, lockfiles, `queue/`, `sandbox/`, `tailored_resumes/`, and stray root LaTeX build files while keeping pipeline source code, `user_data/` (`resume_bank/`, `jobs.txt`, `config/*.yaml`), and your Patchright `data/browser_profile/` login session intact by default.
- **Reset Job History** (**Operations -> Danger Zone** -> `POST /api/ops/reset/job-history`): clears job history and run records while preserving `user_data/`, `ats_boards`, and `answer_pool`.
- Additional API/CLI reset modes (`clear_pipeline_metadata`, `reset_all_including_user_data`, `reset_answer_pool`) remain available in `reset_data.py` / `/api/ops/reset/*`.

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
