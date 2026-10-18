"""The Hypothesis strategy behind `case_batches` and `check_relation_laws`.

Only those two helpers import this module, so importing
`aratest.claims` or `aratest.generators` does not import Hypothesis.
"""

from __future__ import annotations

from typing import Final

from hypothesis import strategies as st
from hypothesis.strategies import SearchStrategy
from pydantic import BaseModel

from aratest.claims._cases import Case, CaseBatch, CaseModelMismatch, Coverage, schema_ref_of

_CASE_ID_PREFIXES: Final[SearchStrategy[str]] = st.text(min_size=1, max_size=8).filter(
    lambda text: text.strip() != ""
)
"""Opaque, nonblank case-ID prefixes; `case_id` makes them unique within a batch."""


def case_id(prefix: str, index: int) -> str:
    """The ID of a batch's case at `index`, under the batch's drawn `prefix`.

    Every ID of one batch shares the prefix and ends in `#` and the decimal
    index, which holds no `#`, so distinct indices give distinct IDs
    whatever characters the prefix holds. A nonblank prefix keeps the ID
    nonblank.
    """

    return f"{prefix}#{index}"


def batch_strategy[C: BaseModel](
    case_strategy: SearchStrategy[C],
    case_model: type[C],
    min_size: int,
    max_size: int | None,
) -> SearchStrategy[CaseBatch[C]]:
    """Complete batches of drawn case values, each under a fresh, unique case ID.

    The batches carry `case_model`'s declared schema; `CaseSchemaError` is
    raised here when it declares none. Equal drawn values stay independent
    cases. A drawn value whose type is not exactly `case_model` raises
    `CaseModelMismatch` rather than being coerced into another value.
    """

    schema = schema_ref_of(case_model)
    # Parametrize by the runtime class, so an empty batch is typed too; mypy
    # cannot follow a class held in a variable.
    case_type: type[Case[C]] = Case[case_model]  # type: ignore[valid-type]
    batch_type: type[CaseBatch[C]] = CaseBatch[case_model]  # type: ignore[valid-type]

    def build(drawn: tuple[str, list[C]]) -> CaseBatch[C]:
        prefix, values = drawn
        cases: list[Case[C]] = []
        for index, value in enumerate(values):
            identity = case_id(prefix, index)
            if type(value) is not case_model:
                raise CaseModelMismatch(case_model, type(value), identity)
            cases.append(case_type(case_id=identity, value=value))
        return batch_type(
            schema_ref=schema,
            cases=tuple(cases),
            coverage=Coverage(expected=len(cases), obtained=len(cases), complete=True),
        )

    return st.tuples(
        _CASE_ID_PREFIXES, st.lists(case_strategy, min_size=min_size, max_size=max_size)
    ).map(build)
