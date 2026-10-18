"""Repo-wide test configuration: the Hypothesis profile and the fsync default.

## Hypothesis profile

The ``ci`` profile pins generation so a failing property fails identically
locally and in CI:

- ``derandomize=True``: a fixed seed, so every run draws the same examples;
- ``database=None``: no persisted-example store, so ``.hypothesis/`` never
  influences a run;
- ``deadline=None``: no per-example wall-clock budget. A deadline measures how
  loaded the machine is, not whether a property holds; under ``pytest -n auto``
  it failed a different property on each run. The properties check
  behaviour, and a property that becomes slow shows up in the suite's runtime.

The profile is loaded from ``HYPOTHESIS_PROFILE`` (default ``ci``), so a
maintainer who wants the shrinking example database locally sets
``HYPOTHESIS_PROFILE=default`` with no code change.

## fsync

Physical fsync barriers dominate the runtime of the I/O-heavy tests while
proving nothing they assert. ``setdefault`` keeps them off unless a run sets
``DISSCLAIMER_FSYNC=1``.
"""

from __future__ import annotations

import os

from hypothesis import settings

settings.register_profile(
    "ci",
    derandomize=True,
    database=None,
    max_examples=100,
    deadline=None,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))

os.environ.setdefault("DISSCLAIMER_FSYNC", "0")
