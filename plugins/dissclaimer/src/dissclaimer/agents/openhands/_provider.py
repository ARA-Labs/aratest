"""The provider environment the OpenHands agent requires, and the error for a bad configuration."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from dissclaimer.agents.openhands._config import (
    CacheMount,
    CredentialSafety,
    SubscriptionCredentialSafety,
)


class AgentConfigError(ValueError):
    """The agent configuration or its provider environment is unusable or unsafe.

    The message names the problem and never repeats a configured value, so
    it cannot echo a secret.
    """


def require_subscription_endpoint(
    credential_safety: CredentialSafety | SubscriptionCredentialSafety,
    base_url: str | None,
) -> None:
    """Reject any subscription route other than the operator's exact endpoint pin."""

    if (
        isinstance(credential_safety, SubscriptionCredentialSafety)
        and base_url != credential_safety.subscription_base_url
    ):
        raise AgentConfigError("the provider BASE_URL does not match the subscription endpoint")


def cache_volumes(mounts: tuple[CacheMount, ...], *, protected: tuple[Path, ...]) -> list[str]:
    """Docker `--volume` values for `mounts`, after checking each host directory.

    Each must be an existing directory that is not a symlink. It must not
    contain, or lie inside, a protected path such as the ARA or the run
    directory, because model-written code can write anything into a cache.
    """

    guarded = tuple(path.resolve() for path in protected)
    volumes: list[str] = []
    for mount in mounts:
        host = Path(mount.host_path)
        if host.is_symlink() or not host.is_dir():
            raise AgentConfigError(
                "a cache host directory is missing, not a directory, or a symlink"
            )
        resolved = host.resolve()
        if any(resolved.is_relative_to(path) or path.is_relative_to(resolved) for path in guarded):
            raise AgentConfigError("a cache host directory overlaps the ARA or the run directory")
        volumes.append(f"{resolved}:{mount.container_path}")
    return volumes


def require_provider(
    env_prefix: str,
    environ: Mapping[str, str],
    *,
    credential_safety: CredentialSafety | SubscriptionCredentialSafety,
) -> str:
    """The API key in `environ`, after validating the provider authorization.

    MODEL and API_KEY must be explicit; AUTH_TYPE must be api_key. Subscription
    keys additionally require the exact authorized BASE_URL, never a fallback.
    """

    if environ.get(f"{env_prefix}MODEL", "").strip() == "":
        raise AgentConfigError(f"{env_prefix}MODEL is not set; the agent has no default model")
    key = environ.get(f"{env_prefix}API_KEY", "")
    if key.strip() == "":
        raise AgentConfigError(
            f"{env_prefix}API_KEY is not set; an explicitly authorized key is required"
        )
    if environ.get(f"{env_prefix}AUTH_TYPE", "api_key") != "api_key":
        raise AgentConfigError(f"{env_prefix}AUTH_TYPE must be api_key")
    require_subscription_endpoint(credential_safety, environ.get(f"{env_prefix}BASE_URL"))
    return key
