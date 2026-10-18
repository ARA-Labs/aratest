## Report rules

- Read the whole ARA before you plan, including its evidence and reported numbers.
- Write exactly one report to the output path, in the JSON format the output schema gives.
  Write it to a temporary file in the same directory, rename it into place, and only then
  signal completion.
- The report holds measurements only. Never add a verdict; aratest decides the properties.
- Record every run you attempted. A run that produced no value keeps its place, with
  `value` null and `error` saying why. Never drop a failed run, and never rerun a run to
  replace a value.
- Give every run a `run_id` unique within its case, and every case a `case_id` unique
  within the batch.
- Run every control the parameters list, and put its runs under `controls` with the
  `control_id` the parameters give.
- Status:
  - `complete`: every planned case and run slot is represented, including any failed runs.
    Generation completeness is not a successful scientific result.
  - `incomplete`: some cases ran, then you stopped; coverage remains incomplete. Reason:
    `budget_exhausted`, `gave_up`, `environment_unbuildable`, or `baseline_not_reproduced`.
  - `failed`: generation terminated without an evaluable complete batch. Keep partial cases.
  - `declined`: you did not start. Reason `not_admitted` when the task does not fit this
    ARA or claim; `exceeds_compute` when the experiment would exceed the compute budget.
    Never shrink an experiment to fit a budget; decline instead.
- Under `supporting_files`, list what a researcher needs to inspect your work: the runner
  you wrote, a diff of any change to the artifact, logs, and your plan.
- Use `params.metric` exactly for each case's metric; never infer a spelling from prose.
- Include every declared experiment selector (factor and levels, or imposed null) in the
  case. Report the actual values used; do not relabel a different experiment to fit a task.
- Supporting-file paths are relative to the report directory and stay beneath it.
- When controls require per-trial samples, record their actual `sample_ids` too. Failed runs
  carry no invented samples. Use the same declared reference pairing keys in each arm.
