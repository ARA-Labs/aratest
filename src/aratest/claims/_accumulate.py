"""`Accumulator`: check a claim on case batches that arrive one at a time.

An accumulator holds every case added so far, their summed coverage, and the
relation's observations of them. Its result is what `check` gives on the
concatenation of the added batches, decided through the same gate, fold
validation, refinement, and record builder (`_evaluate`). It is how a
long-running producer merges results across runs without a second evaluator.
"""

from __future__ import annotations

from functools import reduce
from typing import Any, Final, cast

from pydantic import BaseModel

from aratest.claims._bind import BoundClaim
from aratest.claims._cases import CaseBatch, Coverage, SavedCase, SavedCaseBatch
from aratest.claims._evaluate import admit_batch, claim_result, decided_result, gate
from aratest.claims._policy import StatusPolicy
from aratest.claims._relation import Monoidal, Relation
from aratest.claims._result import ClaimResult

_MONOID_MEMBERS: Final[tuple[str, ...]] = ("empty", "combine", "decide")
_NO_CASES: Final[Coverage] = Coverage(expected=0, obtained=0, complete=True)


class DuplicateCase(ValueError):
    """A batch adds a case whose ID an earlier batch of the accumulator already holds."""

    def __init__(self, case_id: str) -> None:
        super().__init__(f"case {case_id!r} was already added to this accumulator")
        self.case_id = case_id


def _monoid(relation: Relation[Any, Any, Any]) -> Monoidal[Any, Any] | None:
    """The relation as a `Monoidal`, when it has the monoid's three members."""

    if all(callable(getattr(relation, name, None)) for name in _MONOID_MEMBERS):
        return cast(Monoidal[Any, Any], relation)
    return None


def _summed(left: Coverage, right: Coverage) -> Coverage:
    """The coverage of two batches together: counts add, and both must be complete."""

    return Coverage(
        expected=left.expected + right.expected,
        obtained=left.obtained + right.obtained,
        rejected=left.rejected + right.rejected,
        complete=left.complete and right.complete,
        reasons=(*left.reasons, *right.reasons),
    )


class Accumulator[C: BaseModel]:
    """A bound claim checked on every batch added so far, as if they were one batch.

    `start` takes a claim made by `bind`. `add` returns a new accumulator and
    leaves this one unchanged; it refuses a batch that `check` would refuse
    (another schema or case model) and a case ID already added, raising
    before any state changes. Coverage across additions is the sum of the
    batches' coverage, complete only while every batch is complete.

    While the summed coverage is complete, `add` observes each new case once,
    in batch order. For a relation with a monoid (`empty`, `combine`,
    `decide`) it keeps the combined state; for any other relation it keeps
    the observations and folds them all in `result`. Once the summed coverage
    is incomplete nothing more is observed, and `result` is the `NoVerdict`
    the gate gives.

    For complete batches with distinct case IDs, `result` equals `check` on
    their concatenation (cases in order, coverage summed) in outcome, note,
    statistic, refinement, and record. For a monoidal relation this rests on
    the contract that its `fold` is `monoidal_fold(self)`. An empty
    accumulator's result is `check`'s `no_cases` result.
    """

    __slots__ = ("_cases", "_claim", "_coverage", "_monoid", "_observed", "_state")

    _claim: BoundClaim[C]
    _monoid: Monoidal[Any, Any] | None
    _cases: tuple[SavedCase, ...]
    _coverage: Coverage
    _observed: tuple[object, ...]
    _state: object

    def __init__(
        self,
        claim: BoundClaim[C],
        monoid: Monoidal[Any, Any] | None,
        cases: tuple[SavedCase, ...],
        coverage: Coverage,
        observed: tuple[object, ...],
        state: object,
    ) -> None:
        """Hold already-checked parts; use `Accumulator.start` to begin one."""

        values: dict[str, object] = {
            "_claim": claim,
            "_monoid": monoid,
            "_cases": cases,
            "_coverage": coverage,
            "_observed": observed,
            "_state": state,
        }
        for name, value in values.items():
            object.__setattr__(self, name, value)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("an Accumulator cannot be changed; add returns a new one")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("an Accumulator cannot be changed; add returns a new one")

    @classmethod
    def start(cls, claim: BoundClaim[C]) -> Accumulator[C]:
        """An accumulator for `claim` that holds no cases yet.

        Only claims made by `bind` are accepted, as by `check`; any other
        object raises `TypeError`.
        """

        if type(claim) is not BoundClaim:
            raise TypeError(
                f"Accumulator accepts only claims made by bind, not {type(claim).__qualname__}"
            )
        relation = claim._relation
        monoid = _monoid(relation)
        state = None if monoid is None else monoid.empty(claim._binding.domain)
        return cls(claim, monoid, (), _NO_CASES, (), state)

    @property
    def coverage(self) -> Coverage:
        """The summed coverage of every batch added so far."""

        return self._coverage

    def add(self, batch: CaseBatch[C]) -> Accumulator[C]:
        """A new accumulator holding this one's cases followed by `batch`'s.

        Raise `CaseSchemaMismatch` or `CaseModelMismatch` as `check` does,
        and `DuplicateCase` for a case ID already added. An exception raised
        by the relation's `observe` propagates. In every case this
        accumulator is unchanged.
        """

        claim = self._claim
        saved = admit_batch(claim.inputs, claim.case_model, batch)
        seen = {case.case_id for case in self._cases}
        for case in saved.cases:
            if case.case_id in seen:
                raise DuplicateCase(case.case_id)
        coverage = _summed(self._coverage, saved.coverage)
        cases = (*self._cases, *saved.cases)
        if not coverage.complete:
            return type(self)(claim, self._monoid, cases, coverage, (), None)
        relation = claim._relation
        typed = saved.typed(relation.case_model).cases
        observations = tuple(relation.observe(claim._binding, case) for case in typed)
        if self._monoid is not None:
            state = reduce(self._monoid.combine, observations, self._state)
            return type(self)(claim, self._monoid, cases, coverage, (), state)
        return type(self)(claim, None, cases, coverage, (*self._observed, *observations), None)

    def result(self, policy: StatusPolicy = StatusPolicy.DEFAULT) -> ClaimResult:
        """The claim's result over every case added so far, with its one-check record.

        The record's batch holds every added case in order, with the summed
        coverage, so `replay` rechecks exactly what was accumulated.
        """

        claim = self._claim
        saved = SavedCaseBatch(
            schema_ref=claim.inputs.case_schema, cases=self._cases, coverage=self._coverage
        )
        withheld = gate(self._coverage)
        if withheld is not None:
            return claim_result(claim.inputs, saved, policy, withheld)
        relation = claim._relation
        binding = claim._binding
        if self._monoid is not None:
            folded = self._monoid.decide(binding.domain, self._state)
        else:
            folded = relation.fold(binding.domain, self._observed)
        return decided_result(relation, binding, claim.inputs, saved, policy, folded)
