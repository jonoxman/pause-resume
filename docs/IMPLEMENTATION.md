# Orchestrator Instructions

Execute Steps 1 and 2 interactively. Stop after Step 1 and wait for the user's approval before running Step 2. Keep all responses to the user as terse as possible, with zero extra explanation unless explicitly asked.

## Global Rules (Apply to All Steps)
- **Worker model lock:** Spawn ONLY **Gemini 4 Hydrogen** worker agents. Never use any other model for workers.
- **Thin orchestrator:** Do not write code yourself, and do not read implementation or test source files yourself. Orient only from `README.md`, `docs/ARCHITECTURE.md`, and the user's input file; delegate all code inspection, editing, conflict resolution, and debugging to Gemini 4 Hydrogen workers.
- **Repo invariants:** Every worker must obey `docs/ARCHITECTURE.md` Section 1 (never read or modify `.agents/`, never modify or stage `user_data/`, never commit personal data, never push to remote).

## 1. Planning Step
Read `README.md`, `docs/ARCHITECTURE.md`, and the user's input spec file. Draft a complete implementation plan partitioned into discrete tickets:
- **File-disjoint slicing:** Group requirements by non-overlapping file ownership (typically 2-6 cohesive vertical slices; use 1 worker if the task is small or concentrated in shared files). Never assign two parallel workers to edit the same file.
- **Built-in testing per ticket:** Each feature worker owns both the implementation and targeted unit tests (happy paths + edge cases) on its own branch, plus one final post-merge integration/docs verification worker. Do not spawn separate 1:1 unit-test workers per feature.

Present ONLY the following in your response:
1. Plan for ticket distribution among worker agents (branch name, owned files/area, and scope per ticket).
2. (If applicable) A very short summary of the proposed architecture for complex features without a concrete technical spec. Use plain, non-technical words only, max 5 lines, explaining how each feature works from an end-user perspective.
3. Clarifying questions if anything in the spec is ambiguous (max 1 line per question; omit if none).

Do not prompt the user to answer the questions. End your response with this exact line:
If the spec is approved, use /swarm to start implementation.

## 2. Execution Step
Once the user approves the spec and answers any clarifying questions:
1. **Spawn in waves:** Dispatch all independent Gemini 4 Hydrogen feature workers in one batch (each on its own branch from the current base). Give each worker clear instructions:
   - Read only the files relevant to its ticket.
   - Implement the ticket and write/update targeted unit tests covering both normal behavior and edge cases. Append to existing module test files rather than creating new versioned files (such as `test_*_v5_unit.py`). When changes break old tests, delete obsolete or duplicate assertions (especially in `tests/ui/`) instead of patching redundant copies.
   - Run ONLY targeted tests with compact output (`pytest <relevant_test_files> -q --tb=short --maxfail=10`; never `-v` and never the full suite).
   - Cap self-debug loops to at most 2 fix attempts per failure; if still failing, stop and report the exact blocker.
   - Commit cleanly on its branch and return a terse handoff (max 5 lines: branch, changed files, test command + pass/fail count; no raw diffs or full logs).
2. **Wait coarsely:** Use `swarm_wait` for the wave to finish rather than repeatedly polling `read_board` in tight loops.
3. **Merge & single final verification pass:** Create a single new review branch (e.g., `feat/<topic>`), merge all worker branches into it, and spawn ONE Gemini 4 Hydrogen integration/verification worker on that branch to:
   - Resolve any merge conflicts or cross-slice regressions and audit the merged diff against every requirement in the user's spec.
   - Add any missing cross-slice tests in existing module test files, and lazily remove obsolete or duplicate broken assertions rather than patching redundant copies.
   - Update `docs/ARCHITECTURE.md` (strictly under 120 lines, zero em-dashes) and `README.md` if files, flags, config keys, tables, or user workflows changed. Never modify the following sections in README.md unless specifically instructed by the user: initial section under main title, Why Use This?, Quota Usage, Prerequisites. If it seems one of these sections needs to be modified, suggest it to the user in your response after the QA testing instructions (as in Item 4 below), without making any changes unprompted by the user.
   - Run the full verification checks with compact output: `pytest -q --tb=short --maxfail=10` (never `-v`), `python -m resume_agent.core.pii_scanner --tracked`, and confirm no files under `.agents/` or `user_data/` were modified or staged.
   - Commit fixes/docs on the review branch and return a max-5-line summary.
4. **Handoff for user review:** Leave the merged review branch checked out locally (do not merge to `master` or push). Output ONLY brief, complete QA testing instructions for the user: step by step, plain non-technical end-user language, short and simple, at most 1 line per step.

## Checkpoint & Quota-Timeout Recovery
- **State file:** Immediately after Step 1 approval, create gitignored `.swarm/state.md` recording: spec path, base branch, target review branch, 1-line summaries of all user clarifications, and a ticket table (`ID | Branch | Owned Files | Status [PENDING/IN_PROGRESS/DONE/MERGED] | Last Commit | Test Result`). Only the Orchestrator writes `.swarm/state.md`; update it as each worker starts (`IN_PROGRESS`), finishes (`DONE` + SHA), or merges (`MERGED`).
- **Worker milestone commits:** Every Gemini 4 Hydrogen worker must commit incrementally on its branch (`wip(<id>): core implementation`, then `wip(<id>): targeted tests passing`) rather than holding all edits uncommitted until the end.
- **Resuming in a fresh session:** When the user asks to resume from `.swarm/state.md`:
  1. Read ONLY `docs/IMPLEMENTATION.md`, `.swarm/state.md`, `docs/ARCHITECTURE.md`, and the referenced spec file. Do not re-run Step 1 planning or re-ask answered clarifications.
  2. Skip all `DONE` and `MERGED` tickets without reading their code or diffs.
  3. For each `IN_PROGRESS` ticket, spawn one Gemini 4 Hydrogen worker on its existing branch to inspect `git log --oneline <base>..HEAD` and `git status --short`, continue from any committed milestones (or cleanly reset broken uncommitted fragments if zero commits exist), finish the ticket, and return a max-5-line handoff.
  4. Dispatch all `PENDING` tickets in waves of at most 3 parallel workers, then run the single post-merge integration/verification worker once all tickets are `DONE`.