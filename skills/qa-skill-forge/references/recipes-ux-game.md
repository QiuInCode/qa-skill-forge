# Recipes: UX, Game, Risks, Exclusions, and Oracles

## UI Model (`ui_model`)
- List real screens (`SC-xxx`), locators, and only **applicable** states (avoid fabricating `loading`/`offline` for purely static pages).
- Capture critical end-to-end user journeys (`J-xxx`).

## Game Model (`game_model`)
- Required whenever `classification.project_type` includes `"game"`; `rules_engine` (`headless`, `deterministic`, `seedable`) is mandatory.
- Reuse existing simulators (`existing_sim`) and threshold config JSONs (`balance_targets` with `config` evidence = `intent`).

## Risks (`R-xxx`) & Exclusions (`EX-xxx`)
- Provide `element_refs[]` and honest `impact_tags[]` (`money`, `save_data_loss`, `privacy`, `safety`, `progression_block`, `crash`, `economy_balance`, etc.). CLI computes `likelihood`, `depth`, and `tier` (`P0/P1/P2`).
- Register genuinely low-risk glue/cosmetic areas in `exclusions` (`EX-xxx`) so runtime tests focus on P0/P1 without over-defense.

## Oracles (`OR-xxx`) & Open Questions (`Q-xxx`)
- Attach direct `expectation_evidence[]` for the exact expected value/behavior; CLI derives `oracle_source` (`intent` vs `implementation` vs `disputed`).
- Whenever a P0 expectation lacks doc/config evidence, add an entry in `open_questions` with a clear `expectation_ref` and safe `default_assumption`.
