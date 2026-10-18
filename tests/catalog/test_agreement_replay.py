"""Production bindings and completed batches replay without executable sources."""

from __future__ import annotations

import struct
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
import yaml
from pydantic import JsonValue

from aratest.ara import AraArtifact
from aratest.catalog.agreement import (
    REFERENCE_AGREEMENT,
    AgreementCase,
    AgreementDomain,
    AgreementInput,
    ComputationIdentity,
    TensorSnapshot,
    agreement_digest,
)
from aratest.claims import Case, CaseBatch, Coverage, RelationRegistry, bind, check
from aratest.records import load_record, replay, save_record


@pytest.mark.parametrize("candidate", [1.0, 2.0])
def test_saved_completed_observation_replays_after_source_and_artifact_deletion(
    candidate: float,
) -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "original.py"
        source.write_text(
            "raise RuntimeError('binding must not execute this source')\n", encoding="utf-8"
        )
        implementation = ComputationIdentity.model_validate(
            {
                "computation_id": "author",
                "entry_point": "original:f",
                "provenance": "author_shipped",
                "files": [{"path": str(source), "sha256": "recorded-original-source"}],
                "configuration_digest": "config",
                "source_anchors": ["original.py:1"],
            }
        )
        reference = ComputationIdentity.model_validate(
            {
                "computation_id": "reference",
                "entry_point": "reference:f",
                "provenance": "official_solution",
                "files": [{"path": "absent-reference.py", "sha256": "recorded-reference-source"}],
                "configuration_digest": "config",
                "source_anchors": ["reference.py:1"],
            }
        )
        inputs = []
        for index in range(2):
            input_payload: dict[str, JsonValue] = {
                "tensors": {},
                "arguments": {"x": index},
                "layouts": {},
                "state_ids": {},
            }
            inputs.append(
                AgreementInput.model_validate(
                    {
                        "input_id": f"input-{index}",
                        **input_payload,
                        "input_digest": agreement_digest(input_payload),
                    }
                )
            )
        payload: dict[str, JsonValue] = {
            "obligation": "Function output agreement",
            "source_domain": "All two source inputs",
            "preconditions": ["No overflow"],
            "implementation": implementation.model_dump(mode="json"),
            "reference": reference.model_dump(mode="json"),
            "arithmetic": "IEEE binary64",
            "comparison": {"mode": "exact"},
            "coverage": {
                "mode": "finite_exhaustive",
                "description": "Two",
                "completeness_basis": "Source enumerates only zero and one",
                "source_anchors": ["source.md:1"],
            },
            "inputs": [
                {
                    "input": value.model_dump(mode="json"),
                    "output_shape": [1],
                    "output_dtype": "float64",
                }
                for value in inputs
            ],
            "environment_digest": "env",
        }
        domain = AgreementDomain.model_validate(
            {**payload, "registration_digest": agreement_digest(payload)}
        )
        claims = root / "logic/claims.md"
        claims.parent.mkdir(parents=True)
        claims.write_text(
            "# Claims\n\n## C01: Agreement\n- **Statement**: The original function agrees with the official reference.\n- **Conditions**: Exactly the two source inputs.\n- **Status**: supported\n- **Falsification criteria**: A completed output differs.\n- **Proof**: [E01]\n- **Tags**: agreement\n",
            encoding="utf-8",
        )
        spec = root / "aratest/spec.yaml"
        spec.parent.mkdir(parents=True)
        spec.write_text(
            yaml.safe_dump(
                {
                    "format_version": 7,
                    "evidence": {},
                    "claims": [
                        {
                            "claim_id": "C01",
                            "properties": [
                                {"kind": "reference_agreement", **domain.model_dump(mode="json")}
                            ],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        artifact = AraArtifact.load(root)
        (declaration,) = artifact.declarations()
        registry = RelationRegistry([REFERENCE_AGREEMENT])
        bound = bind(declaration, artifact, case_model=AgreementCase, relations=registry)
        output = TensorSnapshot(
            shape=(1,), dtype="float64", device="cpu", data_hex=struct.pack("<d", 1.0).hex()
        )
        case = Case[AgreementCase](
            case_id="completed-one",
            value=AgreementCase(
                registration_digest=domain.registration_digest,
                input=inputs[0],
                implementation=implementation,
                reference=reference,
                environment_digest="env",
                candidate_output=TensorSnapshot(
                    shape=(1,),
                    dtype="float64",
                    device="cpu",
                    data_hex=struct.pack("<d", candidate).hex(),
                ),
                reference_output=output,
            ),
        )
        batch = CaseBatch[AgreementCase](
            schema_ref=AgreementCase.case_schema,
            cases=(case,),
            coverage=Coverage(expected=1, obtained=1, complete=True),
        )
        result = check(bound, batch)
        binding = result.record.checks[0].inputs.binding
        assert binding.claim_statement == artifact.claim("C01").statement
        assert binding.claim_conditions == artifact.claim("C01").conditions
        assert binding.domain == domain.model_dump(mode="json")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "agreement-record.json"
        save_record(result.record, path)
        restored = load_record(path)
    (entry,) = replay(restored, relations=registry).entries
    assert entry.matches
    assert not entry.drift
    assert entry.recomputed.record == result.record
    assert entry.recomputed.outcome == result.outcome
