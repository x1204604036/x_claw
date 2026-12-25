# Durable Harness Implementation Plan

> Execute inline using the executing-plans workflow; verify before commit.

**Goal:** Connect CI gates and provide durable, controllable single-process runs.
**Architecture:** SQLite checkpoints retain exact execution inputs; a separate tool ledger records intent before dispatch and results before advancing the checkpoint. Resume never replays unknown effects. HTTP controls and the runs page expose cancellation, approvals and reconciliation.
**Tech Stack:** Python 3.11+, asyncio, SQLite, FastAPI, GitHub Actions.
**Spec:** User request to implement assessment items 1, 2 and 3.

## Constraints and review focus
- Preserve existing API behavior and unrelated worktree changes.
- Single process only; restart marks running executions unknown and runs interrupted.
- Checkpoints contain private input; expose only redacted ledger previews.
- Test cancellation during tools, restart between effect and checkpoint, approval binding, duplicate resume and cross-session controls.

## Tasks
- [x] Connect phase-two tests, commit a gate policy and add offline CI with artifacts.
- [x] Add checkpoint/ledger storage, runtime and agent integration; verify replay and restart behavior.
- [x] Add configurable tool/resource policies, cancel/resume/approve/reconcile APIs and controls on runs page.
- [x] Run complete checks and offline gate, review diff.
- [ ] Commit only task files and push feature branch.

## Decisions and verification ledger
- Existing `.gitignore` and `workspace/` changes belong to the user and are excluded.
- Use a feature branch; existing single-process deployment scope remains explicit.
- Default tool policy allows existing tools for compatibility; operators can select approval/deny per tool/resource.
- Verification: Python 3.11 project environment, PYTHONUTF8=1, `python -m tests.run_all` -> exit 0, all checks passed.
- Verification: `python -m evals run --gate evals/policies/offline.json --experiment-dir logs/harness-final-experiment --output logs/harness-final-evals.json` -> exit 0, 10/10, gate PASS.
- Windows symlink creation privilege is unavailable; those specific checks skip locally and run on Linux CI.
- Independent review found stateless policy bypass, path aliases, cancellation/commit races, resume setup cancellation and missing 202 UI handling. Fixed and pinned with regression checks.
- Phase-two test was previously disconnected and its default memory-extraction dataset case was missing; added that case and adjusted dataset assertions for the mixed targets.
