"""`check_relation_laws`: search for a monoid-law violation in a relation's fold.

`aratest.claims` exports this module's names lazily, so only using them
imports Hypothesis.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import reduce
from typing import Final, Literal

from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.strategies import SearchStrategy
from pydantic import BaseModel

from aratest.claims._batch_strategy import batch_strategy
from aratest.claims._binding import Binding
from aratest.claims._cases import Case, CaseBatch
from aratest.claims._relation import MonoidalRelation, monoidal_fold

type RelationLaw = Literal[
    "left_identity", "right_identity", "associativity", "commutativity", "fold_agreement"
]

_MAX_CASES: Final[int] = 8
"""The most cases one generated example observes."""


class RelationLawError(AssertionError):
    """A relation in monoid form breaks one of its laws on a generated example.

    `kind` is the relation's kind, `law` the law that fails, and `detail`
    the two values that should have been equal, with the cases they observe.
    """

    def __init__(self, kind: str, law: RelationLaw, detail: str) -> None:
        super().__init__(f"{kind}: {law} fails: {detail}")
        self.law: RelationLaw = law
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True, slots=True)
class _Operands[C: BaseModel]:
    """One generated example: a batch's cases, split three ways and reordered.

    `parts` are three disjoint partitions of `cases`, the law operands
    `a`, `b`, and `c`. `from_empty[i]` says whether partition `i`'s state is
    reduced from `empty`, or starts from its first observation, so a
    one-case partition is a bare observed state. `reordered` is a
    permutation of `cases`.
    """

    cases: tuple[Case[C], ...]
    parts: tuple[tuple[Case[C], ...], tuple[Case[C], ...], tuple[Case[C], ...]]
    from_empty: tuple[bool, bool, bool]
    reordered: tuple[Case[C], ...]


def _operands[C: BaseModel](batch: CaseBatch[C]) -> SearchStrategy[_Operands[C]]:
    """Every split of `batch`'s cases into three partitions, with state shapes and an order."""

    cases = batch.cases

    def build(
        drawn: tuple[list[int], tuple[bool, bool, bool], list[Case[C]]],
    ) -> _Operands[C]:
        owners, from_empty, reordered = drawn
        first, second, third = (
            tuple(case for case, owner in zip(cases, owners, strict=True) if owner == part)
            for part in range(3)
        )
        return _Operands(
            cases=cases,
            parts=(first, second, third),
            from_empty=from_empty,
            reordered=tuple(reordered),
        )

    return st.tuples(
        st.lists(st.integers(min_value=0, max_value=2), min_size=len(cases), max_size=len(cases)),
        st.tuples(st.booleans(), st.booleans(), st.booleans()),
        st.permutations(cases),
    ).map(build)


def _ids[C: BaseModel](cases: Sequence[Case[C]]) -> list[str]:
    return [case.case_id for case in cases]


