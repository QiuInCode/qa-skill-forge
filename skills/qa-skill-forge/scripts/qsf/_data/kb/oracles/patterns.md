# Oracle Patterns: Invariants & Metamorphic Relations (DESIGN.md §8.1 & §11)

## 1. Economy & Resources
- **Conservation (`O3`)**: `sum(wallet + escrow + spent) == initial + sum(earned)` across every transaction.
- **Non-negative bound (`O3`)**: `coins >= 0`, `energy <= max_energy`, `inventory[id] >= 0`.
- **No-arbitrage (`O3`)**: No finite sequence of buy/sell/craft actions yields net positive currency with zero external input.

## 2. Persistence & Serialization
- **Roundtrip (`O3`)**: `decode(encode(state)) == state` (canonical JSON/binary equality).
- **Schema migration preservation (`O3`)**: Upgrading save `v(N-1) -> vN` preserves currency, unlocks, and progress counters.
- **Idempotent reload (`O3`)**: Saving and reloading twice produces identical `state_key` and observable metrics.

## 3. Determinism & Simulation
- **Seed determinism (`O3`)**: Same `(seed, config, action_sequence)` yields bit-identical final `state_key` and metrics.
- **Action-order commutativity (`O4`)**: Independent orderings (e.g., shuffled batch input for pure aggregators) produce identical totals.
- **Difficulty monotonicity (`O4`)**: Lowering player power or increasing enemy HP does not increase win rate under identical seeds.

## 4. UI & i18n
- **Key parity (`O2`)**: Every translation key in primary locale exists and is non-empty in all declared target locales.
- **Layout overflow (`O2`/`A`)**: No interactive element clips outside viewport or falls below `44pt/48dp` touch target.
- **Viewport invariance (`O4`)**: Resizing within supported breakpoint range preserves all primary CTAs and non-empty data bindings.
