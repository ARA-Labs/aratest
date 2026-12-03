# dissclaimer

`dissclaimer` is an optional plugin for `aratest`. It adds three things:

- **The `openhands` experiment agent**, registered in the `aratest.agents`
  entry-point group. Given an [experiment request](../guide/experiments.md),
  it runs the experiment in a fresh OpenHands Docker container, where a
  language model writes and runs its own code. Code on the host then checks
  the model's draft report and publishes the final report.
- **The `aratest continuous` command**, registered in the `aratest.commands`
  entry-point group. It keeps an agent producing new cases for an ARA's
  claims and saves every violation as a record that plain `aratest replay`
  can recheck. See [Continuous testing](continuous.md).
- **An agent skill named `aratest`** that tells a coding agent how to use
  `aratest test`, `aratest continuous`, and `aratest replay`. See
  [The aratest skill](#the-aratest-skill).

`aratest` never needs this package: `aratest test` and `aratest replay`
behave the same with or without it. [Extending aratest](../extending.md)
describes how `aratest` finds plugins.

## Install

```bash
pip install \
  "git+https://github.com/ARA-Labs/aratest.git@v0.1.3" \
  "git+https://github.com/ARA-Labs/aratest.git@v0.1.3#subdirectory=plugins/dissclaimer"
```

The packages are not on PyPI, so name both. The plugin pins `aratest`
to its own version and pins `openhands-sdk`, `openhands-tools`, and
`openhands-workspace` to exactly 1.50.1. Like `aratest`, it needs Python
3.12. Once it is installed, `continuous` appears in `aratest --help`.

## The API key is exposed to code the model writes

!!! danger "Use a dedicated, capped key"
    OpenHands copies the agent's settings, **including the provider API key**,
    into the container where the model's code runs. That code can read the
    key. The container has network access, so the code can also send the key
    anywhere. Nothing in this package hides or proxies the key, and the run's
    cost accounting cannot see money spent with a stolen key.

    Only use a key, or an account, that:

    - is used for nothing else and has no other privileges;
    - has a spending cap that **the provider enforces**, no higher than the
      amount you are willing to lose;
    - you revoke or rotate after any suspected exposure.

The agent refuses to start unless its configuration holds a
`credential_safety` section: your statement that you understand this
exposure, which key you use (by a name, never the key itself), and the
spending cap or quota the provider enforces on it. The agent cannot check the
provider's settings; the statement is yours.

The agent server inside the container listens on a host port that Docker
publishes on `127.0.0.1` only. Each run gives the server a fresh
authentication key. The host screens published reports, supporting files,
and the event export for both the provider key and that server key.

## Requirements

- **Docker** on the host, with the `docker` command on `PATH` for the user
  that runs the agent.
- **An agent-server image pinned by digest**, in the form
  `ghcr.io/openhands/agent-server@sha256:<64 hex digits>`. A tag is
  refused. Use the image that matches the pinned SDK (for example the digest
  of `ghcr.io/openhands/agent-server:1.50.1-python`).
- **A model and key in the environment.** The model name, API key, and base
  URL come only from environment variables under a prefix that defaults to
  `LLM_`: `LLM_MODEL`, `LLM_API_KEY`, `LLM_BASE_URL`, and the other `LLM_*`
  settings OpenHands reads. `LLM_MODEL` and `LLM_API_KEY` must be set; there
  is no default model. `LLM_AUTH_TYPE`, if set, must be `api_key`. The agent
  does not read `.env` files.
- **GPUs (optional).** Set `runtime.enable_gpu: true` to pass GPUs into the
  container with Docker's `--gpus`, which needs the NVIDIA container runtime
  on the host. Without `runtime.gpu_devices` the container sees every GPU;
  list host GPU indices, for example `gpu_devices: [2, 3]`, to give it only
  those.

To reuse credentials named `OPENAI_API_KEY` and `OPENAI_BASE_URL`, set
`llm.env_prefix: OPENAI_` and also set `OPENAI_MODEL`.

## Configure the agent

[`create_agent(config)`](../reference/dissclaimer.md) is the factory the
entry point names. It validates a plain mapping as an `OpenHandsAgentConfig`
and returns an `OpenHandsAgent`. Building an agent starts nothing: no Docker
command, no image pull, and no model call. This example builds one with a
dummy key, then shows three refusals:

```python
from dissclaimer.agents.openhands import AgentConfigError, create_agent

config = {
    "runtime": {"server_image": "ghcr.io/openhands/agent-server@sha256:" + "0" * 64},
    "budget": {"max_cost_usd": 2.0, "max_iterations": 200, "max_wall_seconds": 3600},
    "output_limits": {
        "max_report_bytes": 1_000_000,
        "max_archive_bytes": 50_000_000,
        "max_support_bytes": 50_000_000,
        "max_support_files": 500,
    },
    "credential_safety": {
        "exposure_acknowledged": True,
        "key_identifier": "project-key-07",
        "provider_cap_usd": 20.0,
        "cap_reset_period": "monthly",
        "cap_evidence": "provider console screenshot, ticket OPS-123",
    },
}

agent = create_agent(config)
print("built:", type(agent).__name__, agent.config.budget.max_cost_usd)

for name, changed in {
    "tag": {**config, "runtime": {"server_image": "ghcr.io/openhands/agent-server:latest"}},
    "over cap": {**config, "budget": {"max_cost_usd": 50.0}},
    "no attestation": {k: v for k, v in config.items() if k != "credential_safety"},
}.items():
    try:
        create_agent(changed)
    except AgentConfigError as error:
        print(f"{name}: {error}")
```

Run with `LLM_MODEL=example/model LLM_API_KEY=not-a-real-key`, it prints:

```text
built: OpenHandsAgent 2.0
tag: invalid OpenHands agent configuration: runtime.server_image: Value error, must pin the image by digest (repository@sha256:...), not by a tag
over cap: invalid OpenHands agent configuration: config: Value error, budget.max_cost_usd exceeds credential_safety.provider_cap_usd
no attestation: invalid OpenHands agent configuration: credential_safety: Field required
```

Without `LLM_MODEL` in the environment, `create_agent` raises
`AgentConfigError: LLM_MODEL is not set; the agent has no default model`. A
configuration that contains the value of the API key anywhere is refused
with `the configuration holds the API key; keep secrets in the environment`.
Error messages never repeat a configured value.

### Configuration reference

Every section refuses unknown keys. `runtime`, `budget`, `output_limits`, and
`credential_safety` are required; `llm` is optional.

| Field | Default | Meaning |
|---|---|---|
| `llm.env_prefix` | `LLM_` | Prefix of the provider environment variables. Upper-case letters, digits, and `_`. |
| `llm.capability_overrides` | `{}` | Nonsecret model capability settings passed to the OpenHands SDK, such as `supports_vision: true` for a model the SDK does not know. |
| `runtime.server_image` | required | The agent-server image, pinned by `sha256` digest. |
| `runtime.platform` | `linux/amd64` | `linux/amd64` or `linux/arm64`. |
| `runtime.enable_gpu` | `false` | Pass GPUs into the container. |
| `runtime.gpu_devices` | unset (all GPUs) | Host GPU indices the container may use. Needs `enable_gpu`; no index twice. |
| `runtime.network` | Docker's default bridge | An existing Docker network. `host` and `none` are refused. |
| `runtime.cache_mounts` | none | Host directories shared with every run; see [Sharing caches between runs](#sharing-caches-between-runs). |
| `runtime.enable_terminal` | `true` | Give the model OpenHands' default command tools. |
| `runtime.enable_browser` | `true` | Give the model browser tools. Must be `false` when `enable_terminal` is `false`. |
| `runtime.health_check_timeout_seconds` | `300` | How long the agent server may take to become healthy. |
| `runtime.launch_timeout_seconds` | `60` | How long the `docker run` that creates the container may take. |
| `runtime.server_request_timeout_seconds` | `10` | How long connecting to the agent server and sending it a request may take. |
| `runtime.removal_confirm_seconds` | `30` | How long a run waits for Docker to confirm that its container is gone. |
| `runtime.tmpfs_size_mb` | `1024` | Size of the container's private `/tmp` (1 to 4096 MiB). |
| `runtime.shm_size_mb` | unset (Docker's 64 MiB) | Size of `/dev/shm`. PyTorch data loaders with worker processes need more than 64 MiB. |
| `budget.max_cost_usd` | unset | Per-run cost limit in USD. Required, and at most `credential_safety.provider_cap_usd`, for metered keys. |
| `budget.max_iterations` | `500` | Agent steps before OpenHands stops the conversation. |
| `budget.max_wall_seconds` | `3600` | Wall-time limit of a run, counted from the start of `run`, container start included. |
| `budget.max_accounting_staleness_seconds` | `30` | A cost reading older than this stops the run with accounting unknown. |
| `budget.poll_interval_seconds` | `2` | How often usage is read. Must be below the staleness limit. |
| `output_limits.max_report_bytes` | required | Size limit of the draft report copied out of the container. |
| `output_limits.max_archive_bytes` | required | Size limit of the supporting-file archive as copied out. |
| `output_limits.max_support_bytes` | required | Total size limit of the unpacked supporting files. |
| `output_limits.max_support_files` | required | Number limit of the unpacked supporting files. |
| `output_limits.max_event_log_bytes` | `10000000` | Size limit of the [event export](#the-event-export), separate from the supporting-file limits. |
| `credential_safety` | required | Your statement about the key; see below. |

`credential_safety` has two forms. For a **metered** key (the default), the
run is billed per request:

| Field | Meaning |
|---|---|
| `billing_mode` | `metered` (may be left out). |
| `exposure_acknowledged` | Must be `true`. |
| `key_identifier` | A name for the key, such as a label in the provider console. Never the key. |
| `provider_cap_usd` | The spending cap the provider enforces on the key. |
| `cap_reset_period` | When the cap resets, for example `monthly`. |
| `cap_evidence` | Where your evidence of the cap is, for example a ticket. |

For a **subscription** key, restricted to one endpoint with a quota instead
of a per-request bill, `budget.max_cost_usd` may be left unset:

| Field | Meaning |
|---|---|
| `billing_mode` | `subscription`. |
| `exposure_acknowledged` | Must be `true`. |
| `key_identifier` | A name for the key. |
| `subscription_base_url` | The exact HTTPS endpoint. `LLM_BASE_URL` must equal it, or the agent refuses to run. |
| `quota_evidence` | Where your evidence of the quota is. |
| `quota_reset_period` | When the quota resets. |

With a subscription key the agent trusts token counts, never SDK dollar
estimates. It makes one SDK attempt per request and turns off OpenHands'
conversation summarizer, so every request leaves a usage receipt.

### Tool selection

With `enable_terminal` left at `true`, the model gets OpenHands' default
agent and its command tools. Set both `enable_terminal` and
`enable_browser` to `false` for a task that only reads and writes files: the
model then gets the file editor and the finish tool, with no command,
browser, or network-fetch tool. This does not change the container's network
or the key's exposure: the server still talks to the provider and still holds
the key.

### Sharing caches between runs

Each run starts in a fresh container, so without a cache it reinstalls its
environment and downloads data and weights again. `runtime.cache_mounts`
shares host directories with every run:

```yaml
runtime:
  cache_mounts:
    - {name: hf, host_path: /data/dissclaimer-cache/hf, env_var: HF_HOME}
    - {name: pip, host_path: /data/dissclaimer-cache/pip, env_var: PIP_CACHE_DIR}
    - {name: torch, host_path: /data/dissclaimer-cache/torch, env_var: TORCH_HOME}
```

Each entry is mounted read-write at `/cache/<name>`. When `env_var` is set,
the container exports it with that path, so tools that read the variable use
the cache without being told. The model is also told about each cache.

- `name` uses `a-z`, `0-9`, `-`, and `_`. `host_path` is a normalized
  absolute path. Names, host directories, and variables must be distinct, and
  no host directory may contain another.
- `SESSION_API_KEY` and variables that start with the provider prefix are
  refused.
- A run is refused before it starts when a host directory is missing, is a
  symlink, or overlaps the ARA or the run's output directory.
- The agent-server image runs as its own non-root user. Make each host
  directory writable by that user.
- A cache is shared state: code from one run can change what a later run
  sees. Fill it with datasets and weights before a campaign starts, and
  record what it held when a result needs to be reproduced.

## What a run does

`agent.run(request)` runs one experiment request. Before anything starts it
refuses an output path that is unusable or already taken, a report named
`usage.json` or `workspace.json`, an ARA that cannot be mounted safely (for
example one that contains your home directory, the Docker socket, or a socket
file), an output schema with a `$ref` outside its own `$defs`, and a cache
directory that fails the checks above. Nothing is fetched over the network to
check the schema.

The run then:

1. Starts a fresh container from the pinned image. The ARA is mounted
   read-only at `/ara`, and only the configured caches are mounted beside it.
   No host environment variable is forwarded. `workspace.json` records the
   container as soon as Docker creates it, before any model call.
2. Sets the conversation to run without confirmation prompts, then sends the
   model fixed instructions, the request's task, and the report schema. The
   model writes its report as JSON to `/workspace/aratest-output/report.json`
   and its code, logs, and other files under
   `/workspace/aratest-output/support/`. The instructions also state the
   run's resources: its wall-time limit, how many GPUs it sees, and each
   cache.
3. Reads cost and token usage every `poll_interval_seconds` and applies the
   [budget limits](#budget-limits-are-scheduling-limits-not-hard-caps).
4. When a limit stops the run, interrupts the conversation and waits at most
   120 seconds for remote work to stop.
5. Collects the conversation's events for the
   [event export](#the-event-export), waiting at most 30 seconds, then
   closes the conversation.
6. Freezes the container with `docker pause`, copies out the report and the
   support directory within the byte limits, force-removes the container,
   and asks Docker to confirm it is gone.
7. Checks the draft report on the host and publishes the final report.

The host treats everything copied out of the container as untrusted data. It
accepts only regular files and directories with plain relative names, within
the file and byte limits, and never runs or imports them. A draft that is not
strict JSON, does not match the request's schema, or is not a valid
[`ExperimentReport`](../reference/experiments.md) is not used. The host
computes the SHA-256 of every supporting file itself. A report whose text
contains the API key is replaced by a `failed` report that repeats none of
it.

How the run stopped decides the final report:

| How the run stopped | Final report |
|---|---|
| The model finished on its own | The draft as written, if it is usable. |
| Cost, iteration, or wall-time limit | A draft with cases becomes `incomplete`, reason `budget_exhausted`, with incomplete coverage. |
| Cancelled, the provider rejected a request, or the conversation failed | A draft with cases becomes `incomplete`, reason `gave_up`. |
| The container never started | `failed`, reason `environment_unbuildable`. |
| Any stop with usage accounting that cannot be trusted | `failed`, reason `gave_up`; its cases are kept for inspection only, marked incomplete. |
| No usable draft | `failed`, with the stop's reason, or `gave_up` after the model finished on its own. |

A stopped run never keeps the status `complete`. A `declined` draft, or one
without cases, after a stop becomes `failed`. How reports, coverage, and
statuses feed into `aratest` is described in
[Experiments](../guide/experiments.md).

## Budget limits are scheduling limits, not hard caps

After every poll the agent stops the run when one of these holds, checked in
this order:

1. Usage accounting cannot be trusted. A metered run needs a fresh, finite,
   nonnegative, nondecreasing USD cost, and refuses tokens spent at zero
   cost (the SDK has no price for the model). A subscription run needs
   fresh, nondecreasing token counts and complete receipts. A reading is
   fresh when it is younger than `max_accounting_staleness_seconds`.
2. Cancellation was requested.
3. A metered run's cost reached `max_cost_usd`.
4. The wall time reached `max_wall_seconds`.

OpenHands itself stops the conversation after `max_iterations` steps.

These limits act on readings taken every few seconds. A request already in
flight can leave the measured cost above `max_cost_usd`; the agent records
that cost and the overshoot without clamping them. The spending cap the
provider enforces on the key is the only financial hard limit.

The wall-time limit counts from the start of `run`, so container start and
health checks use it up too. Stopping, event collection, copying files out,
and confirming removal have their own short allowances after it, so a run's
recorded time can exceed `max_wall_seconds`.

## What a run writes

The run directory is the parent of `request.output_path` and must belong to
this run alone. The agent writes only these files there, and never writes
into the ARA:

| File | What it holds |
|---|---|
| the report, at `request.output_path` | The final `ExperimentReport`. |
| `<report name>.support/` | The supporting files the report lists, as the host unpacked them, and the host's `openhands-events.jsonl`. |
| `usage.json` | The run's usage, written once by the host. |
| `workspace.json` | The container's state, rewritten as it starts, runs, and is removed. |

A private staging directory is also created there and removed before `run`
returns. Neither `usage.json` nor `workspace.json` is copied from the model's
output.

`usage.json` holds `accounting` (`measured`, `subscription`, or `unknown`),
`cost_usd`, `max_cost_usd`, `overshoot_usd`, `tokens`, `wall_seconds`,
`stop` (how the session ended, for example `finished`, `cost_exhausted`, or
`workspace_start_failed`), and `detail`. Subscription and unknown records
leave `cost_usd` and `overshoot_usd` empty; a subscription record may carry
`native_cost_estimate_usd`, an SDK estimate that is not a bill.

`workspace.json` holds `phase` (`starting`, `running`, `removed`, or
`unresolved`), the `container_id` once known, the generated
`container_name`, the `image`, `updated_at`, a `detail`,
`confirmation_policy`, and `event_log`, the record of the event export.

### The event export

After the run stops, the host exports the OpenHands conversation's events to
`<report name>.support/openhands-events.jsonl`, one JSON object per line. The
host writes this file; a model file of the same name is refused, and the
report never lists the export among its `supporting_files`.

!!! warning "A diagnostic, not an audit log"
    The events come from an agent server inside the container, where the
    model's code runs, and the SDK merges and reorders some of them. Use the
    file to see what the model did, not as evidence.

Collection is best effort and takes at most 30 seconds. Every event is
screened for the API key, including inside JSON escapes; if the key appears
anywhere, no file is written. The file keeps the longest run of leading
events that fits in `max_event_log_bytes`. `event_log` in `workspace.json`
says what happened:

| Field | Meaning |
|---|---|
| `status` | `published`: the file is in the support directory. `staged`: prepared but not yet confirmed published. `withheld`: the key was found, so there is no file. `unavailable`: no copy of the events could be prepared. `publish_failed`: prepared, but not linked into the support directory. |
| `refresh` | What the request for the remaining events did: `returned`, `failed`, `timed_out`, or `not_attempted`. |
| `source` | Which copy was exported: `cached` or `after_refresh`. |
| `events_seen`, `events_written` | Events in the exported copy, and those that fit. Fewer written than seen means the file was cut short. |
| `bytes`, `sha256` | The size and digest of the file. |
| `detail` | Fixed reason codes and exception type names. |

A withheld, unavailable, or shortened export changes neither the report nor
its accounting.

## Unsettled runs

Every outcome of the experiment itself, including a container that never
started and a draft that could not be used, ends as a published report, and
`run` returns its path.

`run` raises `OperationalFailure` when the run is not settled: usage
accounting stayed unknown, container removal was not confirmed, or a host
file could not be written. It raises after publishing the report when it
can. The exception carries `report_path` (or `None`), `accounting`,
`cleanup`, and `host_errors`. Treat such a run as possibly still spending:
for a metered key, count at least the whole `max_cost_usd` as spent, and
check the provider's usage.

`recover_workspace(run_directory)` cleans up after an interrupted run. When
`workspace.json` names a container that may still exist, it force-removes
it and rewrites the record as `removed` once Docker confirms, or as
`unresolved` otherwise. It returns the record now on disk, or `None` when the
run never wrote one:

```python
import tempfile
from pathlib import Path

from dissclaimer.agents.openhands import recover_workspace

with tempfile.TemporaryDirectory() as run_directory:
    print(recover_workspace(Path(run_directory)))
```

This prints `None`, because the directory has no `workspace.json`.

`OpenHandsAgent.request_cancel()` asks a running `run` to stop. It only sets
a flag, so it is safe to call from another thread or a signal handler. The
run stops at its next poll and still publishes a report. The request is
sticky: a later `run` on the same agent stops at its first poll. The
`CancellableAgent` protocol in `dissclaimer.agents` describes this method for
any agent.

## Other interfaces

`dissclaimer.agents.openhands` also exposes two lower-level entry points,
documented in the [API reference](../reference/dissclaimer.md):

- `run_structured_task(request, config)` runs any task that returns a JSON
  object in the same kind of container, with the same configuration, limits,
  and unsettled-run rules, without an experiment family. Before execution it
  refuses inputs that contain the API key or common credential files
  (`.env`, `.netrc`, SSH keys, `*.pem`, and similar). That check is a
  filename and known-key policy, not a general secret scanner.
- `run_bounded_response(request, receipt_directory=...)` sends one model
  request with explicit model, endpoint, size, output-token, and time limits,
  and no tool execution. Its receipt directory makes sure a request is never
  sent twice, even after a crash.

## The aratest skill

The wheel ships an agent skill named `aratest`. It tells a coding agent to:

1. Stop if the ARA has no `aratest/spec.yaml`, and never write one.
2. Run `aratest test` and summarize violations, undecided properties, and
   undeclared claims.
3. Only when you ask for fresh experiments: propose a per-run and a total
   budget, wait for you to confirm them, then run `aratest continuous start`.
4. Replay each finding with `aratest replay` and point to the run's
   supporting files.
5. Never write into the ARA.

To install it, copy its directory into your skills directory. This example
copies it into a temporary home directory:

```python
import shutil
import tempfile
from importlib.resources import as_file, files
from pathlib import Path

with (
    tempfile.TemporaryDirectory() as home,
    as_file(files("dissclaimer") / "skill" / "aratest") as skill,
):
    target = Path(home) / ".claude" / "skills" / "aratest"
    shutil.copytree(skill, target)
    print(sorted(path.name for path in target.iterdir()))
```

It prints `['SKILL.md']`. For a real install, use
`Path.home() / ".claude" / "skills" / "aratest"` as the target.

## Limitations

- The API key is readable by the model's code. A provider-enforced cap on a
  dedicated key is the only protection against misuse of a leaked key, and
  the agent cannot check that the cap exists.
- Budget limits are checked every few seconds, so a run can overspend
  `max_cost_usd` by what requests in flight cost.
- The agent runs its containers through the local `docker` command; there is
  no other sandbox backend.
- A shared cache is writable by every run, so one run can affect the next.
- The event export can be incomplete and comes from inside the container;
  it is not an audit log.
- Container start, image pulls, and environment setup count against the
  run's wall-time limit.