def check_relation_laws[D: BaseModel, C: BaseModel, S](
    relation: MonoidalRelation[D, C, S],
    case_strategy: SearchStrategy[C],
    *,
    binding: Binding[D, C],
) -> None:
    """Search for an example on which `relation`'s monoid breaks a law; raise if one is found.

    Each example draws a batch of up to eight cases from `case_strategy`
    (values of exactly `relation.case_model`, under unique case IDs), splits
    its cases into three disjoint partitions, and observes each partition
    against `binding` into a state: `a`, `b`, and `c`. A state is reduced
    from `empty(binding.domain)` or starts from its partition's first
    observation, so bare observed states are operands too. The laws are
    checked in this order, each over its own generated examples:

    - `left_identity`: `combine(empty(domain), a) == a`;
    - `right_identity`: `combine(a, empty(domain)) == a`;
    - `associativity`: `combine(combine(a, b), c) == combine(a, combine(b, c))`;
    - `commutativity`: `combine(a, b) == combine(b, a)`;
    - `fold_agreement`: `fold` of the observations in batch order, in another
      order, and of the three partition states each equals `monoidal_fold`
      of the observations in batch order, compared as `Decided` values.

    Every compared value is recomputed by observing and combining again, so
    the two sides never share an operand. The first failing law raises
    `RelationLawError` naming it, after Hypothesis shrinks the example;
    other exceptions from the relation propagate unchanged. The active
    Hypothesis settings profile applies, except that each law reports only
    its first failure. Passing is evidence from generated examples, not a
    proof of the laws.

    States must have value equality that covers everything `decide` reads,
    for example frozen Pydantic models, tuples, or frozensets, in a
    canonical form: two states equal in meaning but different in
    representation, such as an unsorted tuple of witnesses, fail
    `commutativity`. `observe`, `empty`, `combine`, `decide`, and `fold`
    must be pure.

    Call it from a plain test, never from inside a `@given` test, since
    Hypothesis rejects nested `@given`::

        def test_my_relation_satisfies_the_monoid_laws() -> None:
            relation = MyRelation()
            binding = relation.bind("C1", MyDomain(threshold=0.85), artifact)
            check_relation_laws(relation, st.builds(MyCase, ...), binding=binding)
    """

    kind = relation.kind
    domain = binding.domain
    fold_of_monoid = monoidal_fold(relation)

    def observed(cases: Sequence[Case[C]]) -> list[S]:
        return [relation.observe(binding, case) for case in cases]

    def state(ops: _Operands[C], part: int) -> S:
        states = observed(ops.parts[part])
        if ops.from_empty[part] or not states:
            return reduce(relation.combine, states, relation.empty(domain))
        return reduce(relation.combine, states[1:], states[0])

    def require(
        law: RelationLaw, left: tuple[str, object], right: tuple[str, object], ops: _Operands[C]
    ) -> None:
        """Raise `RelationLawError` for `law` unless the two labelled values are equal."""

        if left[1] == right[1]:
            return
        partitions = ", ".join(
            f"{name} observes {_ids(part)}" for name, part in zip("abc", ops.parts, strict=True)
        )
        raise RelationLawError(
            kind,
            law,
            f"{left[0]} is {left[1]!r}, but {right[0]} is {right[1]!r} ({partitions})",
        )

    def a(ops: _Operands[C]) -> S:
        return state(ops, 0)

    def b(ops: _Operands[C]) -> S:
        return state(ops, 1)

    def c(ops: _Operands[C]) -> S:
        return state(ops, 2)

    operands = batch_strategy(case_strategy, relation.case_model, 0, _MAX_CASES).flatmap(_operands)

    @settings(report_multiple_bugs=False)
    @given(operands)
    def left_identity(ops: _Operands[C]) -> None:
        require(
            "left_identity",
            ("combine(empty(domain), a)", relation.combine(relation.empty(domain), a(ops))),
            ("a", a(ops)),
            ops,
        )

    @settings(report_multiple_bugs=False)
    @given(operands)
    def right_identity(ops: _Operands[C]) -> None:
        require(
            "right_identity",
            ("combine(a, empty(domain))", relation.combine(a(ops), relation.empty(domain))),
            ("a", a(ops)),
            ops,
        )

    @settings(report_multiple_bugs=False)
    @given(operands)
    def associativity(ops: _Operands[C]) -> None:
        require(
            "associativity",
            (
                "combine(combine(a, b), c)",
                relation.combine(relation.combine(a(ops), b(ops)), c(ops)),
            ),
            (
                "combine(a, combine(b, c))",
                relation.combine(a(ops), relation.combine(b(ops), c(ops))),
            ),
            ops,
        )

    @settings(report_multiple_bugs=False)
    @given(operands)
    def commutativity(ops: _Operands[C]) -> None:
        require(
            "commutativity",
            ("combine(a, b)", relation.combine(a(ops), b(ops))),
            ("combine(b, a)", relation.combine(b(ops), a(ops))),
            ops,
        )

    @settings(report_multiple_bugs=False)
    @given(operands)
    def fold_agreement(ops: _Operands[C]) -> None:
        expected = (
            "monoidal_fold of the observations in batch order",
            fold_of_monoid(domain, observed(ops.cases)),
        )
        require(
            "fold_agreement",
            ("fold of the observations in batch order", relation.fold(domain, observed(ops.cases))),
            expected,
            ops,
        )
        require(
            "fold_agreement",
            (
                f"fold of the observations in the order {_ids(ops.reordered)}",
                relation.fold(domain, observed(ops.reordered)),
            ),
            expected,
            ops,
        )
        require(
            "fold_agreement",
            ("fold of the states [a, b, c]", relation.fold(domain, [a(ops), b(ops), c(ops)])),
            expected,
            ops,
        )

    for law in (left_identity, right_identity, associativity, commutativity, fold_agreement):
        law()
