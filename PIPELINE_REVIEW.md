# Qualitative Pipeline & Feature Review

## Architectural Overview Against the End-to-End Goal

The goal of this project is **end-to-end job search automation**: scrape job listings from viable public sources, filter accurately against the candidate's modular resume bank, tailor a verified 1-page resume per matching role without altering candidate prose, and assist with human-in-the-loop (HITL) application prefill.

In its current architecture, the repository delivers a cohesive, quota-conscious, security-hardened Windows 10/11 pipeline (`discover -> BM25/rule prefilter -> batched fit pre-pass -> JSON-ID selection & deterministic LaTeX compilation -> lazy question harvesting & batched answer drafting -> multi-step/iframe/parallel-tab HITL browser prefill -> local management dashboard`).

**Genuine External Boundaries vs. Automated Coverage:**
- *Real external constraints preserved as human checkpoints:* (1) LinkedIn actively bans accounts for browser automation, so LinkedIn postings remain strictly manual-assist with automatic clipboard PDF path copy; (2) Cloudflare Turnstile, reCAPTCHA, hCaptcha, and email OTP gates are never solved or bypassed—detection immediately hands control to the human; and (3) legal/security-clearance attestations (`never_auto_fill`) and final **Submit** button clicks remain human-approved (`safety.never_auto_submit: true`, enforced in both config validation and live DOM checks).
- *End-to-end capabilities automated:* Native JSON/XML/RSS polling across 12 ATS platforms (Greenhouse global/EU, Lever global/EU, Ashby, SmartRecruiters, Workable, Recruitee, Rippling, Workday CXS, Pinpoint, Breezy HR, Personio, and Teamtailor) with scaled bulk timeouts and bounded transient retries, free remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), pure-Python BM25 + skill-overlap filtering directly against `user_data/resume_bank/`, sponsorship/clearance and PhD knockout screening, batched `gemini-4-hydrogen-low` fit scoring and 3-job batched JSON-ID resume tailoring (`run_agent.py` + `build_resume.py` with `pdflatex -no-shell-escape`, plus single-job `--job-id` / dashboard on-demand tailoring), lazy pre-apply ATS question harvesting, batched custom answer drafting with `[REVIEW]` auto-fill, embedded ATS iframe delegation, multi-page wizard progression, structured Work/Education repeaters from `resume_bank/`, required-only cover letters, opt-in human-authenticated `workday`/`icims`/`taleo` prefill, `--parallel-tabs` batch staging, and a full responsive in-browser **Pause-Resume** command center with visual editors for Resume Bank, Profile, Filters, Sources, and unified Settings.

---

## Commentary by Feature (Mapped to `README.md` User Manual)

### 1. Initialize & Sync Workspace (`setup_init.bat`)

- **User Experience:** Deterministic onboarding via `setup_init.bat`: creates `user_data/`, `user_data/resume_bank/`, and `user_data/config/` (with unified `settings.yaml`), copies missing templates without overwriting existing edits, activates the `.githooks/pre-commit` PII scanner, imports single-column `.tex` resumes verbatim (including `%`-commented project pools) via `--import-resume` (with optional `--smart` structure pass), and inherits contact details, links, education, and skills from `user_data/resume_bank/` into `profile.yaml` and `filters.yaml` at runtime unless overridden. `setup_init.bat --check` provides a read-only diagnostic of Python, MiKTeX, `agy`, Patchright, `resume_bank/`, and remaining `FILL_ME` placeholders (skipping disabled sections in `sources.yaml`).
- **Alignment with End-to-End Goal:** Strong alignment—users can import an existing `.tex` resume or edit modular YAML files directly in the Dashboard and keep `profile.yaml` and `filters.yaml` synchronized.

---

### 2. Full Daily Run (`run_daily.bat`)

