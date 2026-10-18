"""Reference agreement over sealed inputs and saved outputs; binding and replay execute nothing."""

from __future__ import annotations

import json
from typing import ClassVar

from aratest.catalog._agreement_compare import compare_outputs
from aratest.catalog._agreement_models import (
    AbsoluteComparison,
    AgreementCase,
    AgreementDomain,
    AgreementInput,
    AgreementMark,
    AgreementState,
    ComputationIdentity,
    DomainCoverage,
    ExactComparison,
    RegisteredInput,
    SourceIdentity,
    TensorDtype,
    TensorLayout,
    TensorSnapshot,
    agreement_digest,
)
from aratest.claims import (
    Artifact,
    Binding,
    Case,
    Decided,
    Holds,
    Inconclusive,
    MonoidalRelation,
    Refinement,
    Violated,
    Witness,
)

__all__ = [
    "REFERENCE_AGREEMENT",
    "AbsoluteComparison",
    "AgreementCase",
    "AgreementDomain",
    "AgreementInput",
    "ComputationIdentity",
    "DomainCoverage",
    "ExactComparison",
    "RegisteredInput",
    "SourceIdentity",
    "TensorDtype",
    "TensorLayout",
    "TensorSnapshot",
    "agreement_digest",
]


class ReferenceAgreementRelation(MonoidalRelation[AgreementDomain, AgreementCase, AgreementState]):
    """A completed mismatch refutes agreement; only declared finite exhaustion confirms it."""

    kind: ClassVar[str] = "reference_agreement"
    version: ClassVar[str] = "1"
    domain_model: type[AgreementDomain] = AgreementDomain
    case_model: type[AgreementCase] = AgreementCase

    def bind(
        self, claim_id: str, domain: AgreementDomain, art: Artifact
    ) -> Binding[AgreementDomain, AgreementCase]:
        claim = art.claim(claim_id)
        return Binding[AgreementDomain, AgreementCase](
            claim_id=claim_id,
            revision=art.revision,
            domain=domain,
            claim_statement=claim.statement,
            claim_conditions=claim.conditions,
        )

    def observe(
        self, binding: Binding[AgreementDomain, AgreementCase], case: Case[AgreementCase]
    ) -> AgreementState:
        domain = binding.domain
        value = case.value
        if value.registration_digest != domain.registration_digest:
            raise ValueError("case registration differs from the bound registration")
        if value.implementation != domain.implementation or value.reference != domain.reference:
            raise ValueError(
                "case computation source or configuration differs from the registration"
            )
        if value.environment_digest != domain.environment_digest:
            raise ValueError("case environment differs from the registered environment")
        member = next(
            (member for member in domain.inputs if member.input.input_id == value.input.input_id),
            None,
        )
        if member is None:
            raise ValueError("case input identity is not registered")
        payload = value.input.model_dump(mode="json", exclude={"input_id", "input_digest"})
        if (
            agreement_digest(payload) != value.input.input_digest
            or value.input.input_digest != member.input.input_digest
            or value.input != member.input
        ):
            raise ValueError("case input does not match its exact registered payload and layout")
        failed_condition, coordinate, candidate_value, reference_value = compare_outputs(
            member, value.candidate_output, value.reference_output, domain.comparison
        )
        detail = json.dumps(
            {
                "registration_digest": domain.registration_digest,
                "input": value.input.model_dump(mode="json"),
                "input_digest": value.input.input_digest,
                "implementation": value.implementation.model_dump(mode="json"),
                "reference": value.reference.model_dump(mode="json"),
                "candidate_output": value.candidate_output.model_dump(mode="json"),
                "reference_output": value.reference_output.model_dump(mode="json"),
                "environment_digest": value.environment_digest,
                "registered_output_shape": list(member.output_shape),
                "registered_output_dtype": member.output_dtype,
                "failed_condition": failed_condition,
                "first_differing_coordinate": coordinate,
                "candidate_value": candidate_value,
                "reference_value": reference_value,
                "comparison": domain.comparison.model_dump(mode="json"),
                "arithmetic": domain.arithmetic,
                "coverage": domain.coverage.model_dump(mode="json"),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return AgreementState(
            marks=frozenset(
                {
                    AgreementMark(
                        registration_digest=domain.registration_digest,
                        input_id=value.input.input_id,
                        input_digest=value.input.input_digest,
                        case_id=case.case_id,
                        failed_condition=failed_condition,
                        detail=detail,
                    )
                }
            )
        )

    def empty(self, domain: AgreementDomain) -> AgreementState:
        return AgreementState()

    def combine(self, left: AgreementState, right: AgreementState) -> AgreementState:
        return AgreementState(marks=left.marks | right.marks)

    def decide(self, domain: AgreementDomain, state: AgreementState) -> Decided:
        declared = {member.input.input_id: member.input.input_digest for member in domain.inputs}
        admissible = {
            mark
            for mark in state.marks
            if mark.registration_digest == domain.registration_digest
            and declared.get(mark.input_id) == mark.input_digest
        }
        failures = [mark for mark in admissible if mark.failed_condition is not None]
        if failures:
            witness = min(
                failures,
                key=lambda mark: (mark.input_id, mark.input_digest, mark.case_id, mark.detail),
            )
            return Decided(
                outcome=Violated(
                    witnesses=(Witness(case_id=witness.case_id, detail=witness.detail),)
                ),
                basis="reference_mismatch",
                note="A completed registered observation violates the output agreement condition.",
            )
        by_input: dict[str, set[str]] = {}
        for mark in admissible:
            by_input.setdefault(mark.input_id, set()).add(mark.detail)
        missing = sorted(declared.keys() - by_input.keys())
        conflicts = sorted(input_id for input_id, traces in by_input.items() if len(traces) > 1)
        note = json.dumps(
            {
                "coverage": domain.coverage.model_dump(mode="json"),
                "registered_inputs": sorted(declared),
                "observed_inputs": sorted(by_input),
                "missing_inputs": missing,
                "conflicting_inputs": conflicts,
                "inadmissible_observations": len(state.marks - admissible),
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        if conflicts or state.marks - admissible:
            return Decided(outcome=Inconclusive(), basis="conflicting_observations", note=note)
        if missing:
            return Decided(outcome=Inconclusive(), basis="missing_inputs", note=note)
        if domain.coverage.mode == "sampled":
            return Decided(outcome=Inconclusive(), basis="sampled", note=note)
        return Decided(outcome=Holds(), basis="finite_exhaustive", note=note)

    def refine(self, domain: AgreementDomain, decided: Decided) -> Refinement | None:
        return Refinement(label=decided.basis) if decided.basis else None


REFERENCE_AGREEMENT: ReferenceAgreementRelation = ReferenceAgreementRelation()
