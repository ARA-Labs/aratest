"""The few Docker CLI operations the host performs itself on the agent's container.

Each takes a container ID that Docker printed, never a model-chosen value,
and runs `docker` with an argument list, never a shell. Removal is confirmed
by asking Docker afterwards, not assumed from an exit code.
"""

from __future__ import annotations

import contextlib
import os
import selectors
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

_HEX_DIGITS: Final[frozenset[str]] = frozenset("0123456789abcdef")
_COMMAND_TIMEOUT_SECONDS: Final[float] = 60.0
_REMOVAL_CONFIRM_SECONDS: Final[float] = 30.0
_CHUNK: Final[int] = 1 << 16


class DockerUnavailable(RuntimeError):
    """The `docker` command is not on `PATH`."""


class CopyTooLarge(Exception):
    """A copied stream exceeded its byte limit; the partial copy is discarded."""


def _docker() -> str:
    path = shutil.which("docker")
    if path is None:
        raise DockerUnavailable("the docker command is not on PATH")
    return path


def is_container_id(value: str) -> bool:
    """Whether `value` is a full 64-hex-digit Docker container ID."""

    return len(value) == 64 and set(value) <= _HEX_DIGITS


def _run(
    arguments: list[str],
    *,
    timeout: float = _COMMAND_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_docker(), *arguments],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def workspace_arguments(
    *,
    image: str,
    platform: str,
    host_port: int,
    volumes: list[str],
    environment: dict[str, str],
    enable_gpu: bool,
    gpu_devices: tuple[int, ...] | None,
    network: str | None,
    tmpfs_size_mb: int,
    container_name: str,
    cidfile: Path,
    shm_size_mb: int | None = None,
) -> list[str]:
    """The owned server launch policy; credentials are passed by environment name only.

    `environment` holds nonsecret settings, such as cache paths, passed by value.
    """

    arguments = [
        "run",
        "--detach",
        "--rm",
        "--platform",
        platform,
        "--ulimit",
        "nofile=65536:65536",
        "--name",
        container_name,
        "--cidfile",
        str(cidfile),
        "--tmpfs",
        f"/tmp:rw,exec,nosuid,nodev,size={tmpfs_size_mb}m",
        "--publish",
        f"127.0.0.1:{host_port}:8000",
        "--env",
        "SESSION_API_KEY",
    ]
    for name, value in environment.items():
        arguments.extend(("--env", f"{name}={value}"))
    for volume in volumes:
        arguments.extend(("--volume", volume))
    if enable_gpu:
        arguments.extend(("--gpus", _gpu_request(gpu_devices)))
    if network is not None:
        arguments.extend(("--network", network))
    if shm_size_mb is not None:
        arguments.extend(("--shm-size", f"{shm_size_mb}m"))
    arguments.extend((image, "--host", "0.0.0.0", "--port", "8000"))
    return arguments


def _gpu_request(gpu_devices: tuple[int, ...] | None) -> str:
    """Docker's `--gpus` value: every GPU, or the listed host device indices.

    The device list is quoted because Docker splits an unquoted value at commas.
    """

    if gpu_devices is None:
        return "all"
    return f'"device={",".join(str(device) for device in gpu_devices)}"'


def workspace_environment(session_api_key: str) -> dict[str, str]:
    """Give Docker an ephemeral session key without mutating the process environment."""

    if not session_api_key:
        raise ValueError("an owned server requires a session authentication key")
    return {**os.environ, "SESSION_API_KEY": session_api_key}


def execution_timeout(*, deadline: float, now: float, limit: float) -> float:
    """The remaining execution allowance, capped by one operation's own timeout."""

    remaining = deadline - now
    if remaining <= 0:
        raise TimeoutError("the session execution deadline has expired")
    return min(remaining, limit)


