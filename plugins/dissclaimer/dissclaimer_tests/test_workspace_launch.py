"""Pure launch policy and receipt checks; no Docker or provider execution."""

from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import pytest
from dissclaimer.agents.openhands import (
    AgentConfigError,
    BudgetConfig,
    CacheMount,
    LlmConfig,
    OpenHandsAgentConfig,
    OutputLimits,
    RuntimeConfig,
    StructuredTaskRequest,
    SubscriptionCredentialSafety,
    WorkspaceRecord,
    run_structured_task,
)
from dissclaimer.agents.openhands._docker import (
    execution_timeout,
    workspace_arguments,
    workspace_environment,
)
from dissclaimer.agents.openhands._provider import cache_volumes
from dissclaimer.agents.openhands._state import _recovery_record
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

_IMAGE: Final = "server@sha256:" + "0" * 64


def test_owned_launch_uses_executable_tmpfs_and_loopback_only() -> None:
    with TemporaryDirectory() as temporary:
        arguments = workspace_arguments(
            image="server@sha256:" + "0" * 64,
            platform="linux/amd64",
            host_port=35000,
            volumes=["/input:/ara:ro"],
            environment={},
            enable_gpu=False,
            gpu_devices=None,
            network=None,
            tmpfs_size_mb=1024,
            container_name="dissclaimer-agent-test",
            cidfile=Path(temporary) / "container.cid",
        )
        assert arguments[arguments.index("--tmpfs") + 1] == "/tmp:rw,exec,nosuid,nodev,size=1024m"
        assert arguments[arguments.index("--publish") + 1] == "127.0.0.1:35000:8000"
        assert arguments[arguments.index("--volume") + 1] == "/input:/ara:ro"
        assert arguments[arguments.index("--env") + 1] == "SESSION_API_KEY"
        assert arguments[arguments.index("--cidfile") + 1] == str(Path(temporary) / "container.cid")
        assert "--gpus" not in arguments
        assert "--network" not in arguments


def test_owned_launch_preserves_explicit_gpu_network_and_tmpfs_limit() -> None:
    with TemporaryDirectory() as temporary:
        arguments = workspace_arguments(
            image="server@sha256:" + "0" * 64,
            platform="linux/arm64",
            host_port=35001,
            volumes=["/input:/ara:ro"],
            environment={},
            enable_gpu=True,
            gpu_devices=None,
            network="research-network",
            tmpfs_size_mb=512,
            container_name="dissclaimer-agent-test",
            cidfile=Path(temporary) / "container.cid",
        )
        assert arguments[arguments.index("--gpus") + 1] == "all"
        assert arguments[arguments.index("--network") + 1] == "research-network"
        assert arguments[arguments.index("--platform") + 1] == "linux/arm64"
        assert arguments[arguments.index("--tmpfs") + 1].endswith("size=512m")


