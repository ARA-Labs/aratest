"""Agents as the service sees them: lookup, configuration snapshots, usage, and cleanup.

The service talks to an agent only through `ExperimentAgent`,
`CancellableAgent`, and files. The one agent-specific contract is that of
`dissclaimer`'s own `openhands` entry point: per-run budget and wall-time
overrides in its configuration, the host-written `usage.json` it trusts for
charging, and `recover_workspace` for cleanup. Any other agent runs with its
reservation charged in full and process-group cleanup only. Importing this
module imports no OpenHands module.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path
from typing import Final, Literal

import yaml
from packaging.utils import canonicalize_name
from pydantic import JsonValue, ValidationError

from aratest.claims import EntryPointRef
from aratest.experiments import AgentFactory, ExperimentAgent
from aratest.persistence import canonical_json_bytes, sha256_digest
from dissclaimer.agents.openhands import (
    USAGE_FILE,
    WORKSPACE_FILE,
    OpenHandsAgentConfig,
    RuntimeConfig,
    UsageRecord,
    recover_workspace,
)
from dissclaimer.continuous._models import AgentIdentity, RunSettings

OPENHANDS_TARGET: Final[str] = "dissclaimer.agents.openhands:create_agent"
"""The entry-point target whose usage and cleanup contract the service trusts."""

OPENHANDS_DISTRIBUTION: Final[str] = "dissclaimer"
"""The distribution that must declare `OPENHANDS_TARGET` for it to be trusted."""

TIMEOUT_MARGIN_SECONDS: Final[float] = 240.0
"""Run time kept back from the OpenHands wall-clock limit for settling, copying, and removal."""

CANCEL_GRACE_SECONDS: Final[float] = 300.0
"""How long a worker gets between SIGTERM and SIGKILL to stop its agent and clean up."""

type CleanupState = Literal["none", "confirmed", "unresolved"]
"""What the cleanup check found: no external work, removal confirmed, or not confirmed."""


class AgentSetupError(ValueError):
    """An agent configuration the service or the agent's factory refuses (a usage error)."""


def is_trusted(ref: EntryPointRef) -> bool:
    """Whether `ref` is `dissclaimer`'s own OpenHands entry point, whose usage file is trusted."""

    return ref.value == OPENHANDS_TARGET and canonicalize_name(
        ref.distribution
    ) == canonicalize_name(OPENHANDS_DISTRIBUTION)


def read_config_file(path: Path) -> dict[str, object]:
    """The mapping a YAML or JSON configuration file holds; refuse anything else."""

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise AgentSetupError(f"cannot read the agent configuration {path}: {error}") from error
    if document is None:
        return {}
    if not isinstance(document, dict) or not all(isinstance(key, str) for key in document):
        raise AgentSetupError(f"the agent configuration {path} is not a mapping of names")
    return dict(document)


def wall_seconds(run: RunSettings, runtime: RuntimeConfig) -> float:
    """The OpenHands wall-clock limit that fits inside the run timeout, after its margins."""

    return run.run_timeout_seconds - runtime.health_check_timeout_seconds - TIMEOUT_MARGIN_SECONDS