def loopback_port() -> int:
    """An available loopback port; Docker remains responsible for exclusive binding."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def is_container_name(value: str) -> bool:
    suffix = value.removeprefix("dissclaimer-agent-")
    return (
        value.startswith("dissclaimer-agent-") and len(suffix) == 32 and set(suffix) <= _HEX_DIGITS
    )


def find_container(container_name: str) -> tuple[str | None, bool]:
    """A generated launch name's container ID and whether Docker answered definitively."""

    if not is_container_name(container_name):
        raise ValueError("the container name is not a generated owned launch name")
    try:
        result = _run(
            ["ps", "--all", "--quiet", "--no-trunc", "--filter", f"name={container_name}"]
        )
    except (DockerUnavailable, OSError, subprocess.TimeoutExpired):
        return None, False
    if result.returncode != 0:
        return None, False
    ids = result.stdout.split()
    if not ids:
        return None, True
    if len(ids) == 1 and is_container_id(ids[0]):
        return ids[0], True
    return None, False


def _created_id(cidfile: Path) -> str | None:
    try:
        value = cidfile.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    return value if is_container_id(value) else None


def start_workspace(
    *,
    image: str,
    platform: str,
    host_port: int,
    volumes: list[str],
    environment: dict[str, str],
    enable_gpu: bool,
    gpu_devices: tuple[int, ...] | None,
    network: str | None,
    tmpfs_size_mb: int,
    container_name: str,
    cidfile: Path,
    session_api_key: str,
    on_state: Callable[[str | None, bool], None],
    execution_deadline: float,
    launch_timeout: float = _COMMAND_TIMEOUT_SECONDS,
    shm_size_mb: int | None = None,
) -> str:
    """Start the real server with bounded Docker commands; record creation before health.

    The callback records a known ID or whether creation remains uncertain.
    Docker's private cidfile retains an ID even if its command times out.
    """

    binary = _docker()
    arguments = workspace_arguments(
        image=image,
        platform=platform,
        host_port=host_port,
        volumes=volumes,
        environment=environment,
        enable_gpu=enable_gpu,
        gpu_devices=gpu_devices,
        network=network,
        tmpfs_size_mb=tmpfs_size_mb,
        container_name=container_name,
        cidfile=cidfile,
        shm_size_mb=shm_size_mb,
    )
    environment = workspace_environment(session_api_key)
    execution_timeout(deadline=execution_deadline, now=time.monotonic(), limit=launch_timeout)
    on_state(None, True)
    try:
        result = subprocess.run(
            [binary, *arguments],
            check=False,
            capture_output=True,
            text=True,
            timeout=execution_timeout(
                deadline=execution_deadline, now=time.monotonic(), limit=launch_timeout
            ),
            env=environment,
        )
    except BaseException:
        # Failure stays unsettled; a missing or unreadable cidfile is not proof
        # that Docker created nothing. The session reconciles the generated name.
        try:
            created = _created_id(cidfile)
        except (OSError, UnicodeError):
            created = None
        if created is not None:
            on_state(created, True)
        raise
    created = result.stdout.strip()
    if not is_container_id(created):
        created = _created_id(cidfile) or ""
    if created:
        on_state(created, True)
    elif result.returncode != 0:
        discovered, known = find_container(container_name)
        on_state(discovered, not known or discovered is not None)
    if result.returncode != 0 or not created:
        raise RuntimeError("Docker did not complete the owned server launch")
    return created


