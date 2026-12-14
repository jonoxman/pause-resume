# Qualitative Pipeline & Feature Review

## Architectural Overview Against the End-to-End Goal

The goal of this project is **end-to-end job search automation**: scrape job listings from viable public sources, filter accurately against the candidate's modular resume bank, tailor a verified resume per matching role without altering candidate prose, and assist with human-in-the-loop (HITL) application prefill.

In its current architecture, the repository delivers a cohesive, quota-conscious, security-hardened Windows 10/11 pipeline (`01_find_jobs -> 02_pre_filter -> 03_ai_filter -> 04_tailor -> lazy question harvesting & centralized Answer Pool -> 05_apply HITL browser prefill -> 06_maintenance & 00_launch_dashboard`).

**Genuine External Boundaries vs. Automated Coverage:**
- *Real external constraints preserved as human checkpoints:* (1) LinkedIn actively bans accounts for browser automation, so LinkedIn postings remain strictly manual-assist with automatic clipboard PDF path copy; (2) Cloudflare Turnstile, reCAPTCHA, hCaptcha, and email OTP gates are never solved or bypassed - detection immediately hands control to the human; and (3) legal/security-clearance attestations (`never_auto_fill`) and final **Submit** button clicks remain human-approved (`safety.never_auto_submit: true`, enforced in both config validation and live DOM checks).
- *End-to-end capabilities automated:* Native JSON/XML/RSS polling across 12 ATS platforms (Greenhouse global/EU, Lever global/EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday CXS, Pinpoint, Breezy HR, Personio, and Teamtailor) with bounded discovery caps (`discover_max_new_jobs`, `discover_max_runtime_sec`), a 14-day disk-backed ingested-jobs cache (`data/ingested_jobs_cache.json`), scaled bulk timeouts and bounded transient retries, free remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), decoupled pure-Python BM25 + skill-overlap prefiltering (`02_pre_filter.bat`) directly against `user_data/resume_bank/`, standalone batched AI fit filtering (`03_ai_filter.bat`, `gemini-4-hydrogen-low`), 3-job batched JSON-ID resume tailoring (`04_tailor.bat` + `build_resume.py` with `pdflatex -no-shell-escape`, optional multi-page support, and single-job `--job-id` / dashboard on-demand tailoring), lazy pre-apply ATS question harvesting into the centralized `answer_pool` (`Human`/`Auto` tags, opt-in `answer_drafting.enabled`), embedded ATS iframe delegation, multi-page wizard progression, structured Work/Education repeaters from `resume_bank/`, required-only cover letters, opt-in human-authenticated `workday`/`icims`/`taleo` prefill, `--parallel-tabs` batch staging, and a full responsive in-browser **Pause-Resume** command center (`00_launch_dashboard.bat`).

---

## Commentary by Feature (Mapped to `README.md` User Manual)

### 1. Initialize & Sync Workspace (`setup_init.bat`)

- **User Experience:** Deterministic onboarding via `setup_init.bat` (or the **Initialize** Quick Action tile): creates `user_data/`, `user_data/resume_bank/`, and `user_data/config/` (with unified `settings.yaml`), copies missing templates without overwriting existing edits, activates the `.githooks/pre-commit` PII scanner, imports single-column `.tex` resumes verbatim (including `%`-commented project pools) via `--import-resume` (with optional `--smart` structure pass), and inherits contact details, links, education, and skills from `user_data/resume_bank/` into `profile.yaml` and `filters.yaml` at runtime unless overridden. `setup_init.bat --check` (and **Operations -> Setup Health Check**) provides a read-only diagnostic of Python, MiKTeX, `agy`, Patchright, `resume_bank/`, and remaining `FILL_ME` placeholders.
- **Alignment with End-to-End Goal:** Strong alignment - users can import an existing `.tex` resume or edit modular YAML files directly in the Dashboard and keep `profile.yaml` and `filters.yaml` synchronized.

---

### 2. Full Daily Run (`run_pipeline.bat`)

- **User Experience:** Single-command daily orchestration (`run_pipeline.bat` or **Run Whole Pipeline** in Quick Actions) with automatic `%LOCALAPPDATA%\agy\bin` and MiKTeX fallback discovery, `--discover-only` / `--no-ai-filter` / `--no-tailor` / `--no-draft` flags, `--max-ai-filter` and `--max-tailor` caps, interrupted-timeout recovery, and same-day Markdown digest appending.
- **Usefulness & Limitations:** Right after tailoring finishes, `question_harvester.py` queries Greenhouse, Lever, and Ashby public APIs for custom form questions on `TAILORED` jobs so `answer_drafter.py` can match against `answer_pool` (and pre-write generic `Auto` answers when `answer_drafting.enabled` is turned on). Custom non-ATS career sites (`ats_type="custom"`) and dynamic Workday portals still defer question discovery until `05_apply.bat` opens the page.

