# Stage Guide: Verify, H1, and Plan

## S3 Verify (`qsf verify`)
- Untrusted repos return exit code `3` with expanded candidate commands and security boundary notes.
- Present the expanded commands to the user. Only run `qsf verify --authorize` after explicit user consent (persisted in host `~/.config/qsf/trust.json`, never inside the target repo).
- For commands returning `fail` or `env_missing`, submit root cause and fix hint via `qsf submit verify:diagnosis .qsf/inbox/diag.json`.

## H1 Human Checkpoint
- Present `.qsf/h1-questions.md` to the user and record decisions in `.qsf/h1-answers.json`.
- Submit via `qsf submit h1 .qsf/h1-answers.json`.
- Only `"decision": "confirmed"` with matching `expectation_sha256` upgrades an expectation to `confirmed` (`intent`). `"accept_default"` unblocks planning without upgrading oracle strength.
- To proceed non-interactively with defaults explicitly labeled in the generated SKILL, pass `--assume-defaults`.

## S4 Plan (`qsf plan`)
- Runs the declarative KB rule engine, builds `universe.json`, clean-clone `policy.json`, `index.json`, exploratory charters, and testability gaps (`TG-xxx`).
- Optionally refine assignments/charters/invariants via `qsf submit plan:overrides .qsf/inbox/plan-overrides.json`.