def container_running(container_id: str, *, execution_deadline: float) -> bool | None:
    """Whether the server container is running, queried within execution's remaining time."""

    timeout = execution_timeout(
        deadline=execution_deadline,
        now=time.monotonic(),
        limit=_COMMAND_TIMEOUT_SECONDS,
    )
    try:
        result = _run(["inspect", "--format", "{{.State.Running}}", container_id], timeout=timeout)
    except (DockerUnavailable, OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0 or result.stdout.strip() not in ("true", "false"):
        return None
    return result.stdout.strip() == "true"


def create_directory(container_id: str, path: str, *, execution_deadline: float) -> None:
    """Create a host-chosen output directory without exposing a command tool to the model."""

    timeout = execution_timeout(
        deadline=execution_deadline,
        now=time.monotonic(),
        limit=_COMMAND_TIMEOUT_SECONDS,
    )
    result = _run(["exec", container_id, "mkdir", "-p", "--", path], timeout=timeout)
    if result.returncode != 0:
        raise RuntimeError("the container output directory could not be prepared")


def freeze(container_id: str, *, retrieval_deadline: float) -> bool:
    """Freeze the container within the separate, absolute retrieval allowance."""

    try:
        timeout = execution_timeout(
            deadline=retrieval_deadline,
            now=time.monotonic(),
            limit=_COMMAND_TIMEOUT_SECONDS,
        )
        return _run(["pause", container_id], timeout=timeout).returncode == 0
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        return False


def container_exists(container_id: str, *, cleanup_deadline: float) -> bool | None:
    """Whether Docker still knows the container; `None` when Docker cannot be asked."""

    try:
        timeout = execution_timeout(
            deadline=cleanup_deadline,
            now=time.monotonic(),
            limit=_COMMAND_TIMEOUT_SECONDS,
        )
        listed = _run(
            ["ps", "--all", "--quiet", "--no-trunc", "--filter", f"id={container_id}"],
            timeout=timeout,
        )
    except (OSError, TimeoutError, subprocess.TimeoutExpired):
        return None
    if listed.returncode != 0:
        return None
    return container_id in listed.stdout.split()


def remove(container_id: str, *, confirm_seconds: float = _REMOVAL_CONFIRM_SECONDS) -> bool:
    """Force-remove the container and confirm it is gone within `confirm_seconds`."""

    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        _run(["rm", "--force", container_id])
    deadline = time.monotonic() + confirm_seconds
    while True:
        exists = container_exists(container_id, cleanup_deadline=deadline)
        if exists is False:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _copy_stream(
    process: subprocess.Popen[bytes],
    destination: Path,
    max_bytes: int,
    *,
    deadline: float,
) -> bool:
    """Drain a real subprocess under one deadline, discarding any unsuccessful copy."""

    complete = False
    created = False
    try:
        assert process.stdout is not None
        with selectors.DefaultSelector() as selector, destination.open("xb") as sink:
            created = True
            selector.register(process.stdout, selectors.EVENT_READ)
            copied = 0
            while True:
                remaining = execution_timeout(
                    deadline=deadline,
                    now=time.monotonic(),
                    limit=_COMMAND_TIMEOUT_SECONDS,
                )
                if not selector.select(timeout=remaining):
                    raise TimeoutError("archive retrieval exceeded its deadline")
                chunk = os.read(process.stdout.fileno(), _CHUNK)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > max_bytes:
                    raise CopyTooLarge(f"archive exceeds {max_bytes} bytes")
                sink.write(chunk)
            returncode = process.wait(
                timeout=execution_timeout(
                    deadline=deadline,
                    now=time.monotonic(),
                    limit=_COMMAND_TIMEOUT_SECONDS,
                )
            )
            execution_timeout(deadline=deadline, now=time.monotonic(), limit=1.0)
            complete = returncode == 0
            return complete
    finally:
        try:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5.0)
        finally:
            if process.stdout is not None:
                process.stdout.close()
            if created and not complete:
                destination.unlink(missing_ok=True)


def copy_out(
    container_id: str,
    source: str,
    destination: Path,
    max_bytes: int,
    *,
    retrieval_deadline: float,
) -> bool:
    """Copy an archive within retrieval's deadline; kill/reap failures and discard partials."""

    execution_timeout(deadline=retrieval_deadline, now=time.monotonic(), limit=1.0)
    process = subprocess.Popen(
        [_docker(), "cp", f"{container_id}:{source}", "-"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    return _copy_stream(process, destination, max_bytes, deadline=retrieval_deadline)
