# Extraction Recipes (Core Scope, Rules, State Machines, UX/Game, Risk/Oracles)

## Batch 1: `core_scope` (`classification`, `tech_stack`, `architecture`, `features`)
- Read `.qsf/recon-digest.md` first; inspect manifests, README/PRD, and top-level entry points.
- Cross-check features from 3 sources (docs, code entry points, UI/CLI routes). Single-source features cap `confidence <= 0.6`.
- Every `acceptance_criteria` must carry a stable local `acid` (`AC-01`) and direct `expectation_evidence[]`.

## Batch 2: `rules_data` (`business_rules`, `data_domains`)
- Search conditional-heavy modules (`complexity` top modules in recon) and config tables.
- Rules with `>= 3` conditions should include `decision_table` rows with readable condition signatures (never raw column numbers).
- Conflicts between doc/config and code MUST be marked `status: "disputed"` and surfaced in `conflicts_or_gaps`.

## Batch 3: `state_inv` (`state_machines`, `invariants`)
- Locate enum/switch/reducer/phase fields and persistence codecs.
- Every transition requires a stable `tid` (`T-01`) and every illegal event requires `eid` (`I-01`) plus explicit `illegal_policy`.
- Classify invariants strictly into `conservation | bound | roundtrip | idempotent | monotonic | other`.

## Batch 4: `ux_game` (`ui_model`, `game_model`)
- Only list actually applicable screen states (do not invent `loading/offline` for static pages).
- For games: detect existing simulators and threshold JSONs first (`config` evidence = `intent`); always populate `rules_engine`.

## Batch 5: `risk_oracle` (`risks`, `exclusions`, `oracles`, `quality_model`, `environment`, `open_questions`)
- Assign `impact_tags` honestly; CLI backfills `likelihood` from recon modules and derives `depth`/`tier`.
- Explicitly register P2 low-risk glue/static areas in `exclusions` (`EX-xxx`) to prevent runtime over-defense.
- CLI derives `oracle_source` solely from `expectation_evidence[]`; put ambiguous/implementation-only P0 rules in `open_questions`.
