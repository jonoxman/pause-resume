# Qualitative Pipeline & Feature Review

## Architectural Overview Against the End-to-End Goal

The goal of this project is **end-to-end job search automation**: scrape job listings from viable public sources, filter accurately against the candidate's modular resume bank, tailor a verified 1-page resume per matching role without altering candidate prose, and assist with human-in-the-loop (HITL) application prefill.

In its current architecture, the repository delivers a cohesive, quota-conscious, security-hardened Windows 10/11 pipeline (`discover -> BM25/rule prefilter -> batched fit pre-pass -> JSON-ID selection & deterministic LaTeX compilation -> lazy question harvesting & batched answer drafting -> multi-step/iframe/parallel-tab HITL browser prefill -> local management dashboard`).

**Genuine External Boundaries vs. Automated Coverage:**
- *Real external constraints preserved as human checkpoints:* (1) LinkedIn actively bans accounts for browser automation, so LinkedIn postings remain strictly manual-assist with automatic clipboard PDF path copy; (2) Cloudflare Turnstile, reCAPTCHA, hCaptcha, and email OTP gates are never solved or bypassed—detection immediately hands control to the human; and (3) legal/security-clearance attestations (`never_auto_fill`) and final **Submit** button clicks remain human-approved (`safety.never_auto_submit: true`, enforced in both config validation and live DOM checks).
- *End-to-end capabilities automated:* Native JSON polling across 8 ATS platforms (including public Workday CXS feeds and EU Greenhouse), pure-Python BM25 + skill-overlap filtering directly against `user_data/resume_bank/`, sponsorship/clearance and PhD knockout screening, batched `gemini-4-hydrogen-low` fit scoring and deterministic-constraint JSON-ID resume tailoring (`run_agent.py` + `build_resume.py` with `pdflatex -no-shell-escape`), lazy pre-apply ATS question harvesting, batched custom answer drafting with `[REVIEW]` auto-fill, embedded ATS iframe delegation, multi-page wizard progression, structured Work/Education repeaters from `resume_bank/`, required-only cover letters, opt-in human-authenticated `workday`/`icims`/`taleo` prefill, `--parallel-tabs` batch staging, and a full in-browser Resume Bank editor with Base Resume Preview.

---

## Commentary by Feature (Mapped to `README.md` User Manual)

### 1. Initialize & Sync Workspace (`setup_init.bat`)

- **User Experience:** Deterministic onboarding via `setup_init.bat`: creates `user_data/`, `user_data/resume_bank/`, and `user_data/config/`, copies missing templates without overwriting existing edits, activates the `.githooks/pre-commit` PII scanner, imports single-column `.tex` resumes verbatim (including `%`-commented project pools) via `--import-resume` (with optional `--smart` structure pass), and syncs contact details, links, education, and skills from `user_data/resume_bank/` into `profile.yaml` and `filters.yaml`. `setup_init.bat --check` provides a read-only diagnostic of Python, MiKTeX, `agy`, Patchright, `resume_bank/`, and remaining `FILL_ME` placeholders.
- **Alignment with End-to-End Goal:** Strong alignment—users can import an existing `.tex` resume or edit modular YAML files directly in the Dashboard and keep `profile.yaml` and `filters.yaml` synchronized.

---

### 2. Full Daily Run (`run_daily.bat`)

- **User Experience:** Single-command daily orchestration (`run_daily.bat`) with automatic `%LOCALAPPDATA%\agy\bin` and MiKTeX fallback discovery, `--discover-only` / `--no-tailor` / `--no-draft` flags, interrupted-timeout recovery (`FAILED -> PREFILTER_PASSED`), and same-day Markdown digest appending.
- **Usefulness & Limitations:** Right after tailoring finishes, `question_harvester.py` queries Greenhouse, Lever, and Ashby public APIs for custom form questions on `TAILORED` jobs so `answer_drafter.py` pre-writes grounded answers during the unattended daily run. Custom non-ATS career sites (`ats_type="custom"`) and dynamic Workday portals still defer question discovery until `apply_batch.bat` opens the page (`auto_draft_on_apply`).

---

### 3. Find & Filter Jobs (`discover_and_prep.bat`)

- **User Experience:** Dependency-clean execution (`pdflatex` is not required for discovery/dry-runs), with SQLite `company_overrides` enforced consistently across board polling, search harvesting, and rule prefiltering.
- **Filtering & Sources:** Native unauthenticated JSON polling covers 8 ATS platforms paired with concurrent `ThreadPoolExecutor` redirect resolution in JobSpy, optional `proxies` pass-through, per-site LinkedIn cooldown pacing with 429 circuit-breaker, `ddgs` fallback (`linkedin_search_fallback.py`), and a 14-day `failed_board_candidates` negative cache. `prefilter.py` enforces structured location/workplace rules, sponsorship/clearance and PhD knockouts, and pure-Python BM25 + skill-overlap scoring directly over `user_data/resume_bank/`.

---

### 4. Add Jobs Manually (`prep_batch.bat`)