def snapshot(
    ref: EntryPointRef, mapping: Mapping[str, object], run: RunSettings
) -> dict[str, JsonValue]:
    """The validated, secret-free configuration every run of the campaign uses.

    For the trusted OpenHands agent, `budget.max_cost_usd` becomes the run's
    `run_usd` and `budget.max_wall_seconds` the run timeout less the health
    check timeout and `TIMEOUT_MARGIN_SECONDS`; the result is the validated
    `OpenHandsAgentConfig` as JSON. For any other agent it is the mapping
    itself, which must be JSON data. Raise `AgentSetupError` otherwise.
    """

    if not is_trusted(ref):
        try:
            canonical_json_bytes(dict(mapping))
        except (TypeError, ValueError) as error:
            raise AgentSetupError(f"the agent configuration is not JSON data: {error}") from error
        return copy.deepcopy(dict(mapping))  # type: ignore[arg-type]
    updated: dict[str, object] = copy.deepcopy(dict(mapping))
    try:
        runtime = RuntimeConfig.model_validate(updated.get("runtime"))
    except ValidationError as error:
        raise AgentSetupError(f"invalid OpenHands runtime configuration: {error}") from None
    wall = wall_seconds(run, runtime)
    if wall <= 0:
        raise AgentSetupError(
            f"--run-timeout {run.run_timeout_seconds:g} s leaves no OpenHands working time: it "
            f"must exceed the health check timeout ({runtime.health_check_timeout_seconds:g} s) "
            f"plus {TIMEOUT_MARGIN_SECONDS:g} s"
        )
    budget = updated.get("budget")
    budget_mapping: dict[str, object] = dict(budget) if isinstance(budget, Mapping) else {}
    budget_mapping["max_cost_usd"] = float(run.run_usd)
    budget_mapping["max_wall_seconds"] = wall
    updated["budget"] = budget_mapping
    try:
        validated = OpenHandsAgentConfig.model_validate(updated)
    except ValidationError as error:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in item['loc']) or 'config'}: {item['msg']}"
            for item in error.errors(include_input=False, include_url=False, include_context=False)
        )
        raise AgentSetupError(f"invalid OpenHands agent configuration: {problems}") from None
    dumped: dict[str, JsonValue] = validated.model_dump(mode="json")
    return dumped


def config_digest(config: Mapping[str, JsonValue]) -> str:
    """The SHA-256 of the configuration snapshot's canonical JSON."""

    return sha256_digest(canonical_json_bytes(dict(config)))


def identity(name: str, ref: EntryPointRef, config: Mapping[str, JsonValue]) -> AgentIdentity:
    """The identity of agent `name`: its entry point, distribution version, and configuration."""

    try:
        version = metadata.version(ref.distribution)
    except metadata.PackageNotFoundError:
        version = "unknown"
    return AgentIdentity(
        name=name,
        entry_point=ref.value,
        distribution=ref.distribution,
        distribution_version=version,
        config_sha256=config_digest(config),
    )


def build(factory: AgentFactory, config: Mapping[str, JsonValue]) -> ExperimentAgent:
    """The agent `factory` builds from `config`; building runs nothing billable.

    Raise `AgentSetupError` naming the factory's error type when it refuses.
    """

    try:
        return factory(dict(config))
    except Exception as error:
        raise AgentSetupError(
            f"the agent refused its configuration ({type(error).__name__}): {error}"
        ) from error


def read_usage(run_directory: Path) -> tuple[UsageRecord | None, bool]:
    """The host-written usage of a run, and whether a usage file exists but is invalid."""

    try:
        text = (run_directory / USAGE_FILE).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, False
    except (OSError, UnicodeDecodeError):
        return None, True
    try:
        return UsageRecord.model_validate_json(text), False
    except ValidationError:
        return None, True


def workspace_present(run_directory: Path) -> bool:
    """Whether the agent recorded a workspace (it may have started a container)."""

    return (run_directory / WORKSPACE_FILE).exists()


def cleanup(trusted: bool, run_directory: Path) -> tuple[CleanupState, str]:
    """Reconcile the external work of an ended run, and say whether it is settled.

    For the trusted OpenHands agent this is `recover_workspace`: no record
    means no container was started; a `removed` record is settled; anything
    else, including a record that cannot be read, is unresolved. Another
    agent's external work is its own concern once its process group is gone.
    """

    if not trusted:
        return "none", ""
    try:
        record = recover_workspace(run_directory)
    except Exception as error:
        return "unresolved", f"workspace recovery failed ({type(error).__name__})"
    if record is None:
        return "none", ""
    if record.phase == "removed":
        return "confirmed", ""
    return "unresolved", f"workspace {record.phase}: {record.detail or 'removal not confirmed'}"
