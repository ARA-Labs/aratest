# Configuration substitution

Replace one configuration value with another, changing nothing else, and run both values
on matched units so each unit gives a pair.

This asks what changes when one setting, such as a released default, is replaced by
another value, such as the one a paper states.

## Plan
1. Find where `factor` is set. Prefer a public interface. If code must change, make the
   smallest change and attach its diff.
2. Choose `n_units` pairing units, such as fresh parent seeds. Run each unit once at
   `baseline` and once at `substituted`. Within a unit, everything except `factor` must be
   identical, including random keys, so the two runs are matched.
3. Run each unit and value `repetitions` times, numbering repetitions from 0.
4. If `record_samples` is true, record binary per-trial outcomes in `samples` and their
   unique actual trial keys in `sample_ids`, with the same ordered IDs in both arms.
   Hash the committed per-trial record bytes in `evidence_digest`; a matching pairing-key
   digest alone does not prove the outcomes or draw records reproduced.
5. For each entry in `controls`, run what it describes, such as a reproduction of a
   historical cell or a null diagnostic, and put its runs under that `control_id`.

## Case: RunPair
- `metric`: exactly `params.metric`.
- `factor`, `baseline_value`, `substituted_value`: the substitution. Every run's `setting`
  also sets `factor` to its arm's value.
- `pairs`: one entry per unit and repetition, holding the `baseline` run and the
  `substituted` run, both with that `unit`.
- `controls`: one entry per control.

## Decline when
- `factor` cannot be changed without also changing other settings (`not_admitted`).
- The two values cannot both run on the same units (`not_admitted`).
