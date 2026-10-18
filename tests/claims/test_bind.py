"""`bind` refuses a kind no relation decides with a typed binding error.

Routing happens before the artifact is read, so these cases supply no
artifact. Domain validation, case-model identity, missing evidence, and the
evidence snapshot are exercised with the catalog relations and the ARA
artifact in their own tests; no stand-in relation or artifact is used here.
"""

from __future__ import annotations

from typing import ClassVar

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel

from aratest.claims import (
    PENDING_KINDS,
    BindingError,
    Declaration,
    SchemaRef,
    bind,
)


class _Run(BaseModel, frozen=True, extra="forbid"):
    """An inline case model."""

    case_schema: ClassVar[SchemaRef] = SchemaRef(id="tests.run", version="1")

    value: float


_TEXT = st.text(min_size=1, max_size=8).filter(str.strip)
_DOMAINS = st.dictionaries(
    st.text(max_size=4), st.none() | st.booleans() | st.integers() | st.text(max_size=4), max_size=3
)


@given(kind=st.sampled_from(sorted(PENDING_KINDS)), claim_id=_TEXT, domain=_DOMAINS)
def test_a_pending_kind_cannot_be_bound(
    kind: str, claim_id: str, domain: dict[str, object]
) -> None:
    decl = Declaration(claim_id=claim_id, kind=kind, domain=domain)

    with pytest.raises(BindingError) as raised:
        bind(decl, None, case_model=_Run)  # type: ignore[call-overload]

    assert raised.value.declaration == decl
    assert raised.value.no_verdict.reason == "pending"
    assert raised.value.no_verdict.stage == "binding"


@given(kind=_TEXT.filter(lambda kind: kind not in PENDING_KINDS), claim_id=_TEXT, domain=_DOMAINS)
def test_an_unknown_kind_cannot_be_bound(
    kind: str, claim_id: str, domain: dict[str, object]
) -> None:
    decl = Declaration(claim_id=claim_id, kind=kind, domain=domain)

    with pytest.raises(BindingError) as raised:
        bind(decl, None, case_model=_Run)  # type: ignore[call-overload]

    assert raised.value.declaration == decl
    assert raised.value.no_verdict.reason == "unclassified"
    assert raised.value.no_verdict.stage == "binding"