@pytest.mark.parametrize(
    ("devices", "request_value"),
    [((0,), '"device=0"'), ((2, 3), '"device=2,3"'), ((7, 0, 4), '"device=7,0,4"')],
)
def test_owned_launch_limits_the_container_to_configured_gpus(
    devices: tuple[int, ...], request_value: str
) -> None:
    runtime = RuntimeConfig(
        server_image="server@sha256:" + "0" * 64, enable_gpu=True, gpu_devices=devices
    )
    with TemporaryDirectory() as temporary:
        arguments = workspace_arguments(
            image=runtime.server_image,
            platform=runtime.platform,
            host_port=35002,
            volumes=["/input:/ara:ro"],
            environment={},
            enable_gpu=runtime.enable_gpu,
            gpu_devices=runtime.gpu_devices,
            network=None,
            tmpfs_size_mb=runtime.tmpfs_size_mb,
            container_name="dissclaimer-agent-test",
            cidfile=Path(temporary) / "container.cid",
        )
    assert arguments.count("--gpus") == 1
    assert arguments[arguments.index("--gpus") + 1] == request_value


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"gpu_devices": (0,)}, id="devices-without-gpu"),
        pytest.param({"enable_gpu": True, "gpu_devices": ()}, id="no-devices"),
        pytest.param({"enable_gpu": True, "gpu_devices": (1, 1)}, id="repeated-device"),
        pytest.param({"enable_gpu": True, "gpu_devices": (-1,)}, id="negative-device"),
        *(
            pytest.param({field: seconds}, id=f"{field}={seconds}")
            for field in (
                "launch_timeout_seconds",
                "server_request_timeout_seconds",
                "removal_confirm_seconds",
            )
            for seconds in (0.0, -1.0, float("inf"), float("nan"))
        ),
        *(pytest.param({"shm_size_mb": size}, id=f"shm={size}") for size in (0, -1, 65537)),
        *(pytest.param({"tmpfs_size_mb": size}, id=f"tmpfs={size}") for size in (0, -1, 4097)),
        *(
            pytest.param({"cache_mounts": mounts}, id=f"cache-{name}")
            for name, mounts in [
                ("uppercase-name", [{"name": "Data", "host_path": "/srv/cache"}]),
                ("relative-path", [{"name": "data", "host_path": "relative/cache"}]),
                ("trailing-slash", [{"name": "data", "host_path": "/srv/cache/"}]),
                ("parent-segment", [{"name": "data", "host_path": "/srv/../cache"}]),
                ("colon", [{"name": "data", "host_path": "/srv/a:b"}]),
                ("filesystem-root", [{"name": "data", "host_path": "/"}]),
                (
                    "reserved-variable",
                    [{"name": "data", "host_path": "/srv/cache", "env_var": "SESSION_API_KEY"}],
                ),
                (
                    "duplicate-name",
                    [
                        {"name": "data", "host_path": "/srv/a"},
                        {"name": "data", "host_path": "/srv/b"},
                    ],
                ),
                (
                    "nested-hosts",
                    [
                        {"name": "a", "host_path": "/srv/cache"},
                        {"name": "b", "host_path": "/srv/cache/hf"},
                    ],
                ),
                (
                    "shared-variable",
                    [
                        {"name": "a", "host_path": "/srv/a", "env_var": "HF_HOME"},
                        {"name": "b", "host_path": "/srv/b", "env_var": "HF_HOME"},
                    ],
                ),
            ]
        ),
    ],
)
def test_runtime_refuses_unusable_settings(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RuntimeConfig.model_validate({"server_image": _IMAGE, **fields})


@pytest.mark.parametrize(
    ("fields", "unset"),
    [({"enable_gpu": True}, "gpu_devices"), ({}, "cache_mounts")],
)
def test_runtime_leaves_unset_fields_out_of_its_serialized_identity(
    fields: dict[str, object], unset: str
) -> None:
    config = RuntimeConfig.model_validate({"server_image": _IMAGE, **fields})
    dumped = config.model_dump(mode="json")
    assert unset not in dumped
    assert RuntimeConfig.model_validate(dumped) == config


@pytest.mark.parametrize(
    "field,default",
    [
        ("launch_timeout_seconds", 60.0),
        ("server_request_timeout_seconds", 10.0),
        ("removal_confirm_seconds", 30.0),
    ],
)
@pytest.mark.parametrize("seconds", [10.0, 60.0, 300.0])
def test_runtime_server_timeouts_round_trip_and_keep_default_identity(
    field: str, default: float, seconds: float
) -> None:
    config = RuntimeConfig.model_validate(
        {"server_image": "server@sha256:" + "0" * 64, field: seconds}
    )
    dumped = config.model_dump(mode="json")
    assert (field in dumped) == (seconds != default)
    assert RuntimeConfig.model_validate(dumped) == config


@pytest.mark.parametrize("shm_size_mb", [None, 8192])
def test_owned_launch_sets_shared_memory_only_when_configured(shm_size_mb: int | None) -> None:
    runtime = RuntimeConfig(server_image="server@sha256:" + "0" * 64, shm_size_mb=shm_size_mb)
    with TemporaryDirectory() as temporary:
        arguments = workspace_arguments(
            image=runtime.server_image,
            platform=runtime.platform,
            host_port=35000,
            volumes=[],
            environment={},
            enable_gpu=False,
            gpu_devices=None,
            network=None,
            tmpfs_size_mb=runtime.tmpfs_size_mb,
            container_name="dissclaimer-agent-test",
            cidfile=Path(temporary) / "container.cid",
            shm_size_mb=runtime.shm_size_mb,
        )
    if shm_size_mb is None:
        assert "--shm-size" not in arguments
        assert "shm_size_mb" not in runtime.model_dump(mode="json")
    else:
        assert arguments[arguments.index("--shm-size") + 1] == f"{shm_size_mb}m"
        assert arguments.index("--shm-size") < arguments.index(runtime.server_image)


def test_ephemeral_server_auth_is_not_written_to_global_environment() -> None:
    original = os.environ.get("SESSION_API_KEY")
    environment = workspace_environment("ephemeral-server-key")
    assert environment["SESSION_API_KEY"] == "ephemeral-server-key"
    assert os.environ.get("SESSION_API_KEY") == original


@pytest.mark.parametrize("removed", [True, False])
@pytest.mark.parametrize("container_id", ["0" * 64, None], ids=["with-id", "name-only"])
def test_recovery_keeps_the_launch_identity_and_records_whether_removal_was_confirmed(
    removed: bool, container_id: str | None
) -> None:
    record = WorkspaceRecord(
        phase="running" if container_id else "unresolved",
        container_id=container_id,
        container_name="dissclaimer-agent-" + "0" * 32,
        image="server",
        confirmation_policy="never_confirm",
    )
    recovered = _recovery_record(record, removed=removed)
    assert recovered.phase == ("removed" if removed else "unresolved")
    assert (
        recovered.container_id,
        recovered.container_name,
        recovered.image,
        recovered.confirmation_policy,
    ) == (record.container_id, record.container_name, record.image, record.confirmation_policy)


_SECONDS: Final = st.floats(min_value=-1e6, max_value=1e6)


@given(deadline=_SECONDS, now=_SECONDS, limit=st.floats(min_value=1e-3, max_value=1e6))
def test_startup_spends_only_the_remaining_session_wall_time(
    deadline: float, now: float, limit: float
) -> None:
    if deadline - now <= 0:
        with pytest.raises(TimeoutError):
            execution_timeout(deadline=deadline, now=now, limit=limit)
        return
    assert execution_timeout(deadline=deadline, now=now, limit=limit) == min(deadline - now, limit)


@pytest.mark.parametrize(
    "base_url",
    [None, "https://provider.example/api/paid", "https://provider.example/api/subscription/"],
)
def test_subscription_endpoint_mismatch_refuses_execution_before_launch(
    base_url: str | None,
) -> None:
    environment = {
        "DISSCLAIMER_SUBSCRIPTION_TEST_MODEL": "configured-model",
        "DISSCLAIMER_SUBSCRIPTION_TEST_API_KEY": "execution-key",
        "DISSCLAIMER_SUBSCRIPTION_TEST_BASE_URL": base_url,
        "DISSCLAIMER_SUBSCRIPTION_TEST_AUTH_TYPE": "api_key",
    }
    original = {name: os.environ.get(name) for name in environment}
    try:
        for name, value in environment.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input"
            source.mkdir()
            run = root / "run"
            run.mkdir(mode=0o700)
            config = OpenHandsAgentConfig(
                llm=LlmConfig(env_prefix="DISSCLAIMER_SUBSCRIPTION_TEST_"),
                runtime=RuntimeConfig(server_image="server@sha256:" + "0" * 64),
                budget=BudgetConfig(max_wall_seconds=60),
                output_limits=OutputLimits(
                    max_report_bytes=1000,
                    max_archive_bytes=10_000,
                    max_support_bytes=1000,
                    max_support_files=10,
                ),
                credential_safety=SubscriptionCredentialSafety(
                    exposure_acknowledged=True,
                    key_identifier="nonsecret-key-reference",
                    subscription_base_url="https://provider.example/api/subscription",
                    quota_evidence="operator-authorization",
                    quota_reset_period="daily",
                ),
            )
            request = StructuredTaskRequest(
                task="Extract obligations",
                input_path=source,
                output_path=run / "result.json",
                output_schema={"type": "object"},
            )
            with pytest.raises(AgentConfigError):
                run_structured_task(request, config)
            assert not tuple(run.iterdir())
    finally:
        for name, value in original.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://provider.example/api/subscription",
        "https://user:password@provider.example/api/subscription",
        "https://provider.example/api/subscription?key=credential",
        "https://provider.example/api/subscription#fragment",
    ],
)
def test_subscription_authorization_refuses_unsafe_endpoint_pins(endpoint: str) -> None:
    with pytest.raises(ValidationError):
        SubscriptionCredentialSafety(
            exposure_acknowledged=True,
            key_identifier="nonsecret-key-reference",
            subscription_base_url=endpoint,
            quota_evidence="operator-authorization",
            quota_reset_period="daily",
        )


