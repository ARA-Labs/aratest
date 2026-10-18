# Null calibration

Run the artifact's hypothesis test under an imposed null hypothesis and report how often
it rejects, beside positive controls that must still reject.

A test is calibrated when, under its null, it rejects about as often as its nominal level
says. A test that never rejects would pass any upper bound for the wrong reason, so every
run of this family comes with at least one positive control.

## Plan
1. Find the test the claim is about, its nominal level, and its rejection decision.
2. Impose the null exactly as `null` describes, using the declared `null_factor` and
   `null_level` in the case. Decline if those selectors cannot represent the intervention;
   do not invent a different setting name after the declaration was bound.
3. Choose `nuisance_levels` replication settings, such as seeds. Run the test under the
   null at each one, `repetitions` times. Each run's value is its rejection proportion.
   The first replication setting is the reference null run.
4. For each entry in `positive_controls`, run the reference null run with the change the
   control describes. The change must remove the null, so the test should reject.

## Case: NullBatch
- `metric`: exactly `params.metric`.
- `null_factor`, `null_level`: how the null was imposed. Every null run's `setting` also
  sets `null_factor` to `null_level`.
- `null_runs`: every run under the null.
- `controls`: one entry per positive control.

## Decline when
- The artifact has no hypothesis test with a rejection decision (`not_admitted`).
- The null in `null` cannot be imposed without changing the test itself (`not_admitted`).
