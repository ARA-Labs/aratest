"""`AgentGenerator[C]`: one experiment agent run, read back as a typed case batch.

The generator owns the filesystem checks around the agent call. Before the
run it refuses an output path that is unsafe or already occupied; after it,
it requires the agent to have returned the requested path with a regular
report file there, then reads that file through `load_cases`. One
generator makes one attempt: a retry is a new request in a fresh output
directory, so a stale or redirected file is never read as a result.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from pydantic import BaseModel

from aratest.claims import CaseBatch
from aratest.experiments._agent import ExperimentAgent, require_fresh_output
from aratest.experiments._report import load_cases
from aratest.experiments._request import report_schema
from aratest.experiments._schemas import ExperimentRequest


class RequestSchemaMismatch(ValueError):
    """A request asks for another report schema than the generator's case model produces.

    `case_model` is the generator's case model.
    """

    def __init__(self, case_model: type[BaseModel]) -> None:
        super().__init__(
            "the request's output_schema is not the report schema of "
            f"{case_model.__qualname__}; build it with report_schema({case_model.__qualname__})"
        )
        self.case_model = case_model


class AgentRunError(Exception):
    """The agent raised instead of returning a report path; the agent's error is the cause."""

    def __init__(self, agent: ExperimentAgent, error: Exception) -> None:
        super().__init__(
            f"experiment agent {type(agent).__qualname__} raised "
            f"{type(error).__qualname__}: {error}"
        )
        self.agent_type = type(agent)


class AgentContractError(Exception):
    """The agent returned, but not with the report it was asked for.

    It returned something that is not a `Path`, a path other than the
    requested output path, or a path holding a symlink or a non-regular
    file. `detail` says which.
    """

    def __init__(self, agent: ExperimentAgent, detail: str) -> None:
        super().__init__(
            f"experiment agent {type(agent).__qualname__} broke its contract: {detail}"
        )
        self.agent_type = type(agent)
        self.detail = detail


class GenerationAlreadyAttempted(Exception):
    """`generate()` was called again on a generator that has made its one attempt.

    A retry needs a new request with a fresh output directory, and a new
    generator.
    """

    def __init__(self, output_path: Path) -> None:
        super().__init__(
            f"this generator already attempted the request for {output_path}; "
            "retry with a new request in a fresh output directory"
        )
        self.output_path = output_path


def _same_location(returned: Path, requested: Path) -> bool:
    return os.path.normpath(returned) == os.path.normpath(requested)


class AgentGenerator[C: BaseModel]:
    """A `Generator[C]` that runs an experiment agent once and reads its report.

    The agent and request are fixed at construction; so is `case_model`,
    which must be the case model the request's `output_schema` was built
    for. Construction raises `RequestSchemaMismatch` when it is not, and
    `OutputPathRejected` or `OutputPathOccupied` when the output path would
    be refused.
    """

    case_model: type[C]

    def __init__(
        self, agent: ExperimentAgent, request: ExperimentRequest, *, case_model: type[C]
    ) -> None:
        if request.output_schema != report_schema(case_model):
            raise RequestSchemaMismatch(case_model)
        require_fresh_output(request.output_path)
        self.case_model = case_model
        self._agent = agent
        self._request = request
        self._attempted = False

    def generate(self) -> CaseBatch[C]:
        """Run the agent once and return the cases of the report it published.

        Raise, in order of the steps:

        - `GenerationAlreadyAttempted` on any call after the first, whatever
          the first one did;
        - `OutputPathRejected` or `OutputPathOccupied` when the output path
          is refused just before the run;
        - `AgentRunError`, chained to the cause, when the agent raises an
          `Exception`; an interrupt propagates unchanged;
        - `AgentContractError` when the agent returns something other than
          the requested path, or a symlink or non-regular file is there;
        - what `load_cases` raises: `ReportMissing` when no report was
          written, another `ResultFileError` for an unusable report, and
          `GenerationStopped` for a failed or declined one.
        """

        output_path = self._request.output_path
        if self._attempted:
            raise GenerationAlreadyAttempted(output_path)
        self._attempted = True
        require_fresh_output(output_path)
        try:
            returned: object = self._agent.run(self._request)
        except Exception as error:
            raise AgentRunError(self._agent, error) from error
        if not isinstance(returned, Path):
            raise AgentContractError(
                self._agent, f"run() returned {type(returned).__qualname__}, not a Path"
            )
        if not _same_location(returned, output_path):
            raise AgentContractError(
                self._agent, f"run() returned {returned}, not the requested {output_path}"
            )
        try:
            published = output_path.lstat()
        except FileNotFoundError:
            pass  # `load_cases` raises `ReportMissing`.
        else:
            if stat.S_ISLNK(published.st_mode):
                raise AgentContractError(self._agent, f"{output_path} is a symlink")
            if not stat.S_ISREG(published.st_mode):
                raise AgentContractError(self._agent, f"{output_path} is not a regular file")
        return load_cases(output_path, self.case_model)
