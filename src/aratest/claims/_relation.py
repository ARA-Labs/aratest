"""The `Relation` contract, the optional commutative-monoid fold, and their intersection."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import reduce
from typing import ClassVar, Protocol

from pydantic import BaseModel

from aratest.claims._artifact import Artifact
from aratest.claims._binding import Binding
from aratest.claims._cases import Case
from aratest.claims._outcomes import Decided, Refinement


class Relation[D: BaseModel, C: BaseModel, O](Protocol):
    """The code that decides one kind of claim.

    A `Relation` is what the paper calls a property skeleton. It has a domain
    model (the declaration's operands), a binder that resolves the evidence a
    claim needs from the artifact, an observation of one case, a fold that
    decides the claim from all observations, and a refinement that labels the
    decision.

    `kind` is the relation's registry key (later its `aratest.relations`
    entry-point name) and `version` is its replay compatibility contract.

    A relation instance carries no mutable configuration beyond its kind,
    version, and model classes. Every evaluation input belongs in the
    validated domain, the binding, or the cases; otherwise the relation's
    source identity could stay the same while its behavior changed.

    `observe` and `fold` are pure: they must not mutate their arguments.
    `observe` reads the domain from `binding.domain`.

    A relation may inherit this protocol to take the default `refine`, which
    returns `None`, or supply every member structurally without inheriting.
    """

    # Empty slots here and on `Monoidal` and `MonoidalRelation` keep a subclass
    # that declares `__slots__ = ()` free of a per-instance `__dict__`.
    __slots__ = ()

    kind: ClassVar[str]
    version: ClassVar[str]
    domain_model: type[D]
    case_model: type[C]

    def bind(self, claim_id: str, domain: D, art: Artifact) -> Binding[D, C]:
        """Resolve everything `observe` and `fold` need from the artifact."""
        ...

    def observe(self, binding: Binding[D, C], case: Case[C]) -> O:
        """Observe one case against the binding, without mutating either."""
        ...

    def fold(self, domain: D, obs: Sequence[O]) -> Decided:
        """Decide the claim from every observation, without mutating them."""
        ...

    def refine(self, domain: D, decided: Decided) -> Refinement | None:
        """Return no refinement unless the relation supplies one.

        A relation that labels its decisions overrides this; a refinement
        never changes the decision's outcome.
        """
        return None


class Monoidal[D: BaseModel, S](Protocol):
    """A fold built from a commutative monoid over observation states.

    The intended use: a relation's `observe` returns a one-case state, and its
    `fold` is `monoidal_fold(self)`, which `MonoidalRelation` supplies. Because
    `combine` is associative and commutative, the decision does not depend on
    case order or on how the cases were split into batches.

    `empty`, `combine`, and `decide` are pure: they must not mutate their
    arguments.
    """

    __slots__ = ()

    def empty(self, domain: D) -> S:
        """The state with no observations, which may depend on the domain."""
        ...

    def combine(self, left: S, right: S) -> S:
        """Merge two states; associative and commutative."""
        ...

    def decide(self, domain: D, state: S) -> Decided:
        """Decide the claim from a merged state."""
        ...


class MonoidalRelation[D: BaseModel, C: BaseModel, S](Relation[D, C, S], Monoidal[D, S], Protocol):
    """A relation in monoid form: its observations are monoid states.

    `observe` returns a one-case state `S`. A subclass inherits `fold` as
    `monoidal_fold(self)` and the default `refine`, so it supplies only
    `bind`, `observe`, and the monoid; a structural implementation supplies
    `fold` itself and is expected to equal `monoidal_fold(self)`. This is the
    shape `check_relation_laws` checks.
    """

    __slots__ = ()

    def fold(self, domain: D, obs: Sequence[S]) -> Decided:
        """Decide the claim with `monoidal_fold(self)`."""
        return monoidal_fold(self)(domain, obs)


def monoidal_fold[D: BaseModel, S](m: Monoidal[D, S]) -> Callable[[D, Sequence[S]], Decided]:
    """Build a relation's `fold` from its monoid.

    The fold starts from `m.empty(domain)`, combines each observation in
    sequence order, and decides the combined state.
    """

    def fold(domain: D, obs: Sequence[S]) -> Decided:
        return m.decide(domain, reduce(m.combine, obs, m.empty(domain)))

    return fold
