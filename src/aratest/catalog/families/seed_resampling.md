# Seed resampling

Rerun the configuration behind the claim under several random-seed settings, changing
nothing else, and report every run.

A claim is usually reported from one run with one seed. If the claim does not depend on
that seed, its metric should stay where the claim says when only the seeds change. One
unlucky seed does not refute a claim, so the property is decided over all runs together.

## Plan
1. Find the configuration that produced the claimed result: the code, its arguments, and
   its data. Run it unchanged. This is the reference arm. It is the reported configuration
   as rerun here; an ARA rarely states the seeds of a reported run, so do not describe it
   as a reproduction of the paper's run.
2. Find the random seeds the run uses, such as initialization, data order, sampling, and
   simulation. If `seed_roles` is not empty, vary exactly those. Otherwise vary every seed
   the code exposes. Keep separate seed streams separate; never tie two to one value.
3. Choose `n_seeds` seed settings in total, the reference setting included. Keep every
   other setting fixed.
4. Run each setting `repetitions` times. Number repetitions from 0. Runs with the same
   repetition number are compared across arms, so use the same repetition-level inputs
   in every arm.
5. For each entry in `negative_controls`, run the reference setting with the change it
   describes, once per repetition.

## Case: RunBatch
One case is one seed population.
- `metric`: exactly `params.metric`.
- `reference`: the reference runs, one per repetition.
- `treatment`: the runs at every other seed setting.
- `setting` on each run: the seed values it used, for example `{"seed": 43}`.
- Pair each treatment run to the reference run with the same `(unit, repetition)`.
  Distinct seed settings keep distinct run IDs and `setting` values even when their
  measurements coincide.
- `controls`: one entry per negative control.

## Decline when
- The claim is about one specific seed value, so other seeds are outside it
  (`not_admitted`).
- The configuration behind the claim cannot be identified (`not_admitted`).
