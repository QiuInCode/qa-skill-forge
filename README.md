# qa-skill-forge (`qsf`)

> Generate a QA Skill tailored to a Git repository. Capture test commands, business rules, and coverage targets, then run incremental checks from a clean clone with a standalone Python runtime.

[![CI](https://github.com/QiuInCode/qa-skill-forge/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/QiuInCode/qa-skill-forge/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B%20CLI%20%7C%203.8%2B%20Runtime-blue.svg)](#requirements)
[![Dependencies](https://img.shields.io/badge/dependencies-zero%20third--party-brightgreen.svg)](#requirements)

---

## Why qa-skill-forge?

Coding agents struggle to test real repositories consistently: generic prompts miss business rules, waste tokens rediscovering commands, execute unsafe scripts in-place, or weaken assertions just to turn tests green.

`qa-skill-forge` treats a project's test strategy as a **compiled artifact** rather than an ad-hoc prompt:

- **Agent modeling and CLI validation.** A coding agent reads the repository and submits a structured model. The Python CLI validates evidence, checks command authorization, and generates the Skill.
- **Evidence-Backed & Anti-Cheat**: Separates `intent` expectations (docs, configs, human sign-off) from `implementation`-only guesses, checks bindings via straight-line AST reachability or explicit per-case receipts, and reports `Exercised%`, `Verified%`, and `StrongVerified%` separately.
- **Clean-Clone Self-Sufficient Runtime**: Every generated SKILL ships with machine-readable `assets/{policy,universe,index,test-bindings}.json` and a single-file Python 3.8+ runtime (`scripts/qsf_rt.py`), so any fresh clone without `.qsf/` can run incremental `quick` checks, coverage ledgers, release gates, and optional Game Test Port (`gtp`) simulations out of the box.

---

## How It Works

### 1. Compilation Pipeline (`S0` to `S7`)

Instead of asking an LLM to write a monolithic `SKILL.md` in one shot, `qsf` conducts a staged pipeline where every upstream edit invalidates stale downstream outputs and every human checkpoint pins exact content hashes:

```mermaid
flowchart LR
    Repo["Target Git Repo"] --> S1["S0-S1 Static Recon (qsf recon)"]
    S1 --> S2["S2 Agent Modeling (5 Batches + Live Anchors)"]
    S2 --> S3["S3 Verify Commands (Host Trust + Worktree)"]
    S3 --> H1["H1 Human Review (P0 Specs, Risks, Red Lines)"]
    H1 --> S4["S4 Declarative Plan (TOML Rules -> policy + universe)"]
    S4 --> S5["S5 Emit Staging (SKILL.md + assets + qsf_rt.py)"]
    S5 --> S6["S6 Eval and Full Lint (Bound to staging_sha256)"]
    S6 --> H2["H2 Human Approval (Exact staging_sha256)"]
    H2 --> S7["S7 Three-Gate Install (.agents/skills + Mirrors)"]
```

- **Static Recon (`S1`)**: Zero-LLM detectors scan manifests, CI workflows, test suites, docs, content files, and 90-day git hotspots into `.qsf/recon.json` and a compact `recon-digest.md`.
- **Cohesive Modeling (`S2`)**: The agent submits structured JSON batches (`core_scope`, `rules_data`, `state_inv`, optional `ux_game`, `risk_oracle`). The CLI validates every submission against JSON Schema and verifies every code/doc/config evidence anchor against live files.
- **Safe Verification (`S3`)**: Recursively expands `npm`/`yarn`/`pnpm` scripts (including `pre`/`post` hooks) and `Makefile` recipes, classifies commands (`safe`, `side_effect`, `unknown`, `destructive`), requires host-side trust in `~/.config/qsf/trust.json` (invalidated automatically if script bodies change), and runs `side_effect`/`unknown` commands inside a temporary snapshot-synced `git worktree`.
- **Deterministic Planning & Emission (`S4`–`S7`)**: A pure declarative TOML rule engine maps risks and entities to test techniques, coverage dimensions, and machine-readable gates (`assets/policy.json`, `assets/universe.json`, `assets/index.json`). Installation enforces three hard gates: live `staging_sha256 == H2 approval`, `lint_errors == 0`, and fresh upstream inputs/specs.

### 2. Clean-Clone Runtime & Anti-Cheat Gate (`qsf_rt.py`)

Once installed into `.agents/skills/<project>-testing/`, any developer or coding agent in a clean clone runs `qsf_rt.py` without installing `qa-skill-forge` or keeping `.qsf/`:

```mermaid
flowchart TD
    Diff["Git Diff + Untracked Files"] --> Scope["1. Scope Classifier (assets/index.json)"]
    Scope --> Trust["2. Host Trust and Safety Check (~/.config/qsf/trust.json)"]
    Trust -->|"Untrusted or Script Drifted"| Auth["Exit 3: Awaiting --authorize"]
    Trust -->|"Trusted"| Exec["3. Run Scoped Commands (Worktree if side_effect)"]
    Exec --> Parse["4. Parse Full Case IDs and Explicit Receipts"]
    Parse --> Score["5. Verify Binding, Spec, and Test Fingerprints (assets/policy.json)"]
    Score --> Gate{"6. Gate Evaluation"}
    Gate -->|"Mapped + All P0 StrongVerified"| Pass["PASS"]
    Gate -->|"Unmapped Files + Fallback Passed"| Fallback["PASS_WITH_FALLBACK"]
    Gate -->|"Failed Cmd, Spec Drift, or Unverified P0"| Fail["FAIL"]
```

Key runtime guarantees:
- **No Unverified Strong Claims**: Strong coverage (`c = 1.0`, `StrongVerified`) requires a real `.qsf/<run_id>/run.json` matching the live `(commit, dirty, tree_sha)` snapshot, an exact full test case ID (`Class::method`), unchanged spec/assertion fingerprints, and either straight-line AST reachability or an explicit case-qualified receipt (`QSF_ASSERT_PASS:<uid>:<ref>@<test_file>::<Class::method>`).
- **Drift Detection**: If source code, test assertions, or spec docs drift, `qsf_rt.py` immediately downgrades affected bindings instead of silently carrying forward stale green results.

### 3. Incremental Refresh (`R`)

When the repository evolves, `qsf refresh --check` hashes fingerprinted file groups and returns deterministic exit codes (`0` fresh, `10` minor drift, `20` major drift, `30` corrupted/mirror mismatch):

```mermaid
flowchart LR
    Check["qsf refresh --check"] -->|"Exit 0"| Fresh["Up to Date"]
    Check -->|"Exit 10 or 20"| HasQsf{".qsf/ Present?"}
    HasQsf -->|"Yes: Path A"| Inc["Re-model Only Stale Parts and Re-verify Drifted Cmds"]
    HasQsf -->|"No: Path B"| Rebuild["State-Preserving Rebuild (Keeps IDs, Bindings, Human Blocks)"]
    Check -->|"Exit 30"| Rebuild
```

Human-authored `<!-- qsf:human -->` blocks and historical entity IDs are preserved across refreshes.

---

## Requirements

- **Generator CLI (`qsf`)**: Python **3.11+**, zero third-party dependencies (stdlib only).
- **Generated Clean-Clone Runtime (`qsf_rt.py` / `qsf_gtp.py`)**: Python **3.8+**, zero third-party dependencies.
- **Git**: Required for snapshot hashing (`HEAD` + uncommitted `tree_sha`), diff scoping, and worktree isolation.

---

## Quick Start & Usage

### Option A: Install as a Cross-Agent Skill (Recommended)

Add the self-contained meta-skill to your coding agent:

```bash
npx skills add QiuInCode/qa-skill-forge
```

You can also invoke the bundled zero-install CLI directly from a clone of this repo:

```bash
python3 skills/qa-skill-forge/scripts/qsf.py doctor
```

### Option B: Install the `qsf` CLI Locally

```bash
git clone https://github.com/QiuInCode/qa-skill-forge.git
cd qa-skill-forge
pip install -e .
qsf doctor
```

### 1. Generate a Testing SKILL for Your Repository (`S0`–`S7`)

Run inside your target git repository (or let your coding agent drive `qsf next --json` / `qsf submit`):

```bash
# S0-S1: Initialize .qsf/ (self-gitignored) and run static recon
qsf init .
qsf recon

# S2: Follow the conductor loop for 5 model batches (core_scope -> risk_oracle)
qsf next --json
qsf submit model:core_scope .qsf/inbox/core_scope.json
# ...submit remaining batches until stage == "verify"

# S3: Inspect proposed commands and any required authorization
qsf verify
# After reviewing the expanded commands, authorize and rerun if prompted
# qsf verify --authorize

# H1: Confirm P0 expectations, risks, exclusions, and red lines
qsf submit h1 .qsf/h1-answers.json

# S4-S6: Plan, emit staging package, and run full lint + consistency eval
qsf plan
qsf emit
qsf eval

# H2 & S7: Approve exact staging_sha256 and install into .agents/skills/ + mirrors
qsf submit h2 .qsf/inbox/h2.json
qsf install
```

### 2. Run the Generated SKILL in Any Clean Clone (`qsf_rt.py`)

No `qa-skill-forge` installation or `.qsf/` state is needed:

```bash
RT=".agents/skills/<project>-testing/scripts/qsf_rt.py"

# Run incremental checks and inspect any authorization request
python3 "$RT" quick --diff origin/main --json
# After reviewing the expanded commands, authorize and rerun if prompted
# python3 "$RT" quick --diff origin/main --authorize --json

# Check if the SKILL has drifted from repo code/specs/commands
python3 "$RT" freshness --json

# Inspect affected modules, commands, and unmapped files for current diff
python3 "$RT" scope --diff HEAD --json

# Run a specific verified command and update .qsf/ledger.json
python3 "$RT" run cmd-01 --authorize --json

# Generate a release readiness report (Exercised / Verified / StrongVerified + residual risk)
python3 "$RT" report --mode release --json

# Optional Game Test Port (GTP v1): exact BFS solvability & Wilson 95% CI bot simulation
python3 "$RT" gtp solve --adapter "python3 gtp_adapter.py" --max-nodes 5000
python3 "$RT" gtp sim --adapter "python3 gtp_adapter.py" --persona greedy --runs 40
```

### 3. Keep the Generated SKILL Up to Date

```bash
# Exit codes: 0 fresh | 10 minor drift | 20 major drift | 30 corrupted
qsf refresh --check

# Incremental refresh (Path A) or clean-clone state-preserving rebuild (Path B)
qsf refresh
```

### 4. Benchmark Evaluation Harness (`qsf bench`)

`qsf bench` compares agent arms (`A0` baseline without skill, `A2` with frozen skill, `A3` existing project test suite) over injected-bug definitions (`bugs/*.toml`):

```bash
qsf bench run \
  --bench-dir ./bench-suite \
  --base-repo ./target-repo \
  --arms A0,A2,A3 \
  --agents mock \
  --split held-out \
  --repeat 3 \
  --frozen-skill ./frozen-skill/<project>-testing
```

Bench safety and validity invariants:
- **Zero host execution of untrusted Agent commands**: By default, `qsf bench` never runs Agent-supplied `repro` shell commands on the host; it verifies findings via evaluator-authored `verify_cmd` (per-case base-pass to patched-fail differential) or an arm-blind `judge_fn`.
- **Strict validity gates**: `A2` requires a spec-valid `--frozen-skill` (with `evals/` stripped and isolated `QSF_HOME`) plus verifiable host skill-load evidence. Any arm with environment failures or missing load evidence is marked `status="incomplete"` (`mean_single_run_detection=null`, exit code `2`) rather than reporting diluted percentages.

---

## Generated SKILL Package Structure

```text
.agents/skills/<project>-testing/
├── SKILL.md                   # Concise router, quick commands, modes, red lines (<= 500 lines)
├── manifest.json              # Verified commands, source snapshot, fingerprint groups & deps
├── assets/
│   ├── policy.json            # Machine-readable oracles, risks, gates, exclusions
│   ├── universe.json          # Weighted coverage universe & P0 items
│   ├── index.json             # Module globs -> commands mapping for incremental scope
│   ├── test-bindings.json     # Verified test/assertion bindings with content hashes
│   └── report-template.md     # Evidence report template
├── references/                # One-hop deep references (commands, profile, oracles, risks, ...)
└── scripts/
    ├── qsf_rt.py              # Standalone clean-clone runtime (Python 3.8+, stdlib only)
    └── qsf_gtp.py             # Optional Game Test Port solver & simulator (game repos only)
```

---

## Repository Layout

- `src/qsf/` — Core CLI, conductor state machine, multi-ecosystem recon detectors, safety classifier & host trust store, worktree verifier, declarative TOML rule engine & planner, emitter & three-gate installer, linter, refresh engine, evals/bench harness, and standalone runtimes (`runtime/qsf_rt.py`, `runtime/qsf_gtp.py`).
- `schemas/` — 10 JSON Schema Draft 2020-12 definitions (`recon`, `profile`, `plan`, `finding`, `manifest`, `universe`, `policy`, `test-bindings`, `run`, `ledger`).
- `kb/` — Declarative TOML rules (`techniques`, `risk`, `oracles`), checklists (`ux`, `a11y`, `gameplay`, `release`), technique cards, extraction recipes, personas, oracle patterns, and platform/GTP drivers.
- `skills/qa-skill-forge/` — Distributable self-contained meta-skill synchronized via `tools/sync_skill.py`.
- `docs/DESIGN.md` — Full architecture and protocol specification.
- `tests/` — Unit, schema, safety/runtime parity, clean-clone counterexample, GTP, refresh, bench, and end-to-end tests.

---

## Development & Verification

After modifying `src/qsf/`, `kb/`, `schemas/`, or `templates/`, synchronize the self-contained meta-skill and run the local verification suite:

```bash
python3 tools/sync_skill.py
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m qsf doctor
python3 skills/qa-skill-forge/scripts/qsf.py doctor
PYTHONPATH=src python3 -m qsf lint skills/qa-skill-forge --spec-only
```

---

## Status

The v0.1 preview is ready for human-supervised pilots in trusted repositories. Start with Skill generation, incremental `quick` checks, and refresh. Standalone Python package distribution and real multi-host benchmark results remain pending.

## License

[Apache-2.0](LICENSE)