- **User Experience:** Single-command daily orchestration (`run_daily.bat`) with automatic `%LOCALAPPDATA%\agy\bin` and MiKTeX fallback discovery, `--discover-only` / `--no-tailor` / `--no-draft` flags, interrupted-timeout recovery (`FAILED -> PREFILTER_PASSED`), and same-day Markdown digest appending.
- **Usefulness & Limitations:** Right after tailoring finishes, `question_harvester.py` queries Greenhouse, Lever, and Ashby public APIs for custom form questions on `TAILORED` jobs so `answer_drafter.py` pre-writes grounded answers during the unattended daily run. Custom non-ATS career sites (`ats_type="custom"`) and dynamic Workday portals still defer question discovery until `apply_batch.bat` opens the page (`auto_draft_on_apply`).

---

### 3. Find & Filter Jobs (`discover_and_prep.bat`)

- **User Experience:** Dependency-clean execution (`pdflatex` is not required for discovery/dry-runs), with `filters.yaml` active-preset `preferred_companies` / `blocked_companies` acting as the single source of truth across board polling, search harvesting, and rule prefiltering.
- **Filtering & Sources:** Native unauthenticated polling covers 12 ATS platforms with scaled bulk transfer timeouts (`>= 60s`), 2-retry exponential backoff on transient timeout/`429`/`5xx`, and `"; "` multi-location normalization, paired with public remote JSON feeds (Himalayas, Remotive, Jobicy), optional env-var API aggregators (Adzuna, JSearch), concurrent `ThreadPoolExecutor` redirect resolution in JobSpy, optional `proxies` pass-through, per-site LinkedIn cooldown pacing with 429 circuit-breaker, `ddgs` fallback (`linkedin_search_fallback.py`) with company/role extraction and `"Unknown"` backfill on re-discovery, and a 14-day `failed_board_candidates` negative cache. `prefilter.py` enforces structured location/workplace rules, sponsorship/clearance and PhD knockouts, and pure-Python BM25 + skill-overlap scoring directly over `user_data/resume_bank/`.

---

### 4. Add Jobs Manually (`prep_batch.bat`)

- **User Experience:** Paste URLs or `===JOB===`-separated descriptions into `user_data/jobs.txt` (`#` comments stripped) or ingest them directly via **+ Add Job** (with a **Filter Preset** dropdown) in the Dashboard Jobs tab. Greenhouse, Lever, and Ashby URLs resolve via their structured JSON APIs even for client-side SPAs.

---

### 5. Tailor Resumes (`run_agent.bat`)

