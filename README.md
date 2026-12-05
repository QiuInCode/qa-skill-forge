# qa-skill-forge (`qsf`)

> **AI-era Testing SKILL Compiler** — analyzes any software repository (Web, mobile, backend, CLI, or game) and compiles a project-specific, evidence-backed, cross-agent `SKILL.md` package plus a clean-clone Python runtime (`qsf_rt.py`).

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

## Why qa-skill-forge?

Coding agents struggle to test real projects reliably: generic prompts miss business rules, over-defend trivial glue code, waste tokens re-discovering commands, or weaken assertions to make tests pass.

`qa-skill-forge` solves this with three principles:
1. **Agent-hosted + CLI-conducted (`ADR-02`)**: Your coding agent (Claude Code, Codex, Gemini CLI, Antigravity, Cursor, Copilot, OpenCode) supplies judgment and code reading; the zero-dependency Python CLI conducts the state machine (`qsf next` / `qsf submit`), enforces evidence anchors, schemas, host-side execution trust, risk tiering (`P0 / P1 / P2 + Won't-Test`), and deterministic gates.
2. **Evidence-backed & anti-cheat (`ADR-05`, `§11`)**: Distinguishes `intent` (doc/config/human) from `implementation`-only expectations, verifies test bindings via straight-line AST proof and AST expectation semantics, and separates `Exercised%`, `Verified%`, and `StrongVerified%`.
3. **Clean-clone self-sufficient runtime (`qsf_rt.py`)**: Generated SKILL packages bundle `assets/policy.json`, `assets/universe.json`, `assets/index.json`, `assets/test-bindings.json`, and a single-file Python 3.8+ `qsf_rt.py` (including Game Test Port BFS/IDDFS solvability & Wilson 95% CI simulation) so any fresh clone without `.qsf/` runs `quick`, `scope`, `ledger`, `finding`, `report`, and `gtp` out of the box.

---

## Quick Start

### Option A: Zero-install via self-contained meta-skill
```bash
# Check environment & embedded schemas/KB
python3 skills/qa-skill-forge/scripts/qsf.py doctor

# Inside any target git repository:
python3 /path/to/qa-skill-forge/skills/qa-skill-forge/scripts/qsf.py init .
python3 /path/to/qa-skill-forge/skills/qa-skill-forge/scripts/qsf.py next --json
```

### Option B: Install CLI (Python ≥ 3.11, zero third-party dependencies)
```bash
pip install -e .
qsf doctor
```

### Full Generation Pipeline (`S0 → S7`)
```bash
qsf init .                       # S0: create self-ignoring .qsf/, capture source_snapshot
qsf recon                        # S1: static detectors + <=150-line recon-digest.md
qsf next --json                  # S2: 5 cohesive model batches (core_scope -> risk_oracle)
qsf submit model:core_scope ...  #     validated against JSON Schema + live evidence anchors
qsf verify --authorize           # S3: host ~/.config/qsf/trust.json auth + worktree isolation
qsf submit h1 .qsf/h1-answers.json # H1: confirm P0 expectations, risks, exclusions, red lines
qsf plan                         # S4: TOML rule engine -> plan + universe + policy.json + index
qsf emit                         # S5: render SKILL staging + qsf_rt.py + non-self-ref staging_sha256
qsf eval                         # S6: full qsf lint + consistency bound to staging_sha256
qsf submit h2 .qsf/inbox/h2.json # H2: human approval bound to exact staging_sha256
qsf install                      # S7: 3-gate install -> .agents/skills/ + mirrors + AGENTS.md
```

### Keeping SKILL Fresh (`R`)
```bash
qsf refresh --check              # Exit 0 fresh | 10 minor | 20 major | 30 corrupted
qsf refresh                      # Path A incremental (with .qsf/) or Path B clean-clone rebuild
```

### Runtime Usage in Generated SKILLs (`qsf_rt.py`, Python ≥ 3.8)
```bash
python3 .agents/skills/<name>/scripts/qsf_rt.py quick --diff origin/main --json
python3 .agents/skills/<name>/scripts/qsf_rt.py freshness --json
python3 .agents/skills/<name>/scripts/qsf_rt.py scope --diff HEAD --json
python3 .agents/skills/<name>/scripts/qsf_rt.py report --mode release
python3 .agents/skills/<name>/scripts/qsf_rt.py gtp solve --adapter "python3 gtp.py"
python3 .agents/skills/<name>/scripts/qsf_rt.py gtp sim --adapter "python3 gtp.py" --runs 40
```

---

## Repository Layout

- `src/qsf/` — Core CLI, conductor, recon detectors, safety & trust store, verify executor, TOML rule engine & planner, emitter & installer, linter, refresh, evals & bench harness, single-file `runtime/qsf_rt.py`.
- `schemas/` — 10 JSON Schema Draft 2020-12 specs (`recon`, `profile`, `plan`, `finding`, `manifest`, `universe`, `policy`, `test-bindings`, `run`, `ledger`).
- `kb/` — Declarative TOML rules (`techniques`, `risk`, `oracles`), checklists (`ux`, `a11y`, `gameplay`, `release`), 8 technique cards, extraction recipes, personas, oracle patterns, and platform/GTP driver cards.
- `skills/qa-skill-forge/` — Self-contained distributable meta-skill (`tools/sync_skill.py` syncs `src/qsf` + `_data/{kb,schemas,templates}`).
- `docs/DESIGN.md` — Full architecture & protocol specification (v1.8).
- `tests/` — Unit, schema, clean-clone counterexample, GTP, refresh, bench, and E2E tests.

## Contributing to KB (`kb/`)

- Rules in `kb/rules/*.toml` use pure declarative predicates (`exists`, `eq`, `in`, `len_gte`, `gte`, `lte`, `contains`, `any`, `all`) — no arbitrary expression evaluation.
- Checklists in `kb/checklists/*.toml` classify every check as `[A]` automated, `[J]` rubric-based judge, or `[H]` human-only.
- After editing `src/qsf`, `kb/`, `schemas/`, or `templates/`, run:
  ```bash
  python3 tools/sync_skill.py
  PYTHONPATH=src python3 -m unittest discover -s tests -v
  PYTHONPATH=src python3 -m qsf doctor
  PYTHONPATH=src python3 -m qsf lint skills/qa-skill-forge --spec-only
  ```

## License

Apache-2.0
