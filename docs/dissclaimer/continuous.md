# Continuous testing

`aratest continuous` keeps an experiment agent producing new cases for an
ARA's claims, checks every batch against the claims' declared properties, and
saves every violation as a record. Anyone with only `aratest` installed can
recheck such a record with `aratest replay`. The command comes from the
[dissclaimer](index.md) plugin.

The service works on claims whose entry in `aratest/spec.yaml` lists
`families` ([Experiment families](../guide/experiments.md#experiment-families)). Each pair of a claim and
one of its families, with that family's parameters, is a **family binding**.
One run asks the agent for one experiment of one family binding. Claims
without `families` are not run here; check them with `aratest test`. The
service never writes into the ARA.

## Commands

| Command | What it does (from `--help`) |
|---|---|
| `aratest continuous start ARA` | Create or resume a campaign and run it in the foreground until a stop condition holds. |
| `aratest continuous status [ARA]` | Show budget used and reserved, runs by status, the binding pool, and finding counts. |
| `aratest continuous stop [ARA]` | Ask the running service to stop admitting work, and with `--now` to cancel its runs. |
| `aratest continuous findings [ARA]` | List deduplicated findings, their records, and how to replay each without dissclaimer. |

Every command takes `--state-dir DIR`. `status`, `stop`, and `findings` take
the ARA as an optional argument and need either it or `--state-dir`.
`status` and `findings` take `--json` to print the same data as one JSON
document. `stop --now` also cancels the runs in flight.

`start` runs in the foreground until a stop condition holds; it has no daemon
mode, so run it under `tmux`, `nohup`, or a service manager. A first start
needs Docker and a provider key in the environment (see
[dissclaimer](index.md#requirements)):

```bash
aratest continuous start path/to/ara --agent openhands --agent-config agent.yaml \
  --run-usd 2 --budget-usd 20
```

The options of `start`:

| Option | Meaning |
|---|---|
| `--agent NAME` | The agent's name in the `aratest.agents` entry-point group, for example `openhands`. Required for a new campaign. |
| `--agent-config FILE` | The agent's configuration as YAML or JSON. Read once, when the campaign is created. |
| `--run-usd USD` | The amount reserved for each run. Required for a new campaign. |
| `--run-timeout SECONDS` | How long one run may take. Default 21600 (six hours). |
| `--budget-usd USD` | The campaign's total budget. |
| `--daily-usd USD` | The budget per UTC day. |
| `--max-runs N` | How many runs the campaign admits in total. |
| `--until TIME` | Stop admitting runs at this time, written with a UTC offset, for example `2026-10-02T09:00+0000`. |
| `--jobs N` | How many runs may be in flight at once. Default 1. |
| `--claim ID`, `--family ID` | Run only these claims or families. Both can be repeated. |
| `--reset-retired` | Return retired bindings that match the filters to the pool. |
| `--confirm-cleanup RUN_ID` | State that this run's container is gone, after you checked. Can be repeated. |

A new campaign also needs at least one of `--budget-usd`, `--max-runs`, or
`--until`. Money amounts must be positive and finite. `start` refuses limits
that could never admit a run: a `--budget-usd` or `--daily-usd` smaller than
`--run-usd`, or an `--until` already in the past.

## State and campaigns

The state directory defaults to `.aratest/continuous/<ARA directory name>/`
under the current directory. The state directory and the ARA may not contain
each other. Its layout:

```text
<state-dir>/
  service.json                            the campaign identity and latest settings
  agent-config.json                       the agent configuration every run uses
  journal.jsonl                           the event log; the source of truth
  lock                                    held by the running start
  stop/<nonce>.json                       one file per stop request
  runs/<run_id>/
    worker.json, request.json             what the worker runs
    worker.lock, worker.log               the worker's lock and output
    outcome.json                          what the agent's run returned or raised
    report.json                           the agent's report
    report.json.support/                  the report's supporting files and event export
    usage.json, workspace.json            written by the openhands agent
    records/<property_key>.json           a record per property violated in this run
  cumulative/<finding_key>/<run_id>.json  a record per cumulative violation
```

Run IDs are `r` followed by ten digits, for example `r0000000042`; finding
IDs are `f` followed by ten digits. Every other path component is a fixed
name or a SHA-256 digest, so no claim or family name becomes part of a path.

A **campaign** is everything one state directory records. The first `start`
stores the campaign's identity in `service.json`:

- the resolved ARA path, the ARA's revision, and the SHA-256 of
  `aratest/spec.yaml`;
- the agent's name, entry point, distribution and version, and the SHA-256
  of `agent-config.json`;
- `--run-usd` and `--run-timeout`;
- the installed versions of `aratest` and `dissclaimer`;
- each relation in use, with its version and a digest of its source, and each
  family in use, with a digest of its definition;
- every family binding the spec lists, with a digest of its parameters.

Every later `start` recomputes the identity and compares it. If anything
differs, it exits with code 2 and names the first differing field:

```console
$ aratest continuous start demo-ara --state-dir state
error: campaign identity differs at ara_revision; a changed ARA, agent, or code needs a new state directory
```

A changed spec, agent configuration, agent version, or relation needs a new
state directory. The service also recomputes the ARA's revision before each
new run and stops with `identity_changed` if it changed mid-session.

!!! warning "The identity does not cover the ARA's code"
    The ARA's revision covers `logic/claims.md`, the spec, and the evidence
    files the spec maps, not the rest of the ARA, such as code the agent
    runs. After editing other files in the ARA, start a new campaign.

Some settings may change when you resume: `--budget-usd`, `--daily-usd`,
`--max-runs`, `--until`, `--jobs`, and the filters. Each one you leave out
keeps its previous value. `--agent`, `--agent-config`, `--run-usd`, and
`--run-timeout` may be left out on resume; if you give them, they must match
the identity.

## The journal

`journal.jsonl` holds one event per line, numbered from 0 without gaps. Only
the running `start` writes it, holding `lock` while it does; a second `start`
on the same directory exits with code 2 (`already running`). Each event is
synced to disk before the service acts on it.

`status`, `stop`, and `findings` read the journal without the lock and never
change it. They ignore a last line without a newline, and exit with code 3
when a complete line is not a valid event.

When `start` resumes a campaign, it recovers what the last session left:

1. A last line without a newline (a write cut short by a crash) is removed.
   A complete line that is not a valid event, a gap in the numbering, or an
   event that does not fit the events before it makes `start` exit with
   code 3.
2. A run that was scheduled but never started is abandoned and its
   reservation released.
3. For a run that started but did not end, `start` checks whether its old
   worker still holds its lock. If it does, the worker has already noticed
   that its parent died and asked the agent to cancel; `start` waits up to
   300 seconds for it, then kills its process group. It then checks cleanup
   and settles the run, which is `interrupted` unless it left a `complete`
   report.
4. Runs that ended but whose checks were not all recorded are processed
   again. Checks already in the journal are skipped, and a record already on
   disk is reused only if it is identical, so nothing is counted twice and no
   finding is lost.

## The life of a run

When the service admits a run, it:

1. creates `runs/<run_id>/`;
2. builds the experiment request for the binding, and appends to its task the
   claim's ID, where its statement and declaration are, and
   `Run identifier: <run_id>.`;
3. writes `request.json` and `worker.json`, then journals the run as
   scheduled, which holds its reservation;
4. starts a worker process and waits up to 120 seconds for it to say it is
   ready;
5. journals the run as started, and only then tells the worker to go.

The worker is a separate process in its own process group, with its output in
`worker.log`. It holds `worker.lock` for its whole life, so the service tells
whether it still runs from the lock rather than from a process ID that may
have been reused. The worker builds the agent from `agent-config.json`,
checks that the agent's entry point is still the one the campaign recorded,
and runs the agent. When `run` returns or raises, it writes `outcome.json`
and exits. If a worker exits before it is ready, the run is abandoned and the
session stops with `worker_start_failed`.

When the worker exits, the service checks cleanup, settles the run, and
processes it. It **adopts** the report only if `outcome.json` exists, the
path the agent returned is exactly the request's output path, and the report
reads as a valid `ExperimentReport`. A report that is not adopted stays on
disk for inspection, but its cases are never checked. In particular, a run in
which the `openhands` agent raised `OperationalFailure` is never adopted.

A run's status is decided in this order:

| Status | When |
|---|---|
| `complete` | The adopted report is `complete`, even if a cancellation raced with it. |
| `cancelled` | The service cancelled the run because of `stop --now` or a second signal. |
| `timeout` | The service cancelled the run because it passed `--run-timeout`. |
| `interrupted` | The service that started the run died. |
| `incomplete`, `failed`, `declined` | The adopted report has this status. |
| `adapter_error` | No report was adopted: the agent raised, returned another path, or left an unreadable report. |

## Budget: reservations and charges

Each run reserves `--run-usd` when it is scheduled. When the run ends, a
charge replaces the reservation:

| Agent and evidence | Charge | Basis |
|---|---|---|
| `openhands`, with a valid `usage.json` whose accounting is `measured` and whose limit equals `--run-usd` | the measured cost, even above the reservation | `measured` |
| `openhands`, with a valid `usage.json` whose accounting is `subscription` | 0 | `subscription` |
| `openhands`, with neither `usage.json` nor `workspace.json` (it refused the request before starting anything) | 0 | `not_started` |
| `openhands`, in any other case, such as unknown accounting or a missing `usage.json` after a container was recorded | the whole reservation | `estimated_accounting_unknown` |
| any other agent | the whole reservation | `estimated_untrusted_agent` |

The service trusts `usage.json` only from the entry point
`dissclaimer.agents.openhands:create_agent` in the `dissclaimer`
distribution. The agent's host code writes that file outside the
supporting-file directory, so nothing the model writes can lower a charge.

A measured charge above the reservation stops the session with
`budget_breach` (exit code 0). Unknown accounting stops it with
`accounting_failed` (exit code 3), because the run may have spent more than
anyone can see; check the provider's usage before you resume. Subscription
runs are charged nothing, so `--budget-usd` and `--daily-usd` do not bound a
subscription campaign: bound it with `--max-runs` or `--until`.

Before each run, the service decides whether it may start. "Charged" is the
sum of settled charges, "outstanding" the sum of unsettled reservations, and
"charged today" the settled charges of runs admitted on the current UTC day:

1. If charged plus `--run-usd` exceeds `--budget-usd`, the session stops with
   `budget_exhausted`.
2. If charged today plus `--run-usd` exceeds `--daily-usd`, the service waits
   for the next UTC day. A daily cap never stops the session.
3. If adding the outstanding reservations would exceed either limit, the
   service waits for running runs to settle.
4. Otherwise the run starts.

Outstanding reservations count against every day until they settle, so a
run that crosses midnight cannot free money it may still spend.
`--budget-usd` and `--max-runs` count the whole campaign, across sessions.

!!! warning "Scheduling limits, not spending caps"
    These limits decide when runs start. A provider request already in
    flight, or a third-party agent that does not report its usage, can still
    spend more. Keep a spending cap that the provider enforces on the key.

## Scheduling and retirement

A binding is **eligible** when it can run (its family is installed, its
parameters are valid, and at least one property can check its cases), is not
retired, matches `--claim` and `--family`, and has no run in flight. Among
eligible bindings the service picks the one with the fewest ended runs, then
the one started least recently, then by claim, family, version, and parameter
digest, so a resumed service makes the same choices. A binding with a finding
keeps its normal share of runs.

Each ended run counts toward its binding's retirement:

| Run | Counts as |
|---|---|
| `complete`, `incomplete` | a success, which resets the failure counts |
| `declined` | retires the binding at once |
| `failed` with reason `environment_unbuildable` or `baseline_not_reproduced` | an environment failure |
| other `failed`, `adapter_error`, `timeout` | a failure |
| `cancelled`, `interrupted` | nothing |

A binding retires after two environment failures in a row, or three failures
of either kind in a row; runs that count as nothing are skipped.
`--reset-retired` returns retired bindings that match the filters to the
pool and resets their counts.

When no eligible binding is left, the session stops with
`no_eligible_binding`. A new campaign with nothing to run is refused with
exit code 2 and the reasons, and no campaign is created.

## Concurrency

`--jobs N` lets up to `N` runs be in flight. Each run has its own worker and,
for `openhands`, its own container and port. A binding never has two runs in
flight, so the number of eligible bindings also limits concurrency. For
`openhands`, a container with `enable_gpu` sees every GPU unless
`runtime.gpu_devices` limits it. All runs of one campaign share that list,
so give campaigns that run at the same time disjoint lists.

## Timeouts and cancellation

`--run-timeout` bounds a worker's life from the moment it says it is ready.
When a run passes it, the service journals the cancellation, sends SIGTERM to
the worker's process group, waits 300 seconds, and then sends SIGKILL.
`stop --now` and a second SIGINT or SIGTERM to `start` cancel running runs
the same way. A first SIGINT or SIGTERM acts like `stop`: no new runs start,
and running ones finish.

The worker notices the signal, or that its parent died, within about a
second, and calls the agent's `request_cancel()` if it has one. The
`openhands` agent then stops at its next poll, removes its container, and
publishes a report.

For `openhands`, the service sets the agent's own limits from the campaign:
`budget.max_cost_usd` becomes `--run-usd`, and `budget.max_wall_seconds`
becomes:

```text
max_wall_seconds = run_timeout - runtime.health_check_timeout_seconds - 240
```

With the defaults that is 21600 - 300 - 240 = 21060 seconds. The 240 seconds
leave time to stop, copy files out, and remove the container, so the agent
normally stops itself before the service has to cancel it. The result is
validated as an `OpenHandsAgentConfig`, so a `--run-usd` above
`credential_safety.provider_cap_usd` is refused, and the service then builds
the agent once so that a refused configuration fails before any run. Other
agents get no overrides; their configuration is stored as given and must be
plain JSON data. Never put a secret in the configuration file.

In this example `demo-ara` has one claim that lists the `seed_resampling`
family, and `agent.yaml` holds the `runtime`, `output_limits`, and
`credential_safety` sections from [Configure the
agent](index.md#configure-the-agent), with no `budget` section. Both commands
fail before anything runs:

```console
$ aratest continuous start demo-ara --state-dir state --agent openhands \
    --agent-config agent.yaml --run-usd 2 --max-runs 1 --run-timeout 500
error: --run-timeout 500 s leaves no OpenHands working time: it must exceed the health check timeout (300 s) plus 240 s
$ echo $?
2
$ aratest continuous start demo-ara --state-dir state --agent openhands \
    --agent-config agent.yaml --run-usd 50 --max-runs 1
error: invalid OpenHands agent configuration: config: Value error, budget.max_cost_usd exceeds credential_safety.provider_cap_usd
```

## Cleanup confirmation

After every run, the service checks that the agent's external work is gone
before it settles the run. For `openhands` it calls `recover_workspace` on
the run directory: no `workspace.json` means no container was started, and a
`removed` record means Docker confirmed removal. Anything else means a
container may still be running and spending money. The service then stops
admitting runs and exits with code 3 (`cleanup_unresolved`) once nothing else
is in flight.

For example, on a host where `docker` is not on `PATH`, the agent cannot
start a container, and the service cannot ask Docker to confirm that none
exists (paths shortened to `<dir>`):

```console
$ aratest continuous start demo-ara --state-dir state --agent openhands \
    --agent-config agent.yaml --run-usd 2 --max-runs 1
run r0000000001 started: claim 'C01', family 'seed_resampling' (worker 1169617)
run r0000000001: cleanup not confirmed (workspace unresolved: removal could not be confirmed)
stopping admission: cleanup_unresolved
stopped: cleanup_unresolved
$ echo $?
3
$ aratest continuous status --state-dir state
state: <dir>/state (not running)
ARA: <dir>/demo-ara
agent: openhands; run budget 2 USD; jobs 1
charged: 0 USD; reserved: 2 USD; budget -, daily -, max runs 1, until -
runs admitted: 1; by status: cleanup_unresolved 1
cumulative checks over accepted complete runs: 0 included, 0 excluded
in flight: r0000000001 C01/seed_resampling (cleanup_unresolved)
cleanup unresolved: r0000000001 (confirm with start --confirm-cleanup r0000000001)
findings: none
last stop: cleanup_unresolved
note: the campaign identity covers the claims, the spec, and the evidence it maps, not the rest of the ARA; start a new campaign after editing the ARA's code
```

To continue:

1. Check Docker yourself, and remove the container if it still exists.
2. Run `start` again. It retries the removal, and if Docker now confirms it,
   the run settles on its own.
3. If Docker still cannot confirm it, resume with
   `start --confirm-cleanup RUN_ID` once you are sure. Naming a run that does
   not wait for cleanup is refused with exit code 2.

```console
$ aratest continuous start demo-ara --state-dir state --confirm-cleanup r0000000001
run r0000000001 ended: failed, charged 0.0 USD (measured)
stopping admission: max_runs
stopped: max_runs
```

For any other agent, the service can only see that the worker's process group
is gone; such an agent must clean up its external work inside `run`.

## How results merge

For each family binding, the service checks only the properties whose
relation reads exactly the family's kind of case. Other properties are listed
by `status` as incompatible, not checkable, or duplicate. Cases from one
family are never reinterpreted as another's.

Each processed run gets two checks per property:

- The **per-run** check runs `aratest`'s [`check`](../reference/claims.md) on
  the run's own batch, for `complete` and `incomplete` reports. An
  `incomplete` report has incomplete coverage, so `check` withholds a
  verdict on it.
- The **cumulative** check adds the run's batch to an
  [`Accumulator`](../reference/claims.md) for the property under this binding
  and checks everything added so far. Only `complete` reports are added.

The accumulator's result equals `check` on all added batches joined in order
([Concepts](../concepts.md#accumulation) explains accumulation). Before a batch is added,
each case is renamed `<run_id>/<case_id>`, so cases from different runs never
share an ID. Cases with equal values from different runs are all kept. After
a restart, the service rebuilds the accumulators from processed `complete`
runs in the order their processing finished, so a run processed again after a
crash gets the same cumulative record as the first time.

Each check ends as `holds`, `violated`, `inconclusive`, `no_verdict`, or
`check_error`. `check_error` means the relation refused the cases with a
`ValueError`, or the accumulator refused the batch; any other error from a
relation stops `start` with exit code 3. `failed`, `declined`, and unadopted
runs give no batch, so they can never pass a property or produce a finding.

## Findings and deduplication

Only a `violated` check opens a finding; other outcomes are counted in
`status`. A finding is identified by its scope (`run` or `cumulative`) and a
**finding key**: a SHA-256 digest of the claim ID, the relation kind and
version, the validated domain, the family ID and version, and the validated
family parameters. Witness case IDs are not part of it, because they change
from run to run. Per-run and cumulative findings have different scopes, so
they never merge.

The first violation of a key in a scope opens a finding with a new ID. Each
later violation is added to it as another occurrence. `findings` prints, for
each finding, its ID and scope, the claim, relation kind, and family,
"violated in k of n checked runs" (n counts the checks of that key in that
scope), replay commands for the first and latest records, and the supporting
files of each run that violated it:

```text
<finding_id> [<scope>] claim <claim> <kind> under <family>: violated in <k> of <n> checked runs
  first:  aratest replay <state-dir>/runs/<run_id>/records/<property_key>.json
  latest: aratest replay <state-dir>/runs/<run_id>/records/<property_key>.json
  supporting files: <state-dir>/runs/<run_id>/report.json.support
```

With no findings it prints `no findings`. The support directory holds the
model's code and logs and the agent's
[event export](index.md#the-event-export).

## Records and replay

Every violation is saved as a standard `aratest`
[`CheckRecord`](../reference/records.md):

- a per-run violation under `runs/<run_id>/records/<property_key>.json`,
  where the property key is a digest of the claim, relation kind and version,
  and domain;
- a cumulative violation under `cumulative/<finding_key>/<run_id>.json`,
  holding every case accumulated up to that run.

Records go only into the state directory, never into the ARA or
`.aratest/records/`. A record is never replaced: if a record file already
exists with different content, `start` exits with code 3.

`aratest replay <record>` rechecks a record with only `aratest` and the
relations it names installed; neither `dissclaimer` nor OpenHands is needed.
It exits with 0 when every recomputed check holds and 1 when one is violated;
[the CLI reference](../cli.md#exit-codes) lists the other codes. Findings never change
the exit code of `start`, so to make a CI job fail on findings, run
`aratest replay` on the records.

## Exit codes

`start` exits with:

| Code | When |
|---|---|
| 0 | A normal stop: `budget_exhausted`, `max_runs`, `deadline`, `stop_requested`, `signal`, `no_eligible_binding`, or `budget_breach`. |
| 2 | A usage or configuration error: a missing or invalid option, an unknown agent, claim, or family, an agent configuration the agent refuses, nothing to schedule in a new campaign, a state directory already locked, a changed campaign identity at resume, or `identity_changed` during the session. |
| 3 | `accounting_failed`, `cleanup_unresolved`, or `worker_start_failed`; a relation, family, or agent that cannot be loaded; a corrupt journal or unreadable state; a record conflict; or an internal error. |

When several stop reasons hold, the session keeps the one with the highest
exit code.

`status`, `stop`, and `findings` exit with 2 when the directory is not a
campaign's state directory, and `status` and `findings` exit with 3 when the
journal is corrupt. `stop` exits with 0 and writes nothing when no `start` is
running:

```console
$ aratest continuous stop --state-dir state
no service is running; nothing was written
```

Otherwise `stop` writes a request file under `stop/`. The running `start`
reads it within about a second, journals it, and deletes it.
