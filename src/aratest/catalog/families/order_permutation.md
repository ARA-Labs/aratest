# Order permutation

Present the same data rows in another order, changing nothing else, and report every run.

Row order should not matter to most results. This family keeps every row, value, pairing,
group, and split membership, and changes only the order in which rows are presented.

## Plan
1. Find the configuration behind the claim and run it unchanged on the original order.
   This is the reference arm.
2. Build `n_orders` permuted orders from seeded random permutations. With
   `scope: within_partition`, permute rows only inside each partition the artifact uses,
   such as a group, class, or split. With `scope: global`, permute the whole dataset.
   Never move a row across a split.
3. Apply each order in whichever way the artifact allows:
   - transform the data: write the reordered rows and point the run at them; or
   - if the artifact reads its row order from a manifest or index file, write one manifest
     per order and point the run at it.
   Record the sha256 of each order (or manifest) in the run's `setting` as `row_order`, and
   attach the permutations or manifests as supporting files.
4. Run each order `repetitions` times, numbering repetitions from 0. Within one repetition,
   use the same seeds in every arm.
5. For each entry in `negative_controls`, run the original order with the change it
   describes, once per repetition. A typical control breaks the pairing between inputs and
   targets on purpose.

## Case: RunBatch
One case is one set of orders.
- `metric`: exactly `params.metric`.
- `reference`: the runs on the original order, one per repetition.
- `treatment`: the runs on the permuted orders.
- `controls`: one entry per negative control.

## Decline when
- The method's output depends on row order by design, as for sequence or time-series
  models (`not_admitted`).
- No partition matches `scope: within_partition` and the claim's scope depends on one
  (`not_admitted`).
