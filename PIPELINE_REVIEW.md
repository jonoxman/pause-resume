# Qualitative Pipeline & Feature Review

## Architectural Overview Against the End-to-End Goal

The stated goal of this project is **end-to-end job search automation**: scrape job listings from every viable source, filter accurately against the candidate's base resume, tailor a 1-page resume per matching role, and agentically fill out application forms wherever safely possible.

Evaluated against that goal in its current post-remediation state, the repository delivers a cohesive, quota-conscious, security-hardened Windows 10/11 pipeline (`discover -> BM25/rule prefilter -> batched fit pre-pass -> isolated sandboxed LaTeX tailoring -> lazy question harvesting & batched answer drafting -> multi-step/iframe/parallel-tab HITL browser prefill -> active local dashboard`). All major pipeline handoff breaks, PII hygiene gaps, dropdown corruption bugs, and quadratic LLM quota sinks have been resolved.

**Genuine External Boundaries vs. Automated Coverage:**
- *Real external constraints preserved as human checkpoints:* (1) LinkedIn actively bans accounts for browser automation, so LinkedIn postings remain strictly manual-assist with automatic clipboard PDF path copy; (2) Cloudflare Turnstile, reCAPTCHA, hCaptcha, and email OTP gates are never solved or bypassed—detection immediately hands control to the human; and (3) legal/security-clearance attestations (`never_auto_fill`) and final **Submit** button clicks remain human-approved (`safety.never_auto_submit: true`, enforced in both config validation and live DOM checks).
- *End-to-end capabilities now automated:* Native JSON polling across 8 ATS platforms (including public Workday CXS feeds and EU Greenhouse), pure-Python BM25 + skill-overlap filtering and ranking directly from `user_data/base_resume.tex`, sponsorship/clearance and PhD knockout screening, two-stage `gemini-4-hydrogen-low` fit scoring and isolated per-job LaTeX tailoring with deterministic anti-cliché linting, lazy pre-apply ATS question harvesting, batched custom answer drafting with `[REVIEW]` auto-fill, embedded ATS iframe delegation, multi-page wizard progression, structured Work/Education repeaters, required-only cover letters, opt-in human-authenticated `workday`/`icims`/`taleo` prefill, and `--parallel-tabs` batch staging.

---

## Commentary by Feature (Mapped to `README.md` User Manual)

### 1. Initialize & Sync Workspace (`setup_init.bat`)

- **User Experience:** Low-friction, deterministic onboarding. Running `setup_init.bat` creates `user_data/` and `user_data/config/`, copies missing templates without overwriting existing edits, activates the `.githooks/pre-commit` PII scanner, and parses `user_data/base_resume.tex` (zero LLM tokens) to populate contact details, links, education, and skill keywords across `profile.yaml` and `filters.yaml`. `setup_init.bat --check` gives a clear read-only diagnostic of Python, MiKTeX, `agy`, Patchright, and any remaining `FILL_ME` placeholders, and double-clicking `.bat` files in Windows Explorer now pauses cleanly instead of flashing shut.
- **Usefulness & Limitations:** Eliminates resume-to-YAML drift for standard LaTeX headers and `\header{Skills}` / `\header{Education}` blocks, while `templates/config/profile.example.yaml` now leaves `"visa"` and `"sponsorship"` out of `never_auto_fill` so configured `work_authorization` rules work immediately out of the box. Highly non-standard custom LaTeX templates without recognizable section headers still require a quick manual review of `profile.yaml` and `filters.yaml`, and target company boards/queries in `sources.yaml` still benefit from user customization for niche industries.
- **Alignment with End-to-End Goal:** Strong alignment—users can drop in `user_data/base_resume.tex`, run `setup_init.bat`, set work-authorization booleans once, and immediately launch the pipeline without hand-maintaining 7 separate files.

---

### 2. Full Daily Run (`run_daily.bat`)