---

### 3. Find Jobs (`01_find_jobs.bat`) & Manual Intake

- **User Experience:** Dependency-clean discovery (`pdflatex` is not required for discovery/dry-runs), with bounded discovery caps (`--max-new-jobs`, `--max-runtime-sec`) and a 14-day disk-backed ingested-jobs cache (`ingested_cache_ttl_days`) preventing redundant re-ingestion across runs. `filters.yaml` active-preset `preferred_companies` / `blocked_companies` act as the single source of truth across board polling, search harvesting, and rule prefiltering.
- **Filtering & Sources:** Native unauthenticated polling covers 12 ATS platforms with scaled bulk transfer timeouts (`>= 60s`), 2-retry exponential backoff on transient timeout/`429`/`5xx`, and `"; "` multi-location normalization, paired with public remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), concurrent `ThreadPoolExecutor` redirect resolution in JobSpy, optional `proxies` pass-through, per-site LinkedIn cooldown pacing with 429 circuit-breaker, `ddgs` fallback (`linkedin_search_fallback.py`) with company/role extraction, and a 14-day `failed_board_candidates` negative cache. Manual job URLs or `===JOB===`-separated descriptions can be added via **Jobs -> + Add Job**, **Sources -> Boards -> Manual Job Links (`jobs.txt`)**, or `python -m resume_agent.discovery.prep_queue`.

---

### 4. Pre-Filter (`02_pre_filter.bat`) & AI Fit Filter (`03_ai_filter.bat`)

- **User Experience:** Decoupling deterministic pre-filtering (`02_pre_filter.bat`) from LLM fit scoring (`03_ai_filter.bat`) gives users clear cost visibility and separate stage controls. `prefilter.py` enforces structured location/workplace rules, sponsorship/clearance and PhD knockouts, and pure-Python BM25 + skill-overlap scoring directly over `user_data/resume_bank/` (`PREFILTER_PASSED` / `REJECTED_RULES`). `fit_scorer.py` then evaluates `PREFILTER_PASSED` jobs in concurrent 10-job `gemini-4-hydrogen-low` batches (`ai_filter_max_jobs`), enforcing hard geo-residency checks and promoting strong matches to `AI_FILTER_PASSED` (`>= min_llm_fit_score`).

---

### 5. Tailor Resumes (`04_tailor.bat`)

