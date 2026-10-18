# Reference agreement

`reference_agreement` checks that an implementation produces the same outputs
as a reference on a set of inputs registered before either one ran. You seal
the inputs, the two computations and the comparison rule into a registration;
a producer runs both computations and saves their outputs as cases; aratest
compares the saved outputs. aratest never runs or opens either computation,
so binding, checking and replay need only the saved data.

| Observations | Outcome |
|---|---|
| A completed registered input whose outputs disagree | `Violated`, with the input as a replayable counterexample |
| Every input agrees, coverage `sampled` | `Inconclusive`: agreement on a sample proves nothing about the rest |
| Every input agrees, coverage `finite_exhaustive` | `Holds` |
| Some registered input not observed, or observations of one input that disagree with each other | `Inconclusive` |
| The batch's coverage is incomplete or has rejected cases | `NoVerdict` (the check gate withholds a verdict) |

Use it for functional claims such as "the fast kernel matches the reference
on these inputs". Claims about reported numbers belong to
[numeric constraints](numeric-constraints.md), and claims that need repeated
experiments to the [generative relations](relations.md).

## A worked example

The ARA `relu-ara` claims:

```markdown
## C01: The fast ReLU6 matches the reference
- **Statement**: The fast ReLU6 kernel returns exactly the reference output on the three test vectors listed in the appendix.
- **Conditions**: float64 inputs on CPU.
...
```

The implementation under test, `candidate.py`, forgets the lower clamp:

```python
def relu6(x: list[float]) -> list[float]:
    return [min(v, 6.0) for v in x]
```

and the reference, `reference.py`, is:

```python
def relu6(x: list[float]) -> list[float]:
    return [min(max(v, 0.0), 6.0) for v in x]
```

The check takes three steps, each a script run with `python`.

### 1. Seal the inputs and the domain

`register.py` records each input's tensor bytes and layout, the source hashes
of both computations, the comparison rule and the coverage, then seals each
input and the whole domain with [`agreement_digest`](../reference/catalog.md),
a SHA-256 of canonical JSON. Changing any sealed value afterwards makes
validation fail, so it needs a new registration.

```python
import hashlib
import struct
import sys
from pathlib import Path

from pydantic import JsonValue

from aratest.catalog.agreement import (
    AgreementDomain,
    AgreementInput,
    ComputationIdentity,
    TensorSnapshot,
    agreement_digest,
)

VECTORS = {"v1": [0.5, 3.0, 7.0], "v2": [6.0, 0.0, 2.5], "v3": [-1.0, 4.0, 9.5]}


def tensor(values: list[float]) -> TensorSnapshot:
    data = struct.pack(f"<{len(values)}d", *values).hex()
    return TensorSnapshot(shape=(len(values),), dtype="float64", device="cpu", data_hex=data)


def identity(computation_id: str, path: str, provenance: str) -> ComputationIdentity:
    return ComputationIdentity.model_validate(
        {
            "computation_id": computation_id,
            "entry_point": f"{path.removesuffix('.py')}:relu6",
            "provenance": provenance,
            "files": [
                {"path": path, "sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest()}
            ],
            "configuration_digest": agreement_digest({}),
            "source_anchors": [f"{path}:1"],
        }
    )


def sealed_input(input_id: str, values: list[float]) -> AgreementInput:
    payload: dict[str, JsonValue] = {
        "tensors": {"x": tensor(values).model_dump(mode="json")},
        "arguments": {},
        "layouts": {"x": {"strides": [1], "storage_offset": 0, "contiguous": True}},
        "state_ids": {},
    }
    return AgreementInput.model_validate(
        {"input_id": input_id, **payload, "input_digest": agreement_digest(payload)}
    )


implementation = identity("fast", "candidate.py", "supplied_implementation")
reference = identity("reference", "reference.py", "official_solution")
payload: dict[str, JsonValue] = {
    "obligation": "relu6 returns the reference output on each listed vector",
    "source_domain": "The three test vectors listed in the appendix",
    "preconditions": ["float64 inputs on CPU"],
    "implementation": implementation.model_dump(mode="json"),
    "reference": reference.model_dump(mode="json"),
    "arithmetic": "IEEE 754 binary64",
    "comparison": {"mode": "exact"},
    "coverage": {
        "mode": "finite_exhaustive",
        "description": "All three listed vectors",
        "completeness_basis": "The appendix lists exactly these three vectors",
        "source_anchors": ["appendix.md:12"],
    },
    "inputs": [
        {
            "input": sealed_input(name, values).model_dump(mode="json"),
            "output_shape": [3],
            "output_dtype": "float64",
        }
        for name, values in VECTORS.items()
    ],
    "environment_digest": agreement_digest({"python": sys.version}),
}
domain = AgreementDomain.model_validate(
    {**payload, "registration_digest": agreement_digest(payload)}
)
Path("registration.json").write_text(domain.model_dump_json(indent=2), encoding="utf-8")
print(f"registered {len(domain.inputs)} inputs")
```