- **User Experience:** Paste URLs or `===JOB===`-separated descriptions into `user_data/jobs.txt` (`#` comments stripped) or ingest them directly via **+ Add Job URL / Text** in the Dashboard Jobs tab. Greenhouse, Lever, and Ashby URLs resolve via their structured JSON APIs even for client-side SPAs.

---

### 5. Tailor Resumes (`run_agent.bat`)

- **User Experience:** Runs unbuffered (`python -u`) with live progress/ETA, scoring queued jobs in concurrent 10-job batches (`fit_scorer.py`) and tailoring surviving jobs in parallel (`run_agent.py`, `--workers N`) using JSON-only ID selection (`experience_ids`, `education_ids`, `project_ids`, `bullet_ids`, `skill_ids`, `coursework_ids`) with deterministic constraint enforcement (`pinned`, `required`, `exclusive_group`, `always_include`, `max_tier3_total`, `prefer_substantiated`, `generic_fill`), deterministic LaTeX rendering preserving original YAML bullet order, and 1-page overflow trimming / underfill promotion via `build_resume.compile_tex_source`.
- **Factual Integrity:** Because LLM output is strictly constrained to selecting IDs from `user_data/resume_bank/`, bullet prose is never rewritten or hallucinated, eliminating legacy regex style-linter workarounds and per-job raw `.tex` sandboxes.

---

### 6. Pre-Write Application Answers (`draft_answers.bat`)

- **User Experience:** Isolated temporary-directory `prompt.txt` transport in `LLMClient.complete` avoids Windows CLI length limits. `draft_answers.py` lazily harvests questions from Greenhouse/Lever/Ashby, reuses `human`/`vault` answers (exact + fuzzy), and batches uncached questions per job (`O(1)` LLM calls) while enforcing `never_auto_fill` and question-type word budgets.

---

### 7. Fill & Review Applications (`apply_batch.bat`)

- **User Experience:** Visible Patchright browser prefill with `[REVIEW]` markers on `llm_draft` answers, chunked `human_fill`, exact/scored dropdown matching (`field_mapper.match_option_index`), structured Work/Education repeaters sourced from `user_data/resume_bank/`, required-only cover letters, opt-in authenticated `workday`/`icims`/`taleo` support, and `--parallel-tabs N`. LinkedIn remains manual-assist with clipboard PDF copy, and final Submit is never clicked automatically.

---

### 8. Review & Track Dashboard (`launch_dashboard.bat`)

- **User Experience:** Localhost FastAPI command center (`http://127.0.0.1:8765`) featuring system-default Light/Dark mode toggle, dismissible viewport-fixed notifications, **Jobs** review + intake + outcome tracking + **Launch HITL Apply**, **Analytics & Attention**, **Answer Vault**, **Boards & Runs**, **Operations**, and a full **Resume Bank** editor:
  - Modular visual editors for Header & Limits (`bank.yaml`), Experience (`experience.yaml` with distinct role/bullet contrast), Education (`education.yaml`), Skills (`skills.yaml` with tier & category color coding), Projects (`projects/*.yaml`), and `template.tex` / verbatim & smart `.tex` paste import.
  - **Base Resume Preview** docked cleanly alongside the editors with `Show all entries (ignore limits)`, **Preview Unsaved** across every section, multi-page counting, and cumulative fill-percentage reporting via `pdflatex -no-shell-escape`.
  - Saving or importing any Resume Bank change validates atomically against the full bank schema and automatically calls `db.reset_unsubmitted_jobs_for_reprocessing()` to reset unsubmitted/in-flight jobs back to `DISCOVERED` (and remove stale tailored artifacts/queue files) while preserving `SUBMITTED`, `SCREENING`, `INTERVIEWING`, `OFFER`, `REJECTED`, `GHOSTED`, and `CLOSED_OR_SKIPPED` records.
- **Security:** Enforces loopback-only binding, `Host` / `Origin` / `Sec-Fetch-Site` / `X-Resume-Agent-CSRF` guards, strict path jailing, and zero external CDN dependencies.

---

### 9. Clean Up & Back Up Data (`run_maintenance.bat`)

- **User Experience:** Checks open jobs for closed links (including Ashby board status and active `<form>` checks), marks 30-day unanswered submissions as `GHOSTED`, refreshes `batch_summary.csv` atomically, creates online SQLite backups in `data/backups/`, and prunes expired screenshots and digests.

---

### 10. Schedule Daily Runs (`setup_scheduler.bat`)

- **User Experience:** Preview-first Task Scheduler wrapper (`--print-command`, `--install`, `--status`, `--uninstall`, `--time HH:MM`) configuring `Set-ScheduledTask` with `-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries` so missed runs execute upon Windows laptop wake.

---

### 11. Reset Pipeline Data (`reset_data.bat`)

- **User Experience:** Path-jailed, lock-checked reset (`--dry-run`, `--yes`, `--include-browser-profile`) wiping `data/jobs.db`, backups, digests, logs, screenshots, `queue/`, `sandbox/`, `tailored_resumes/`, and stray root LaTeX files while keeping code, `user_data/`, and `data/browser_profile/` intact by default.
