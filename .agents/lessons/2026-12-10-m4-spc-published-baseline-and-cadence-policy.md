# Lesson: Cross-Run SPC Published Baseline & Negative Core-Charge Preservation (M4)

- **Never** query un-published `COMPLETED` or `HELD` runs as the historical baseline in `_load_previous_run_stats()` when evaluating cross-run SPC (`spc.cliff_to_zero`, `spc.sku_collapse`, `spc.distribution_drift`): only `status = 'PUBLISHED'` snapshots represent the live AutoParts.com catalogue state, preventing draft/held runs from poisoning statistical baselines.
- **Never** clamp negative `core_charge` values to `0.0` inside `isolate_core_charge()` before Gate 2 runs: preserve negative parsed values so `gate2.negative_core_charge` deterministically blocks malformed core deposits (verified by `tests/test_m4_multiclass_and_connectors.py`).
- **Never** elevate `cadence_hours` into an unconditional Gate 1 warning by default when `stale_after_hours` is the SLA hold threshold: gate `gate1.cadence_overdue` behind explicit policy `warn_on_cadence_overdue: true` so valid fresh feeds remain `PASS`.