def test_shared_caches_are_mounted_read_write_and_exported_by_variable() -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "hf").mkdir()
        (root / "wheels").mkdir()
        runtime = RuntimeConfig(
            server_image=_IMAGE,
            cache_mounts=(
                CacheMount(name="hf", host_path=str(root / "hf"), env_var="HF_HOME"),
                CacheMount(name="wheels", host_path=str(root / "wheels")),
            ),
        )
        volumes = cache_volumes(runtime.cache_mounts, protected=(root / "ara", root / "run"))
        arguments = workspace_arguments(
            image=runtime.server_image,
            platform=runtime.platform,
            host_port=35003,
            volumes=["/input:/ara:ro", *volumes],
            environment={"HF_HOME": runtime.cache_mounts[0].container_path},
            enable_gpu=False,
            gpu_devices=None,
            network=None,
            tmpfs_size_mb=runtime.tmpfs_size_mb,
            container_name="dissclaimer-agent-test",
            cidfile=root / "container.cid",
        )
        mounted = [arguments[i + 1] for i, value in enumerate(arguments) if value == "--volume"]
        exported = [arguments[i + 1] for i, value in enumerate(arguments) if value == "--env"]
        assert mounted == [
            "/input:/ara:ro",
            f"{(root / 'hf').resolve()}:/cache/hf",
            f"{(root / 'wheels').resolve()}:/cache/wheels",
        ]
        assert exported == ["SESSION_API_KEY", "HF_HOME=/cache/hf"]