- **User Experience:** Tailoring-only by default (with `--run-fit-prepass` opt-in), running unbuffered (`python -u`) with live progress/ETA, direct `stdin` prompt transport (`LLMClient`), configurable 3-job batched parallel JSON-ID selection (`run_agent.py`, `--batch-size 3`, `--workers N`, daily cap `max_tailor_per_run: 5`, `tailor_fallback_model` on invalid JSON), and on-demand single-job tailoring (`--job-id` or Dashboard **Generate**/**Regenerate**, bypassing `min_llm_fit_score` and guarding already-submitted jobs with confirmation). Enforces deterministic constraints (`pinned`, `required`, `exclusive_group`, `always_include`, `max_tier3_total`, `prefer_substantiated`, `generic_fill`), preserves YAML bullet order, and fits verified 1-page (or optional 2-5 page) PDFs via `build_resume.compile_tex_source`.
- **Factual Integrity:** Because LLM output is strictly constrained to selecting IDs from `user_data/resume_bank/`, bullet prose is never rewritten or hallucinated, eliminating legacy regex style-linter workarounds and per-job raw `.tex` sandboxes.

---

### 6. Pre-Write & Reuse Application Answers (Answer Pool & `05_apply.bat`)

- **User Experience:** Direct `stdin` prompt transport (`--input-format text`) in `LLMClient.complete` avoids Windows CLI length limits and temporary prompt file overhead. Custom application questions resolve through the centralized `answer_pool` (`Human` and `Auto` tags) via exact normalized lookup plus LLM semantic matching (`answer_matcher.py`). Auto-drafting of unmatched questions is strictly opt-in (`answer_drafting.enabled`, editable via the **Apply** Quick Action tile or **Settings -> AI Settings**), honoring `never_auto_fill` and question-type word budgets.
- **Browser Prefill (`05_apply.bat`):** Visible Patchright browser prefill with `[REVIEW]` markers on `Auto` answers, chunked `human_fill`, exact/scored dropdown matching (`field_mapper.match_option_index`), structured Work/Education repeaters sourced from `resume_bank/`, required-only cover letters, opt-in authenticated `workday`/`icims`/`taleo` support, and `--parallel-tabs N`. LinkedIn remains manual-assist with clipboard PDF copy, and final Submit is never clicked automatically.

---

### 7. Review & Track Dashboard (`00_launch_dashboard.bat`)

- **User Experience:** Localhost FastAPI command center (**Pause-Resume**, `http://127.0.0.1:8765`) opening on a customizable Markdown **Homepage** (`docs/dashboard_home.md`, reachable anytime via the top-left **Pause-Resume** brand button) with top summary KPI shortcuts (including **AI Filtered**, **Active Boards**, **Answer Pool**, and **Notifications**), Light/Dark & Refresh icon buttons, **8 Quick Actions tiles** (`Initialize -> Find Jobs -> Pre-Filter -> Filter -> Tailor -> Apply -> Maintenance -> Run Whole Pipeline`) featuring inline setting controls, 2-click (2-second) confirm and stop-interrupt, concurrent execution of non-conflicting tasks, green/yellow/red readiness colors (with red shake + prerequisite highlight), AI sparkle icons, and live eligible counts, a **2-line AI Quota bar** (`Weekly` / `5-Hour` health bars), a dedicated inline global confirmation bar below AI Quota (`#action-notice-bar`, zero floating popups), and 8 main tabs (`Jobs | Analytics | Q&A | Profile | Filters | Sources | Operations | Settings`):
  - **Jobs**: **+ Add Job** intake with preset selector, manual **Refilter**, **Export Spreadsheet**, **Convert pay to annual**, **Per Page** pagination, **Bulk Actions**, 5-location capped rows (`and another X`) with collapsible **Job Posting** viewer, split **Fit Assessment** (**Deterministic** & **AI** with individual recalculate buttons), **Notes & Follow-Up**, on-demand **Generate**/**Regenerate** PDF button, **Apply** launcher, active-preset **Prefer**/**Block**, and outcome/follow-up tracking.
  - **Analytics** & **Q&A**: Cumulative funnel chart, **Daily Pipeline Runs**, **Latest Daily Digest** with **Past Digests** picker, **Fit Score Tiers**, **Source & ATS Breakdown**, and centralized **Answer Pool** CRUD (`Human`/`Auto` filter and auto-promotion to `Human` on edit).
  - **Profile**: Modular visual editors for Resume Bank (`Header` with **Pinned Sections** and **Restore Defaults**, `Experience`, `Education`, `Publications`, `Skills`, `Projects`, `Template` with rich/raw LaTeX editor) paired with **Base Resume Preview** (`default`, `Unrestricted Preview`, **Preview** unsaved edits), cross-tab edit caching with unified **Save** (`PUT /api/resume-bank/all`), specific red subtab/field layout-overflow highlights, plus **App Profile** (`profile.yaml` inherited values & overrides). Saving Resume Bank changes raises a non-dismissible `profile_outdated` notification instead of auto-resetting existing jobs.
  - **Filters**, **Sources**, **Operations**, & **Settings**: Full visual config editors for `filters.yaml`, `sources.yaml` (5 sub-tabs including **Manual Job Links (`jobs.txt`)** and **Bulk Import Company Career Pages**), **Operations** (**Preview Only (Dry Run)**, **Live Task Monitor** with **Session Action Logs**, stage triggers, **Setup Health Check**, **Database Backups & Restore**, and 4-mode **Danger Zone** resets), and reorganized **Settings** (**Pipeline** aligned with Quick Actions, **AI Settings** with LLM config + Answer Drafting + custom prompts, **Browser**, **Detection**, and **System** with Dashboard Server, **Pipeline Execution & Paths**, and **Windows Task Scheduler**).
- **Security:** Enforces loopback-only binding, `Host` / `Origin` / `Sec-Fetch-Site` / `X-Resume-Agent-CSRF` guards, strict path jailing, locked safety invariants (`never_auto_submit: true`, `headless: false`, `block_linkedin_automation: true`), env-var-only API key names, and zero external CDN dependencies.

---

### 8. Maintenance (`06_maintenance.bat`), Scheduling (`scripts/setup_scheduler.bat`), & Reset (`reset_data.bat`)

- **Maintenance (`06_maintenance.bat`):** Checks open jobs for closed links (including Ashby board status and active `<form>` checks), marks 30-day unanswered submissions as `GHOSTED`, prunes stored `raw_text` on `REJECTED_RULES` and `REJECTED_LLM` jobs (`db.prune_rejected_raw_text()`) to conserve disk space, refreshes `batch_summary.csv` atomically, creates online SQLite backups in `data/backups/`, and prunes expired screenshots and digests.
- **Scheduler (`scripts/setup_scheduler.bat`):** Preview-first Task Scheduler wrapper (`--print-command`, `--install`, `--status`, `--uninstall`, `--time HH:MM`) targeting `run_pipeline.bat` and configuring `Set-ScheduledTask` with `-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries` so missed runs execute upon Windows laptop wake.
- **Reset (`reset_data.bat` & Dashboard Danger Zone):** Path-jailed, lock-checked 4-mode reset engine (`reset_pipeline_data`, `clear_pipeline_metadata`, `reset_all_including_user_data`, `reset_answer_pool`) preserving code and `data/browser_profile/` by default.
