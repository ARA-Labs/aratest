"""The OpenHands agent's configuration: provider, runtime, budget, output limits, credential gate.

Every model is frozen and refuses unknown keys. Secrets never appear here:
the model name, API key, and base URL come from the environment through
`LLM.load_from_env`, under `LlmConfig.env_prefix`.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, Final, Literal, Self
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, StrictStr, model_validator

PlatformName = Literal["linux/amd64", "linux/arm64"]
"""A container platform the agent server image is published for (OpenHands `PlatformType`)."""

BillingMode = Literal["metered", "subscription"]
"""The provider authorization and accounting basis for a native run."""

_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_SHA256_LENGTH: Final[int] = 64
_ENV_PREFIX_CHARACTERS: Final[frozenset[str]] = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")
_REFERENCE_CHARACTERS: Final[frozenset[str]] = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789._-/:@"
)
_NETWORK_CHARACTERS: Final[frozenset[str]] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
)
_UNSAFE_NETWORKS: Final[frozenset[str]] = frozenset({"host", "none"})
_CACHE_NAME_CHARACTERS: Final[frozenset[str]] = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")
_HOST_PATH_FORBIDDEN: Final[frozenset[str]] = frozenset(":,")
CACHE_ROOT: Final[str] = "/cache"
"""The container directory under which every shared cache is mounted."""


def _nonblank(value: str) -> str:
    if value.strip() == "":
        raise ValueError("must not be blank")
    return value


def _env_prefix(value: str) -> str:
    if value == "" or not set(value) <= _ENV_PREFIX_CHARACTERS or value[0].isdigit():
        raise ValueError("must be an environment-variable prefix of A-Z, 0-9, and '_'")
    return value


def _image_digest(value: str) -> str:
    """`value` when it names an image by an immutable digest: `repository@sha256:<64 hex>`."""

    repository, separator, digest = value.partition("@")
    if separator == "":
        raise ValueError("must pin the image by digest (repository@sha256:...), not by a tag")
    if repository == "" or repository[0] in "-./:" or not set(repository) <= _REFERENCE_CHARACTERS:
        raise ValueError("the image repository is not a plain image reference")
    algorithm, colon, hex_digest = digest.partition(":")
    if (
        algorithm != "sha256"
        or colon == ""
        or len(hex_digest) != _SHA256_LENGTH
        or not set(hex_digest) <= _HEX_DIGITS
    ):
        raise ValueError("the image digest must be sha256: followed by 64 lowercase hex digits")
    return value


def _network(value: str) -> str:
    if value == "" or value[0] == "-" or not set(value) <= _NETWORK_CHARACTERS:
        raise ValueError("must be a plain Docker network name")
    if value in _UNSAFE_NETWORKS:
        raise ValueError(
            f"network {value!r} is refused: 'host' shares the host network and 'none' "
            "removes the network access the agent requires"
        )
    return value


def _cache_name(value: str) -> str:
    if value == "" or value[0] in "-_" or not set(value) <= _CACHE_NAME_CHARACTERS:
        raise ValueError("must be a cache name of a-z, 0-9, '-' and '_'")
    return value


def _host_directory(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or str(path) != value
        or value == "/"
        or ".." in path.parts
        or any(character in _HOST_PATH_FORBIDDEN or character.isspace() for character in value)
    ):
        raise ValueError(
            "must be a normalized absolute host directory without ':', ',', or whitespace"
        )
    return value


def _env_name(value: str) -> str:
    if value == "" or not set(value) <= _ENV_PREFIX_CHARACTERS or value[0].isdigit():
        raise ValueError("must be an environment-variable name of A-Z, 0-9, and '_'")
    if value == "SESSION_API_KEY":
        raise ValueError("SESSION_API_KEY is reserved for the server's own authentication")
    return value


def _https_endpoint(value: str) -> str:
    endpoint = urlsplit(value)
    if (
        endpoint.scheme != "https"
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
        or any(character.isspace() for character in value)
    ):
        raise ValueError("must be an exact HTTPS endpoint without credentials, query or fragment")
    _ = endpoint.port
    return value


type Text = Annotated[StrictStr, AfterValidator(_nonblank)]
type PositiveSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class LlmConfig(BaseModel, frozen=True, extra="forbid"):
    """Where the provider settings come from: `<env_prefix>MODEL`, `<env_prefix>API_KEY`, ...

    `<env_prefix>MODEL` must be set; OpenHands' own default model is never used.
    `capability_overrides` passes typed, nonsecret capability settings to the
    native SDK, including vision support for models absent from its registry.
    """

    env_prefix: Annotated[StrictStr, AfterValidator(_env_prefix)] = "LLM_"
    capability_overrides: dict[str, bool | str] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class CacheMount(BaseModel, frozen=True, extra="forbid"):
    """A host directory shared read-write by every run, mounted at `/cache/<name>`.

    `env_var`, when set, is exported in the container with the mount's path, so
    tools such as pip (`PIP_CACHE_DIR`) or Hugging Face (`HF_HOME`) use it
    without instructions. Model-written code can change anything in the cache.
    """

    name: Annotated[StrictStr, AfterValidator(_cache_name)]
    host_path: Annotated[StrictStr, AfterValidator(_host_directory)]
    env_var: Annotated[StrictStr, AfterValidator(_env_name)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @property
    def container_path(self) -> str:
        return f"{CACHE_ROOT}/{self.name}"


class RuntimeConfig(BaseModel, frozen=True, extra="forbid"):
    """The agent-server container: an image pinned by digest, its platform, GPU, and network.

    `network` names an existing Docker network; `None` is Docker's default
    bridge. The host network is refused. `enable_terminal` keeps the default
    agent's command tools. When false, `enable_browser` must also be false:
    the model gets only the native file editor and finish tool.
    `/tmp` is an executable, private tmpfs for the packaged server launcher;
    `tmpfs_size_mb` caps its size, defaulting to 1024 MiB.
    `gpu_devices` limits an `enable_gpu` container to these host GPU indices;
    left unset, the container sees every GPU. Two campaigns given disjoint
    devices can then run on one machine without sharing a GPU.
    `cache_mounts` shares host directories with every run, read-write, under
    `/cache`; their names, host directories, and variables must be distinct.
    `launch_timeout_seconds` bounds the `docker run` that creates the container,
    which can take over a minute on a heavily loaded host. `shm_size_mb` sets the
    container's `/dev/shm`; Docker's 64 MiB default is too small for PyTorch data
    loaders with worker processes. `server_request_timeout_seconds` bounds connecting
    to the agent server and sending a request to it; a server starved by a busy
    host can take longer than the 10-second default to accept a connection.
    `removal_confirm_seconds` is how long a run waits for Docker to confirm that its
    container is gone; removing a container with a large writable layer can take
    minutes on a slow filesystem, and an unconfirmed removal leaves the run unsettled.
    """

    server_image: Annotated[StrictStr, AfterValidator(_image_digest)]
    platform: PlatformName = "linux/amd64"
    enable_gpu: bool = False
    gpu_devices: (
        Annotated[tuple[Annotated[int, Field(ge=0, strict=True)], ...], Field(min_length=1)] | None
    ) = Field(default=None, exclude_if=lambda value: value is None)
    network: Annotated[StrictStr, AfterValidator(_network)] | None = None
    cache_mounts: tuple[CacheMount, ...] = Field(default=(), exclude_if=lambda value: not value)
    enable_terminal: bool = True
    enable_browser: bool = True
    health_check_timeout_seconds: PositiveSeconds = 300.0
    launch_timeout_seconds: PositiveSeconds = Field(
        default=60.0, exclude_if=lambda value: value == 60.0
    )
    server_request_timeout_seconds: PositiveSeconds = Field(
        default=10.0, exclude_if=lambda value: value == 10.0
    )
    removal_confirm_seconds: PositiveSeconds = Field(
        default=30.0, exclude_if=lambda value: value == 30.0
    )
    tmpfs_size_mb: Annotated[int, Field(gt=0, le=4096)] = 1024
    shm_size_mb: Annotated[int, Field(gt=0, le=65536)] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def _browser_requires_terminal(self) -> Self:
        if not self.enable_terminal and self.enable_browser:
            raise ValueError("enable_terminal=False requires enable_browser=False")
        return self

    @model_validator(mode="after")
    def _devices_require_gpu(self) -> Self:
        if self.gpu_devices is not None:
            if not self.enable_gpu:
                raise ValueError("gpu_devices requires enable_gpu=True")
            if len(set(self.gpu_devices)) != len(self.gpu_devices):
                raise ValueError("gpu_devices lists a device more than once")
        return self

    @model_validator(mode="after")
    def _distinct_caches(self) -> Self:
        names = [mount.name for mount in self.cache_mounts]
        if len(set(names)) != len(names):
            raise ValueError("cache_mounts repeats a name")
        hosts = [PurePosixPath(mount.host_path) for mount in self.cache_mounts]
        for index, host in enumerate(hosts):
            if any(host.is_relative_to(other) for other in hosts[:index] + hosts[index + 1 :]):
                raise ValueError("cache_mounts repeats or nests a host directory")
        variables = [mount.env_var for mount in self.cache_mounts if mount.env_var is not None]
        if len(set(variables)) != len(variables):
            raise ValueError("cache_mounts exports one environment variable twice")
        return self


class BudgetConfig(BaseModel, frozen=True, extra="forbid"):
    """Per-run limits; subscription execution does not require a dollar cap.

    Metered cost stops the run when it reaches `max_cost_usd`; accounting older
    than `max_accounting_staleness_seconds` stops it as unresolved. Subscription
    execution trusts token accounting, never SDK dollar estimates. Iteration and
    wall-time limits apply to both billing modes.
    """

    max_cost_usd: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    max_iterations: Annotated[int, Field(gt=0)] = 500
    max_wall_seconds: PositiveSeconds = 3600.0
    max_accounting_staleness_seconds: PositiveSeconds = 30.0
    poll_interval_seconds: PositiveSeconds = 2.0

    @model_validator(mode="after")
    def _poll_within_staleness(self) -> Self:
        if self.poll_interval_seconds >= self.max_accounting_staleness_seconds:
            raise ValueError("poll_interval_seconds must be below max_accounting_staleness_seconds")
        return self


class OutputLimits(BaseModel, frozen=True, extra="forbid"):
    """Host-side limits on what is downloaded from the container and extracted.

    `max_report_bytes` bounds the draft report, `max_archive_bytes` the
    support archive as downloaded, `max_support_bytes` the extracted bytes,
    and `max_support_files` the number of extracted files.
    `max_event_log_bytes` bounds the exported OpenHands event file, counted
    as its final UTF-8 JSONL bytes; the export keeps the longest run of
    leading events that fits. It bounds only the retained file, not the
    SDK's own event cache, the downloads that fill it, or host memory, and
    it is separate from the support limits, so neither output can use up
    the other's allowance.
    """

    max_report_bytes: Annotated[int, Field(gt=0)]
    max_archive_bytes: Annotated[int, Field(gt=0)]
    max_support_bytes: Annotated[int, Field(gt=0)]
    max_support_files: Annotated[int, Field(gt=0)]
    max_event_log_bytes: Annotated[int, Field(gt=0)] = 10_000_000


class CredentialSafety(BaseModel, frozen=True, extra="forbid"):
    """The operator's nonsecret attestation about the provider credential.

    The API key is serialized into the container where model-written code
    runs, so the code can read and exfiltrate it. Paid runs therefore need an
    isolated key or account (`key_identifier`, never the key itself) whose
    provider enforces a spending cap (`provider_cap_usd` per
    `cap_reset_period`), a reference to the operator's evidence of that cap
    (`cap_evidence`), and an explicit acknowledgement of the exposure. This
    is an attestation: nothing here verifies the provider's settings.
    """

    billing_mode: Literal["metered"] = Field(default="metered", exclude=True)
    exposure_acknowledged: Literal[True]
    key_identifier: Text
    provider_cap_usd: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    cap_reset_period: Text
    cap_evidence: Text


class SubscriptionCredentialSafety(BaseModel, frozen=True, extra="forbid"):
    """Nonsecret authorization for an API key restricted to a subscription endpoint.

    The operator acknowledges that model-written code can read the key and
    attests the provider quota and reset period. The exact HTTPS endpoint is
    checked against both the environment and native SDK configuration before
    a container starts; no metered endpoint is substituted.
    """

    billing_mode: Literal["subscription"] = "subscription"
    exposure_acknowledged: Literal[True]
    key_identifier: Text
    subscription_base_url: Annotated[StrictStr, AfterValidator(_https_endpoint)]
    quota_evidence: Text
    quota_reset_period: Text


class OpenHandsAgentConfig(BaseModel, frozen=True, extra="forbid"):
    """The validated configuration mapping that `create_agent` receives.

    Metered execution requires a positive per-run dollar cap no higher than the
    provider's cap. Subscription execution instead uses explicit quota authorization
    and fresh token accounting, with no fabricated dollar limit.
    """

    llm: LlmConfig = LlmConfig()
    runtime: RuntimeConfig
    budget: BudgetConfig
    output_limits: OutputLimits
    credential_safety: CredentialSafety | SubscriptionCredentialSafety

    @model_validator(mode="after")
    def _budget_within_cap(self) -> Self:
        if isinstance(self.credential_safety, CredentialSafety):
            if self.budget.max_cost_usd is None:
                raise ValueError("metered execution requires budget.max_cost_usd")
            if self.budget.max_cost_usd > self.credential_safety.provider_cap_usd:
                raise ValueError("budget.max_cost_usd exceeds credential_safety.provider_cap_usd")
        return self

    @model_validator(mode="after")
    def _caches_leave_provider_settings_alone(self) -> Self:
        for mount in self.runtime.cache_mounts:
            if mount.env_var is not None and mount.env_var.startswith(self.llm.env_prefix):
                raise ValueError("a cache env_var must not use the provider settings prefix")
        return self
