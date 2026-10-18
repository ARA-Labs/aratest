"""`case_batches`: a Hypothesis strategy of valid case batches for tests.

`aratest.generators` exports it lazily, so only using it imports
Hypothesis.
"""

from __future__ import annotations

from hypothesis.strategies import SearchStrategy
from pydantic import BaseModel

from aratest.claims import CaseBatch, CaseSchemaMismatch, SchemaRef, schema_ref_of
from aratest.claims._batch_strategy import batch_strategy


def case_batches[C: BaseModel](
    case_strategy: SearchStrategy[C],
    *,
    case_model: type[C],
    schema_ref: SchemaRef | None = None,
    min_size: int = 0,
    max_size: int | None = None,
) -> SearchStrategy[CaseBatch[C]]:
    """A Hypothesis strategy of valid `CaseBatch[C]` values built from drawn case values.

    `case_strategy` draws case values, such as `st.builds(RunBatch, ...)`;
    each drawn value must be exactly a `case_model` instance, or the draw
    raises `CaseModelMismatch`. Every batch holds between `min_size` and
    `max_size` cases in draw order, each under a unique, opaque, nonblank
    case ID, and has complete coverage of its size. Equal drawn values stay
    independent cases with distinct IDs. Hypothesis raises `InvalidArgument`
    for invalid size bounds.

    Batches carry `case_model`'s declared `case_schema`. `schema_ref`, when
    given, must equal it: it can restate the schema, never override it.
    Raise `CaseSchemaError` when `case_model` declares no schema, and
    `CaseSchemaMismatch` when `schema_ref` differs from it.

    Example::

        @given(case_batches(st.builds(RunBatch, ...), case_model=RunBatch, min_size=1))
        def test_my_claim_holds(batch: CaseBatch[RunBatch]) -> None:
            assert isinstance(check(claim, batch).outcome, Holds)
    """

    declared = schema_ref_of(case_model)
    if schema_ref is not None and schema_ref != declared:
        raise CaseSchemaMismatch(case_model, declared, schema_ref)
    return batch_strategy(case_strategy, case_model, min_size, max_size)
