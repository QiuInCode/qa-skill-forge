# Stage Guide: Emit, Eval, Bindings Verify, H2, and Install

## S5 Emit & Slot Merging
- Run `qsf emit` to render `.qsf/skill-staging/<skill-name>/`, copy `qsf_rt.py`, and compute non-self-referential `staging_sha256` (saved only in `.qsf/state.json`, never inside `manifest.json`).
- Optionally override `scope` / `decision-tree` prose via `qsf submit emit:slots .qsf/inbox/slots.json`; CLI recomputes `staging_sha256` and invalidates prior H2 approvals.

## Verifying Test Bindings (`bindings:verify`)
- Submit candidates referencing an actual current-snapshot `run_id` via `qsf submit bindings:verify .qsf/inbox/bindings-candidates.json`.
- CLI verifies same-file exact statement reachability (`dedicated_case` straight-line Python AST proof or `assertion_trace` receipt), exact `(cmd_id, env_vars)` and full snapshot `(commit, dirty, tree_sha)`, target case executed & passed, and AST expectation semantics (unparseable custom helpers generate H2 review cards).

## S6 Eval, H2 Approval, and S7 Install
- Run `qsf eval` to run full `qsf lint` bound to current `staging_sha256`.
- Present `staging_sha256`, lint summary, and staging diff to the user; record approval via `qsf submit h2 .qsf/inbox/h2.json` (`{"approve": true, "staging_sha256": "..."}`).
- Run `qsf install` (verifies live `staging_sha256`, `lint_errors == 0`, and H2 approval, mirrors to `.claude/skills/`, and updates `AGENTS.md` pointer idempotently).
