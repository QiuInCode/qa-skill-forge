# Recipes: Core Entities (Features, Business Rules, Data, State Machines, Invariants)

## Features (`F-xxx`)
- Cross-check docs (README/PRD), code entry points, and UI/CLI routes. Single-source items cap `confidence <= 0.6`.
- Give each acceptance criterion a stable `acid` (`AC-01`) and direct `expectation_evidence[]`.

## Business Rules (`BR-xxx`)
- Inspect high-complexity modules from `.qsf/recon-digest.md` and config files.
- Give each action a stable `aid` (`A-01`). For rules with `>= 3` conditions, emit `decision_table` rows with readable condition signatures (`festival=T,claimed=T`).
- If code contradicts doc/config, mark `status: "disputed"` and record the conflict.

## Data Domains (`DD-xxx`)
- Capture valid ranges, invalid equivalence classes, and boundary values (min-1, min, min+1, max-1, max, max+1, empty/null).

## State Machines (`SM-xxx`)
- Assign stable `tid` (`T-01`) to every legal transition and `eid` (`I-01`) to every illegal event, plus explicit `illegal_policy`.

## Invariants (`INV-xxx`)
- Focus on high-ROI properties: conservation (currency/items), bounds (`>= 0`), save/load roundtrip, idempotency (double claim/click), and monotonicity.