- **User Experience:** True single-command daily orchestration (`run_daily.bat`) with automatic `%LOCALAPPDATA%\agy\bin` and MiKTeX fallback discovery, `--discover-only` / `--no-tailor` queue synchronization, interrupted-timeout recovery (`FAILED -> PREFILTER_PASSED`), and non-destructive same-day Markdown digest appending (`---`).
- **Usefulness & Limitations:** Step 4 is now genuinely end-to-end: right after Step 3 finishes tailoring new resumes, `question_harvester.py` lazily queries Greenhouse, Lever, and Ashby public APIs for custom form questions on `TAILORED` jobs so `answer_drafter.py` pre-writes grounded answers during the unattended daily run. Custom non-ATS career sites (`ats_type="custom"`) and Workday portals whose custom questions only exist behind dynamic client-side wizards still defer question discovery until `apply_batch.bat` opens the page (where `auto_draft_on_apply` handles them live).
- **Alignment with End-to-End Goal:** Very high alignment—everything that can safely run unattended (backup, multi-source scrape, resume-grounded filter/rank, stale-link pruning, 1-page resume tailoring, and ATS question harvesting + answer pre-drafting) completes before the user sits down to review browser tabs.

---

### 3. Find & Filter Jobs (`discover_and_prep.bat`)

- **User Experience:** Fast, dependency-clean execution (`pdflatex` is no longer required just to discover or dry-run jobs), with SQLite `company_overrides` enforced consistently across board polling, search harvesting, and rule prefiltering.
- **Usefulness & Limitations:**
  - **Source breadth:** Native unauthenticated JSON polling now spans **8 ATS platforms**—Greenhouse (global & EU), Lever (global & EU), Ashby, SmartRecruiters, Workable, Recruitee, Rippling, and Workday public CXS feeds (`{tenant}|{instance}|{site}`)—paired with concurrent `ThreadPoolExecutor` redirect resolution in multi-site JobSpy (`indeed`, `google`, `zip_recruiter`, `glassdoor`, `linkedin`), synthesized LinkedIn fallback descriptions when `linkedin_fetch_description: false`, and a 14-day `failed_board_candidates` negative cache. Upstream LinkedIn `HTTP 429` rate-limiting is now mitigated via optional `proxies` pass-through, per-site LinkedIn cooldown pacing with automatic 429 log suppression and circuit-breaker, and `ddgs` search-engine fallback (`linkedin_search_fallback.py`); smaller startup boards (e.g., Dover, Pinpoint, Wellfound, BambooHR) still rely on aggregator search discovery rather than dedicated JSON pollers.
  - **Filtering precision:** `prefilter.py` now scopes `allowed_locations` strictly to structured `location`/`workplace_type` metadata when present, rejects geo-qualified remote titles (`"Remote - Indonesia"`, `"Remote (Brazil)"`, `"Remote, EMEA"`) and explicit body-text residency-lock clauses outside `allowed_locations`/`authorized_countries` (or matching `disallowed_locations`) without false positives on global office mentions, restricts `preferred_companies` matching to actual company headers, blocks sponsorship/clearance and PhD-only knockouts up front, and scores/ranks every candidate posting via pure-Python BM25 + normalized skill overlap against `user_data/base_resume.tex` (including `%`-commented swap projects). Live unbuffered (`python -u`) ASCII-safe progress and rolling-ETA output now streams across ATS polling, JobSpy queries, redirect resolution, board harvesting, and prefiltering. Because BM25 is lexical rather than embedding-based, unusual domain synonyms not listed in `base_resume.tex` or `filters.yaml` can occasionally score lower than exact terminology matches, though zero external ML dependencies keeps cold-start latency near zero.
- **Alignment with End-to-End Goal:** Directly fulfills both **"scrape from every viable public source"** and **"filter precisely based on the base resume"** prior to spending any LLM quota.

---

### 4. Add Jobs Manually (`prep_batch.bat`)

- **User Experience:** Users can either paste URLs / descriptions into `user_data/jobs.txt` (`#` comments are cleanly stripped before ingestion) or skip text files altogether via the **+ Add Job URL / Text** panel in the Dashboard Jobs tab.
- **Usefulness & Limitations:** Greenhouse, Lever, and Ashby URLs pasted into `jobs.txt` or the Dashboard now resolve directly through their structured JSON board APIs—populating `company`, `role`, `job_id`, `location`, and full description text even on client-side React SPAs like `jobs.ashbyhq.com`—while HTML career pages preserve `<header>` role headings and `<title>` metadata. Arbitrary third-party single-page-app career sites not backed by a supported JSON API still rely on static `curl_cffi` HTML fetches unless pasted as raw job text.
- **Alignment with End-to-End Goal:** Clean, reliable manual intake path complementing automated discovery.

---

### 5. Tailor Resumes (`run_agent.bat`)