@pytest.mark.parametrize(
    "layout", ["cache_holds_ara", "cache_inside_ara", "cache_is_run", "cache_holds_run"]
)
def test_cache_overlapping_the_ara_or_run_directory_is_refused(layout: str) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        ara = root / "work" / "ara"
        run = root / "state" / "run"
        ara.mkdir(parents=True)
        run.mkdir(parents=True)
        (ara / "cache").mkdir()
        host = {
            "cache_holds_ara": root / "work",
            "cache_inside_ara": ara / "cache",
            "cache_is_run": run,
            "cache_holds_run": root / "state",
        }[layout]
        mount = CacheMount(name="data", host_path=str(host))
        with pytest.raises(AgentConfigError):
            cache_volumes((mount,), protected=(ara, run))


@pytest.mark.parametrize("kind", ["missing", "file", "symlink"])
def test_cache_host_must_be_an_existing_real_directory(kind: str) -> None:
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        (root / "real").mkdir()
        host = root / "cache"
        if kind == "file":
            host.write_text("not a directory", encoding="utf-8")
        elif kind == "symlink":
            host.symlink_to(root / "real")
        mount = CacheMount(name="data", host_path=str(host))
        with pytest.raises(AgentConfigError):
            cache_volumes((mount,), protected=(root / "ara", root / "run"))


def test_cache_variable_cannot_override_provider_settings() -> None:
    with pytest.raises(ValidationError):
        OpenHandsAgentConfig(
            llm=LlmConfig(env_prefix="LLM_"),
            runtime=RuntimeConfig(
                server_image=_IMAGE,
                cache_mounts=(CacheMount(name="m", host_path="/srv/m", env_var="LLM_BASE_URL"),),
            ),
            budget=BudgetConfig(max_wall_seconds=60),
            output_limits=OutputLimits(
                max_report_bytes=1000,
                max_archive_bytes=10_000,
                max_support_bytes=1000,
                max_support_files=10,
            ),
            credential_safety=SubscriptionCredentialSafety(
                exposure_acknowledged=True,
                key_identifier="nonsecret-key-reference",
                subscription_base_url="https://provider.example/api/subscription",
                quota_evidence="operator-authorization",
                quota_reset_period="daily",
            ),
        )


def test_structured_task_refuses_a_cache_over_its_run_directory_before_launch() -> None:
    environment = {
        "DISSCLAIMER_CACHE_TEST_MODEL": "configured-model",
        "DISSCLAIMER_CACHE_TEST_API_KEY": "execution-key",
        "DISSCLAIMER_CACHE_TEST_BASE_URL": "https://provider.example/api/subscription",
    }
    original = {name: os.environ.get(name) for name in environment}
    try:
        os.environ.update(environment)
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "input"
            source.mkdir()
            run = root / "run"
            run.mkdir(mode=0o700)
            config = OpenHandsAgentConfig(
                llm=LlmConfig(env_prefix="DISSCLAIMER_CACHE_TEST_"),
                runtime=RuntimeConfig(
                    server_image=_IMAGE,
                    cache_mounts=(CacheMount(name="state", host_path=str(root)),),
                ),
                budget=BudgetConfig(max_wall_seconds=60),
                output_limits=OutputLimits(
                    max_report_bytes=1000,
                    max_archive_bytes=10_000,
                    max_support_bytes=1000,
                    max_support_files=10,
                ),
                credential_safety=SubscriptionCredentialSafety(
                    exposure_acknowledged=True,
                    key_identifier="nonsecret-key-reference",
                    subscription_base_url="https://provider.example/api/subscription",
                    quota_evidence="operator-authorization",
                    quota_reset_period="daily",
                ),
            )
            request = StructuredTaskRequest(
                task="Extract obligations",
                input_path=source,
                output_path=run / "result.json",
                output_schema={"type": "object"},
            )
            with pytest.raises(AgentConfigError):
                run_structured_task(request, config)
            assert not tuple(run.iterdir())
    finally:
        for name, value in original.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