### 2. Run the computations and save the cases

`produce.py` is the producer. For each registered input it runs both
computations and saves one [`AgreementCase`](../reference/catalog.md) with the
actual outputs, then saves the batch with its real coverage:

```python
import struct
from pathlib import Path

import candidate
import reference
from aratest.catalog.agreement import AgreementCase, AgreementDomain, TensorSnapshot
from aratest.claims import Case, CaseBatch, Coverage

domain = AgreementDomain.model_validate_json(Path("registration.json").read_text(encoding="utf-8"))


def floats(snapshot: TensorSnapshot) -> list[float]:
    return [v for (v,) in struct.iter_unpack("<d", bytes.fromhex(snapshot.data_hex))]


def tensor(values: list[float]) -> TensorSnapshot:
    data = struct.pack(f"<{len(values)}d", *values).hex()
    return TensorSnapshot(shape=(len(values),), dtype="float64", device="cpu", data_hex=data)


cases = []
for member in domain.inputs:
    x = floats(member.input.tensors["x"])
    case = AgreementCase(
        registration_digest=domain.registration_digest,
        input=member.input,
        implementation=domain.implementation,
        reference=domain.reference,
        environment_digest=domain.environment_digest,
        candidate_output=tensor(candidate.relu6(x)),
        reference_output=tensor(reference.relu6(x)),
    )
    cases.append(Case[AgreementCase](case_id=member.input.input_id, value=case))

batch = CaseBatch[AgreementCase](
    schema_ref=AgreementCase.case_schema,
    cases=tuple(cases),
    coverage=Coverage(expected=len(domain.inputs), obtained=len(cases), complete=True),
)
Path("batch.json").write_text(batch.model_dump_json(indent=2), encoding="utf-8")
print(f"saved {len(cases)} cases")
```

### 3. Bind, check, save and replay

`check_agreement.py` binds the registration to claim `C01`, checks the saved
batch, saves the [check record](../reference/records.md), and replays it:

```python
from pathlib import Path

from aratest.ara import AraArtifact
from aratest.catalog.agreement import REFERENCE_AGREEMENT, AgreementCase, AgreementDomain
from aratest.claims import CaseBatch, Declaration, RelationRegistry, bind, check
from aratest.records import load_record, replay, save_record

domain = AgreementDomain.model_validate_json(Path("registration.json").read_text(encoding="utf-8"))
batch = CaseBatch[AgreementCase].model_validate_json(Path("batch.json").read_text(encoding="utf-8"))

artifact = AraArtifact.load(Path("relu-ara"))
declaration = Declaration(claim_id="C01", kind="reference_agreement", domain=domain)
registry = RelationRegistry([REFERENCE_AGREEMENT])
bound = bind(declaration, artifact, case_model=AgreementCase, relations=registry)
result = check(bound, batch)
print(result.outcome.tag, result.refinement)

save_record(result.record, Path("agreement-record.json"))
(entry,) = replay(load_record(Path("agreement-record.json")), relations=registry).entries
print(f"replay matches={entry.matches} drift={entry.drift}")
```

```console
$ python register.py && python produce.py && python check_agreement.py
registered 3 inputs
saved 3 cases
violated label='reference_mismatch' note=''
replay matches=True drift=False
```

Binding snapshots the claim's statement and conditions into the record.
Whether the registration really expresses that claim is for you to review.

### Inspect the mismatch

The record holds everything the check used, so it replays with the ARA and
both source files gone, from the command line or from Python:

```console
$ mkdir moved && mv relu-ara candidate.py reference.py moved/
$ aratest replay agreement-record.json
agreement-record.json:
  C01 reference_agreement@1: matches
    recorded:   violated (witnesses: v3)
      refinement: reference_mismatch
    recomputed: violated (witnesses: v3)
      refinement: reference_mismatch
exit code 1
```

The witness detail is JSON holding the input, both outputs, both computation
identities, the environment and registration digests, the comparison rule,
the coverage, the failed condition and, for a value mismatch, the first
differing coordinate and values:

```python
import json
import sys
from pathlib import Path

from aratest.catalog.agreement import REFERENCE_AGREEMENT
from aratest.claims import RelationRegistry, Violated
from aratest.records import load_record, replay

report = replay(load_record(Path(sys.argv[1])), relations=RelationRegistry([REFERENCE_AGREEMENT]))
for entry in report.entries:
    outcome = entry.recomputed.outcome
    if isinstance(outcome, Violated):
        for witness in outcome.witnesses:
            detail = json.loads(witness.detail)
            print(witness.case_id, sorted(detail))
            for key in (
                "failed_condition",
                "first_differing_coordinate",
                "candidate_value",
                "reference_value",
            ):
                print(f"  {key}: {detail[key]}")
```