- **User Experience:** Runs unbuffered (`python -u`) with live progress/ETA, direct `stdin` prompt transport (`LLMClient`), concurrent 10-job fit-scoring batches (`fit_scorer.py`), configurable 3-job batched parallel JSON-ID selection (`run_agent.py`, `--batch-size 3`, `--workers N`, daily cap `max_tailor_per_run: 5`), and on-demand single-job tailoring (`--job-id` or Dashboard **Generate**/**Regenerate**, bypassing `min_llm_fit_score` and guarding already-submitted jobs with confirmation). Enforces deterministic constraints (`pinned`, `required`, `exclusive_group`, `always_include`, `max_tier3_total`, `prefer_substantiated`, `generic_fill`), preserves YAML bullet order, and fits verified 1-page PDFs via `build_resume.compile_tex_source`.
- **Factual Integrity:** Because LLM output is strictly constrained to selecting IDs from `user_data/resume_bank/`, bullet prose is never rewritten or hallucinated, eliminating legacy regex style-linter workarounds and per-job raw `.tex` sandboxes.

---

### 6. Pre-Write Application Answers (`draft_answers.bat`)

- **User Experience:** Direct `stdin` prompt transport (`--input-format text`) in `LLMClient.complete` avoids Windows CLI length limits and temporary prompt file overhead. `draft_answers.py` lazily harvests questions from Greenhouse/Lever/Ashby, reuses `human`/`vault` answers (exact + fuzzy), and batches uncached questions per job (`O(1)` LLM calls) while enforcing `never_auto_fill` and question-type word budgets.

---

### 7. Fill & Review Applications (`apply_batch.bat`)

- **User Experience:** Visible Patchright browser prefill with `[REVIEW]` markers on `llm_draft` answers, chunked `human_fill`, exact/scored dropdown matching (`field_mapper.match_option_index`), structured Work/Education repeaters sourced from `user_data/resume_bank/`, required-only cover letters, opt-in authenticated `workday`/`icims`/`taleo` support, and `--parallel-tabs N`. LinkedIn remains manual-assist with clipboard PDF copy, and final Submit is never clicked automatically.

---

### 8. Review & Track Dashboard (`launch_dashboard.bat`)

- **User Experience:** Localhost FastAPI command center (**Pause-Resume**, `http://127.0.0.1:8765`) opening on a customizable Markdown **Homepage** (`docs/dashboard_home.md`, reachable anytime via the top-left **Pause-Resume** brand button) with top summary KPI shortcuts, Light/Dark & Refresh icon buttons, progressive single-row **More** overflow controls across all screen widths, bounded scrollable list boxes with sticky headers + **↑ Top**, collapsible cards, and 7 tabs (`Jobs | Analytics | Q&A | Profile | Filters | Sources | Settings`):
  - **Jobs**: **+ Add Job** intake with preset selector, manual **Refilter**, 5-location capped rows (`and another X`) with full locations and default-collapsed **Job Posting** viewer on the detail pane, on-demand **Generate**/**Regenerate** PDF button, **Apply** launcher, active-preset **Prefer**/**Block**, custom answer editing, and outcome/follow-up tracking.
  - **Analytics** & **Q&A**: Cumulative funnel chart, **Fit Score Tiers**, **Source & ATS Breakdown**, and deduplicated Answer Vault CRUD.
  - **Profile**: Modular visual editors for Resume Bank (`Header`, `Experience`, `Education`, `Skills`, `Projects`, `Template`) paired with **Base Resume Preview** (`default`, `Show all entries`, **Preview** unsaved edits), plus **App Profile** editor for `profile.yaml` showing `Pulled from Resume` inherited values and optional overrides. Saving Resume Bank changes atomically validates and resets unsubmitted jobs via `db.reset_unsubmitted_jobs_for_reprocessing()` while preserving submitted/interviewing/rejected/ghosted/closed records.
  - **Filters**, **Sources**, & **Settings**: Full visual config editors for `filters.yaml` (presets + resume skill fallback preview), `sources.yaml` (inline top-row **Add** board with `Pinned` dropdown, Block/Unblock/Remove, structured Adzuna/JSearch/JobSpy query cards, Discovery settings, and **Runs**), and unified `settings.yaml` (Operations triggers/runs/digest, AI & Pipeline batching/caps, Browser & Assist with locked safety indicators, unified Detection pill tag box, and System/Lifecycle/Scheduler settings).
- **Security:** Enforces loopback-only binding, `Host` / `Origin` / `Sec-Fetch-Site` / `X-Resume-Agent-CSRF` guards, strict path jailing, locked safety invariants (`never_auto_submit: true`, `headless: false`, `block_linkedin_automation: true`), env-var-only API key names, and zero external CDN dependencies.

---

### 9. Clean Up & Back Up Data (`run_maintenance.bat`)

- **User Experience:** Checks open jobs for closed links (including Ashby board status and active `<form>` checks), marks 30-day unanswered submissions as `GHOSTED`, manually prunes stored `raw_text` on `REJECTED_RULES` and `REJECTED_LLM` jobs (`db.prune_rejected_raw_text()`) to conserve disk space, refreshes `batch_summary.csv` atomically, creates online SQLite backups in `data/backups/`, and prunes expired screenshots and digests.

---

### 10. Schedule Daily Runs (`setup_scheduler.bat`)

- **User Experience:** Preview-first Task Scheduler wrapper (`--print-command`, `--install`, `--status`, `--uninstall`, `--time HH:MM`) configuring `Set-ScheduledTask` with `-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries` so missed runs execute upon Windows laptop wake.

---

### 11. Reset Pipeline Data (`reset_data.bat`)

- **User Experience:** Path-jailed, lock-checked reset (`--dry-run`, `--yes`, `--include-browser-profile`) wiping `data/jobs.db`, backups, digests, logs, screenshots, `queue/`, `sandbox/`, `tailored_resumes/`, and stray root LaTeX files while keeping code, `user_data/`, and `data/browser_profile/` intact by default.