- **User Experience:** Smooth, parallelized, and transparent. `run_agent.bat` runs unbuffered (`python -u`) with live progress/ETA, executing surviving jobs in parallel isolated per-job `sandbox/job_<id>/` directories (`--workers N`, default `tailor_max_workers: 3`) with captured worker summaries, HTTP 429 cooldown/backoff, `BEGIN IMMEDIATE` SQLite concurrency hardening, atomic `batch_summary.csv` updates, `_DB{db_id}` stem disambiguation, and immediate cleanup of LaTeX auxiliary files.
- **Usefulness & Limitations:**
  - **Quota Economics & Throughput:** Decoupling concurrent 10-job `gemini-4-hydrogen-low` JSON fit scoring with smart JD boilerplate trimming (`fit_scorer.py`, `fit_batch_size: 10`, `fit_max_workers: 2`) from parallel isolated 1-job `gemini-4-hydrogen-low` LaTeX tailoring—while enforcing hard `<= 2` geo-residency capping in both `fit_scorer.py` and `--skip-fit-prepass` (`docs/AGENT_PROMPT.md`), skipping redundant second `pdflatex` passes when cross-references are absent, and reserving `gemini-4-hydrogen-medium` strictly for 1-turn `LATEX_ERROR` / `OVERFLOW` / `STYLE_ERROR` retries—cuts batch wall-clock time sharply without raising model tiers.
  - **Factual Integrity & Anti-LLM Screening Resilience:** Removing the contradictory ungrounded-skill rule from `docs/AGENT_PROMPT.md` restores strict grounding in `base_resume.tex`. Dynamic section/project count preservation supports custom LaTeX layouts, while combining prompt-level clause-order variation with `build_resume.lint_resume_style` ( deterministically blocking 24 common AI cliché terms and duplicate leading verbs within any `itemize` block via `STYLE_ERROR`) produces crisp, authentic engineering bullets unlikely to trip lexical or structural AI-screening heuristics.
- **Alignment with End-to-End Goal:** High-trust, low-quota, 1-page PDF tailoring grounded strictly in candidate truth.

---

### 6. Pre-Write Application Answers (`draft_answers.bat`)

- **User Experience:** Clear CLI controls (`--dry-run`, `--job-id`, `--force`, `--no-harvest-questions`) backed by isolated temporary-directory `prompt.txt` transport in `LLMClient.complete` so large resume+JD prompts never hit Windows CLI length limits.
- **Usefulness & Limitations:**
  - **End-to-End Handoff & Quota Efficiency:** `draft_answers.py` lazily harvests custom questions from Greenhouse/Lever/Ashby APIs, preserves existing `human`/`vault`/`llm_draft` answers unless `--force` is requested, includes `source='vault'` in fuzzy reuse, and batches 2+ uncached questions per job into a single JSON prompt (`O(1)` LLM calls per job).
  - **Answer Naturalness & Anti-LLM Screening:** `_classify_question_budget` calibrates length by question category (`<= 25` words for factual/logistics, `<= 95` words for technical project prompts without preamble, `<= 75` words for motivation prompts without generic flattery), backed by a deterministic cliché/budget check with a 1-turn corrective retry. On motivation questions (`"Why Company X?"`) where the scraped job description contains minimal company context, answers remain concise and grounded in role requirements rather than fabricating external company news—occasionally benefiting from a human adding one personal sentence during `[REVIEW]`.
- **Alignment with End-to-End Goal:** Seamlessly bridges tailored resumes and form prefill with minimal token spend and authentic tone.

---

### 7. Fill & Review Applications (`apply_batch.bat`)

- **User Experience:** High-speed, transparent HITL review. Pre-drafted `llm_draft` answers and live `auto_draft_on_apply` answers populate automatically into forms and appear flagged with `[REVIEW]` in the terminal card; chunked `human_fill` types long textareas in ~1.5–2.5 seconds instead of 45+ seconds; `field_mapper.match_option_index` eliminates substring dropdown misfills (`"ON"` vs `"Arizona"`, `"Male"` vs `"Female"`, `"No"` vs `"Prefer not to answer"`); and `--parallel-tabs N` pre-fills up to `N` tabs before stepping through `[s/c/d/r/x/f/q]` tab-by-tab.
- **Usefulness & Limitations:** Broad real-world coverage across hosted Greenhouse/Lever/Ashby, custom-domain career pages with embedded ATS `<iframe>` forms, SmartRecruiters, multi-step `"Next / Continue"` wizards (`max_wizard_steps: 5`), structured Work/Education repeaters, required-only grounded cover letters (`cover_letter.py`), and opt-in human-authenticated `workday`/`icims`/`taleo` sessions (`allow_authenticated_portals: true` with interactive sign-in pause in persistent `data/browser_profile`). Remaining practical limits are inherent to hostile third-party DOMs: heavily bespoke Shadow-DOM widgets, custom canvas/drag-and-drop assessments, or mid-wizard CAPTCHA/OTP challenges still pause cleanly for human completion before final Submit.
- **Alignment with End-to-End Goal:** Pushes automated form completion right up to the legal/platform safety boundary, reducing human effort to quick `[REVIEW]` inspection and clicking Submit.

