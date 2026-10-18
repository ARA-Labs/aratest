"""`create_agent`: the `aratest.agents` entry point that builds the OpenHands agent.

It validates the configuration mapping and the provider environment, and
refuses an unsafe configuration before anything starts: no Docker command,
image pull, or model call happens here.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from pydantic import ValidationError

from dissclaimer.agents.openhands._agent import OpenHandsAgent
from dissclaimer.agents.openhands._config import OpenHandsAgentConfig
from dissclaimer.agents.openhands._provider import AgentConfigError, require_provider


def _describe(error: ValidationError) -> str:
    problems = [
        f"{'.'.join(str(part) for part in item['loc']) or 'config'}: {item['msg']}"
        for item in error.errors(include_input=False, include_url=False, include_context=False)
    ]
    return "; ".join(problems)


def create_agent(config: Mapping[str, object], /) -> OpenHandsAgent:
    """The OpenHands agent configured by `config`; an `AgentFactory` for `aratest.agents`.

    `config` is validated as an `OpenHandsAgentConfig`. Raise
    `AgentConfigError` for an invalid mapping, an image not pinned by
    digest, an unsafe network, a run budget above the provider cap, a
    missing credential-safety attestation, a missing model or key in the
    environment, a non-key authentication type, or a configuration that
    holds the API key itself.
    """

    try:
        parsed = OpenHandsAgentConfig.model_validate(dict(config))
    except ValidationError as error:
        raise AgentConfigError(
            f"invalid OpenHands agent configuration: {_describe(error)}"
        ) from None
    key = require_provider(
        parsed.llm.env_prefix, os.environ, credential_safety=parsed.credential_safety
    )
    if key in parsed.model_dump_json():
        raise AgentConfigError(
            "the configuration holds the API key; keep secrets in the environment"
        )
    return OpenHandsAgent(parsed)
