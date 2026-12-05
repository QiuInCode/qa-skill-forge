# Stage Guide: Model (`model:<batch|part>`)

## 5 Cohesive Batches (Initial Generation)
1. `core_scope`: `classification`, `tech_stack`, `architecture`, `features`
2. `rules_data`: `business_rules`, `data_domains`
3. `state_inv`: `state_machines`, `invariants`
4. `ux_game`: `ui_model`, `game_model` (auto-skipped for pure CLI/backend repos)
5. `risk_oracle`: `risks`, `exclusions`, `oracles`, `quality_model`, `environment`, `open_questions`

## Submission Contract
- Write batch JSON to `.qsf/inbox/<batch>.json`, then run `qsf submit model:<batch> .qsf/inbox/<batch>.json`.
- For large repos, slice by module and pass `--append` on subsequent submissions.
- On incremental refresh, submit only the `stale` single part via `qsf submit model:<part> .qsf/inbox/<part>.json`, preserving every existing entity ID (`F-xxx`, `BR-xxx`, `SM-xxx`, `OR-xxx`, `R-xxx`, `EX-xxx`) and sub-ID (`AC-xx`, `A-xx`, `T-xx`, `I-xx`).
- Every evidence anchor must point to a real file and line/heading/JSONPath; `kind: "default"` is allowed ONLY in `balance_targets` and `environment.*`.