---

### 8. Review & Track Dashboard (`launch_dashboard.bat`)

- **User Experience:** Upgrades the local web UI (`http://127.0.0.1:8765`) from a passive viewer into an active command center: **+ Add Job URL / Text** ingests postings directly in the browser, **Run Daily Pipeline** and **Run Maintenance** launch operations from the **Operations** tab, manual board toggles persist across runs (`ats_boards.user_disabled`), Answer Vault entries are deduplicated, unanswered KPIs reflect only open actionable jobs, empty/sentinel answer edits are rejected (`HTTP 422`), and `launch_dashboard.bat --check` never mutates disk.
- **Usefulness & Limitations:** Localhost `Host`, `Origin`, `Sec-Fetch-Site`, and `X-Resume-Agent-CSRF` protections close DNS-rebinding and cross-tab CSRF vectors on process-spawning endpoints while keeping zero external CDN dependencies. Editing YAML filter thresholds or search queries still happens in `user_data/config/*.yaml` rather than a full in-browser YAML editor, which keeps runtime config immutable and predictable.
- **Alignment with End-to-End Goal:** Strong operational hub for daily triage, launching parallel/single HITL apply sessions, and tracking post-submission outcomes.

---

### 9. Clean Up & Back Up Data (`run_maintenance.bat`)

- **User Experience:** Reliable one-command hygiene (`run_maintenance.bat` or triggered from the Dashboard Operations tab) that now resolves default config paths cleanly and refreshes `batch_summary.csv` (with UTF-8 BOM and formula-injection protection) whenever jobs are closed or ghosted. Direct CLI output still prints structured JSON metrics rather than a prose table, though Dashboard and `run_daily.bat` wrap those counts cleanly.
- **Usefulness & Limitations:** Stale-link detection now queries Ashby's board API once per slug to catch closed SPA postings accurately and checks for active `<form>` inputs before acting on closed-phrase substrings—preventing active postings with rolling-review disclaimers from being falsely closed.
- **Alignment with End-to-End Goal:** Keeps the candidate's queue and analytics accurate without false closures or wasted tailoring runs.

---

### 10. Schedule Daily Runs (`setup_scheduler.bat`)

- **User Experience:** Safe preview-first CLI (`--print-command` default, `--install` to activate) that clearly displays both the `schtasks.exe` creation command and PowerShell task settings.
- **Usefulness & Limitations:** `--install` now configures `Set-ScheduledTask` with `-StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries`, ensuring missed morning runs execute automatically as soon as a sleeping Windows laptop wakes up on battery or AC power. (Because Windows restricts hardware S0/S3 sleep-timer wake without elevated power-policy privileges, the machine still runs upon wake/lid-open rather than waking a closed laptop in a backpack—which is the safer behavior for laptops.)
- **Alignment with End-to-End Goal:** Reliable hands-off daily automation for real-world Windows 10/11 laptop workflows.

---

### 11. Reset Pipeline Data (`reset_data.bat`)

- **User Experience:** Safe, explicit confirmation-gated reset (`reset_data.bat` with `--dry-run` preview and `Type RESET` confirmation unless `--yes` is passed) that wipes `data/jobs.db`, backups, digests, logs, screenshots, `queue/`, `sandbox/`, `tailored_resumes/`, and root LaTeX build artifacts in one command.
- **Usefulness & Limitations:** Path-jailing checks in `resume_agent/ops/reset_data.py` ensure custom YAML directory overrides can never delete pipeline code or `user_data/`, active `PipelineLock` PIDs block concurrent resets, and `data/browser_profile/` stays preserved unless `--include-browser-profile` is explicitly requested. If the local dashboard server or another process holds an open handle to `jobs.db` on Windows, it must be closed first before resetting.
- **Alignment with End-to-End Goal:** Gives users a clean, zero-risk factory-data reset when restarting a job search or testing fresh filter profiles without losing manual configuration or resume edits.
