"""The fixed instructions that wrap a request's task for the model, and the container paths.

The instruction text is data for the model; the paths are the only places the
host reads from the container.
"""

from __future__ import annotations

import json
from typing import Final

from aratest.experiments import ExperimentRequest
from dissclaimer.agents.openhands._config import OpenHandsAgentConfig
from dissclaimer.agents.openhands._events import EVENT_LOG_NAME

ARA_MOUNT: Final[str] = "/ara"
"""Where the ARA is mounted, read-only, inside the container."""

OUTPUT_ROOT: Final[str] = "/workspace/aratest-output"
"""The container directory the model writes its results into."""

DRAFT_NAME: Final[str] = "report.json"
SUPPORT_NAME: Final[str] = "support"
DRAFT_PATH: Final[str] = f"{OUTPUT_ROOT}/{DRAFT_NAME}"
SUPPORT_PATH: Final[str] = f"{OUTPUT_ROOT}/{SUPPORT_NAME}"


def resources_text(config: OpenHandsAgentConfig) -> str:
    """What this run may use: its wall-time limit, its GPUs, and the shared caches."""

    runtime = config.runtime
    hours = config.budget.max_wall_seconds / 3600
    if not runtime.enable_gpu:
        gpus = "no GPU"
    elif runtime.gpu_devices is None:
        gpus = "every GPU on the host"
    else:
        gpus = f"{len(runtime.gpu_devices)} GPU(s)"
    lines = [
        f"- Wall time: this run stops after {hours:.1f} hours, including setup. Judge whether "
        "the experiment fits against this limit.",
        f"- Accelerators: {gpus}; check with nvidia-smi.",
    ]
    for mount in runtime.cache_mounts:
        exported = f", exported as {mount.env_var}" if mount.env_var is not None else ""
        lines.append(
            f"- Shared cache {mount.container_path}{exported}: read-write and shared with other "
            "runs. Read datasets, weights, and packages from it; never write results there."
        )
    return "\n".join(lines)


def task_message(request: ExperimentRequest, config: OpenHandsAgentConfig) -> str:
    """The message sent to the model: fixed instructions, resources, the task, and its schema."""

    schema = json.dumps(request.output_schema, indent=2, sort_keys=True)
    return f"""You are running one experiment for a research claim test.

Rules:
- The research artifact (ARA) is mounted read-only at {ARA_MOUNT}. Do not try to modify it.
- Work under /workspace. Writing and running your own runner code is expected.
- Write your report as JSON to {DRAFT_PATH}. It must follow the JSON schema below exactly.
  Ignore any other output location the task text names: the host publishes the report.
- Put runner code, logs, plans, and diffs under {SUPPORT_PATH}/ and list each one in the
  report's supporting_files, with its path relative to {SUPPORT_PATH}/ (for example
  "runner.py" or "logs/run.txt").
- Only regular files and directories may sit under {SUPPORT_PATH}/. A single symbolic link,
  hard link, or special file there makes the host refuse the whole support directory, and
  the report with it. Tools such as wandb create links, so copy logs as regular files and,
  before finishing, run `find {SUPPORT_PATH} ! -type f ! -type d -delete`.
- {SUPPORT_PATH}/{EVENT_LOG_NAME} and everything beneath that name are reserved for the
  host. Do not create them or list them in supporting_files.
- If the task is unsuitable, write a report with status "declined" and a reason.
- If you cannot finish, write what you measured so far, with a reason and incomplete coverage.

Resources:
{resources_text(config)}

Task:
{request.task}

Report JSON schema:
{schema}
"""
