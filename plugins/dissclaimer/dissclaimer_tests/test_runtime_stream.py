from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from dissclaimer.agents.openhands._docker import CopyTooLarge, _copy_stream


def test_stalled_stdout_is_killed_reaped_and_partial_archive_discarded() -> None:
    with TemporaryDirectory() as temporary:
        destination = Path(temporary) / "archive.tar"
        process = subprocess.Popen(
            [sys.executable, "-c", "import os,time; os.write(1,b'partial'); time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            _copy_stream(process, destination, 1024, deadline=started + 1.0)
        assert time.monotonic() - started < 5.0
        assert process.poll() is not None
        assert not destination.exists()


def test_oversized_real_stdout_discards_partial_archive() -> None:
    with TemporaryDirectory() as temporary:
        destination = Path(temporary) / "archive.tar"
        process = subprocess.Popen(
            [sys.executable, "-c", "import os; os.write(1,b'x'*4096)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        with pytest.raises(CopyTooLarge):
            _copy_stream(process, destination, 1024, deadline=time.monotonic() + 5.0)
        assert process.poll() is not None
        assert not destination.exists()


def test_successful_real_stdout_is_preserved_and_process_reaped() -> None:
    with TemporaryDirectory() as temporary:
        destination = Path(temporary) / "archive.tar"
        process = subprocess.Popen(
            [sys.executable, "-c", "import os; os.write(1,b'archive')"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert _copy_stream(process, destination, 1024, deadline=time.monotonic() + 5.0)
        assert destination.read_bytes() == b"archive"
        assert process.poll() == 0