```console
$ python inspect_record.py agreement-record.json
v3 ['arithmetic', 'candidate_output', 'candidate_value', 'comparison', 'coverage', 'environment_digest', 'failed_condition', 'first_differing_coordinate', 'implementation', 'input', 'input_digest', 'reference', 'reference_output', 'reference_value', 'registered_output_dtype', 'registered_output_shape', 'registration_digest']
  failed_condition: value
  first_differing_coordinate: [0]
  candidate_value: -1.0
  reference_value: 0.0
```

On `v3 = [-1.0, 4.0, 9.5]` the candidate returns `-1.0` where the reference
returns `0.0`. With the lower clamp added to `candidate.py`, the source hash
changes, so you register again, rerun the producer, and check:

```console
$ python register.py && python produce.py && python check_agreement.py
registered 3 inputs
saved 3 cases
holds label='finite_exhaustive' note=''
replay matches=True drift=False
```

With `"mode": "sampled"` in the coverage, the same agreeing outputs give
`inconclusive label='sampled'`.

## The registration

An [`AgreementDomain`](../reference/catalog.md) has these fields:

| Field | Meaning |
|---|---|
| `obligation`, `source_domain`, `preconditions` | What the source claims, over which inputs, under which conditions. |
| `implementation`, `reference` | `ComputationIdentity`: ID, entry point, `provenance`, source files with SHA-256, configuration digest, source anchors. |
| `arithmetic` | The execution semantics the source states, recorded as text. |
| `comparison` | `{mode: exact}` or `{mode: absolute, tolerance, source_anchor, justification}`. |
| `coverage` | `DomainCoverage`: `mode` (`sampled` or `finite_exhaustive`), `description`, `completeness_basis`, `source_anchors`. |
| `inputs` | Each `RegisteredInput`: the sealed `AgreementInput` and the expected `output_shape` and `output_dtype`. |
| `environment_digest`, `registration_digest` | The environment identity, and the seal over everything else. |

An `AgreementInput` holds named tensors (`TensorSnapshot`: shape, dtype,
device and little-endian bytes as lowercase hex; dtype `bool`, `int32`,
`int64`, `float32` or `float64`), one `TensorLayout` (strides, storage offset,
contiguity) per tensor, scalar JSON `arguments`, and `state_ids`, sealed by
`input_digest`. Validation rejects altered digests, duplicate input IDs, and
one payload registered twice under different IDs.

`provenance` is `author_shipped`, `official_solution`, `library_reference` or
`supplied_implementation`. Use `supplied_implementation` for code you supply,
including a modified variant; a `library_reference` cannot be the
implementation under test. The labels record what you state; they verify
nothing.

## Coverage

Declare `sampled` unless the source defines a finite domain and the
registration lists every member of it. `finite_exhaustive` requires a
`completeness_basis` and at least one source anchor, and is the only way to
reach `Holds`: every registered input must then have an agreeing observation,
and repeated observations of one input must be identical. A mismatch on any
completed registered input is `Violated` under either mode.

Keep execution failures and dropped attempts in the batch's `Coverage`. A
batch whose coverage is incomplete gets no verdict:

```text
tag='no_verdict' reason='incomplete_coverage' detail='v3: the candidate crashed'
```

To check the completed subset on its own, register it as its own domain.

## Comparison

`exact` compares the saved values for equality: integers without conversion
to floating point, and `-0.0` equal to `0.0`. `absolute` accepts
`|candidate - reference| <= tolerance`, computed exactly on the saved values;
use it only when the source states the tolerance, and cite it in
`source_anchor`. Neither applies a printed-precision band, a relative
tolerance, or a rounding allowance.

Checks run in this order: the reference output must match the registered
shape and dtype and be finite, otherwise the case is refused with an error;
then the candidate's shape, dtype, and values are compared, and the first
failure is the `failed_condition` (`shape`, `dtype` or `value`). A nonfinite
candidate value is a value mismatch. A case whose registration digest,
computations, environment or input differ from the registration is refused:
`check` raises `ValueError` (for example `case environment differs from the
registered environment`) instead of counting it as a counterexample.

## What the producer must guarantee

aratest checks the saved records, not how they were made. The producer must
verify the source file hashes, reconstruct each registered input with its
layout and state, enforce the preconditions, record the real environment, and
make sure the outputs came from the declared computations. Copying identity
fields into a case, as `produce.py` does, does not prove any of that.

## Declaring it in `spec.yaml`

A `reference_agreement` property can also live in `aratest/spec.yaml`, with
the registration's fields next to `kind: reference_agreement`;
`artifact.declarations()` then returns it, and `aratest validate` checks that
it binds. `aratest test` does not run computations, so without saved cases it
reports the property as undecided:

```console
$ aratest test relu-ara
ARA: relu-ara

C01: undecided
  reference_agreement@1: no verdict (missing_evidence): not checked on reported evidence: kind 'reference_agreement' needs aratest.reference-agreement-case@1 cases from an experiment

0 hold, 0 violated, 1 undecided; exit code 4
```
