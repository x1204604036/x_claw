# Acceptance, Budgets and Operations

> Execute inline with the executing-plans workflow; independent review before publishing.

Goal: verify task outcomes, provide live model regression cases, enforce persistent model budgets,
and make bounded concurrent serving and recovery operationally repeatable.

Architecture: deterministic acceptance contracts are checkpointed with each run. Every model request
reserves tokens/cost in SQLite before dispatch and settles from provider usage. A state-directory
process lock protects existing single-worker state; the web server admits bounded concurrent requests.

Constraints: preserve unrelated .gitignore/workspace changes; never claim mocked tests measure a real
model; no uncontrolled provider retries or silent budget resets on resume; no shared-state multi-worker
deployment until all file-backed subsystems support it.

- [x] Add acceptance contract, validator, durable result states and regression tests.
- [x] Add independent live dataset and explicitly triggered workflow with report artifacts.
- [x] Add atomic budget reservations, usage and finish reason reporting, persistent queries and tests.
- [x] Add admission limits, process lock, health/readiness, rotation, offline backup/restore and Docker runbook.
- [x] Full offline checks, connectivity probe and independent review.
- [ ] Merge main and push after final packaging verification.

Review focus: false completion, checkpointed acceptance on resume, budget races/missing usage,
cancelled HTTP accounting, overloading without losing cancel access, startup recovery with multiple
processes, backup path traversal and restoration of actual file artifacts.

Verification: Python 3.11 environment with UTF-8 mode, `python -m tests.run_all` exits 0 (all checks
passed). Includes five live dataset wiring checks using explicitly mocked transport, migration,
budget reservation races, cancellation, persisted acceptance and backup/restore tests.
`python -m evals run --gate evals/policies/offline.json --experiment-dir logs/acceptance-ops-final
--output logs/acceptance-ops-final.json` exits 0, 10/10 and gate PASS.

Limitations: real provider testing could not run (QWEN_API_KEY not configured; Ollama unavailable).
Docker CLI is not installed locally; container build is configured in CI, not claimed as locally
verified. Windows symlink creation and POSIX log-mode assertions require their appropriate platform.

Independent review findings fixed: overlapping restore destinations; external schema references;
cached-result revalidation; background learning budget attribution; live workflow provider pricing;
and private permissions after log rollover. Windows CRLF artifact acceptance is normalized while
hash evidence retains the exact bytes. Existing user .gitignore/workspace changes remain excluded.

Remote CI confirmed Linux 3.11/3.13 and Docker build. Windows runners could create symlinks, exposing
a previously skipped regression assertion that assumed POSIX symlink/parent traversal semantics.
The test now compares policy to the file tool's actual resolved destination and separately requires
denial for direct traversal into a protected symlink. Production path protections are unchanged.
