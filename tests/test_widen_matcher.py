"""Tests for the widen-value classifier (`aratest.catalog.reported._widen`).

Direct unit tests of the matcher across the phrasing matrix (explicit
exclusions, closed enumerated scopes, universal phrasing, conservative
abstention), plus false-positive guards for substring hazards (value "C"
inside "except", "1000" inside "10000").
Each claim is classified as the `comparative` relation classifies it: its
conditions when present, else its statement (`widen_ground`).
"""

from __future__ import annotations

import pytest

from aratest.catalog.reported._widen import (
    WidenClassification,
    classify_widen_text,
    widen_ground,
)
from aratest.schema import Claim

# A claim statement from the LCA-on-the-Line paper (a six-field claim with no conditions).
_LCA_C01_STATEMENT = (
    "The in-distribution LCA distance (using information content) on ImageNet strongly "
    "and linearly correlates with OOD Top-1 accuracy for both VMs and VLMs combined "
    "(R²>0.7, PEA>0.7) on all four severely shifted OOD datasets (ImageNet-S, "
    "ImageNet-R, ImageNet-A, ObjectNet), while in-distribution Top-1 accuracy fails to "
    "unify both families (R²≈0 on ImageNet-A for all 75 models combined)."
)


def classify_widen_value(claim: Claim, value: str) -> WidenClassification:
    return classify_widen_text(widen_ground(claim.statement, claim.conditions), value)


def _synthetic_claim(statement: str, conditions: str | None = None) -> Claim:
    return Claim.model_validate(
        {
            "id": "C01",
            "statement": statement,
            "conditions": conditions,
            "status": "hypothesis",
            "falsification_criteria": "stub criteria",
            "proof": ["E01"],
            "tags": ["stub"],
        }
    )


# --- phrasing matrix ----------------------------------------------------------

_MATRIX: list[tuple[str, str, WidenClassification]] = [
    # Explicit exclusion (route a), several phrasings of the same carve-out.
    ("holds everywhere excluding ImageNet-v2", "ImageNet-v2", "declared"),
    ("the correlation does not hold on ImageNet-v2", "ImageNet-v2", "declared"),
    ("holds everywhere except ImageNet-v2", "ImageNet-v2", "declared"),
    ("ImageNet-v2 is excluded from the evaluation", "ImageNet-v2", "declared"),
    ("evaluated without ImageNet-v2", "ImageNet-v2", "declared"),
    # Alias normalization: table abbreviation vs claim-text full name.
    ("holds everywhere except ImageNet-v2", "ImgN-v2", "declared"),
    ("holds everywhere except ImgN-v2", "ImageNet-v2", "declared"),
    # Closed enumerated scope (route b) omitting the value.
    (
        "improves accuracy on all four OOD datasets "
        "(ImageNet-S, ImageNet-R, ImageNet-A, ObjectNet)",
        "ImgN-v2",
        "declared",
    ),
    ("improves accuracy on ImageNet-S, ImageNet-R, and ObjectNet", "ImgN-v2", "declared"),
    ("Scope: ImgN-S, ImgN-R, ImgN-A, ObjNet", "ImgN-v2", "declared"),
    # Numeric kinship: an all-numeric enumeration omitting an all-numeric value.
    ("accuracy improves for k in {1000, 2000, 3000, 4000}", "5000", "declared"),
    # Universal/open phrasing, no enumeration → the caught fault.
    ("improves accuracy across all OOD datasets", "ImageNet-v2", "undeclared"),
    ("consistently improves accuracy on OOD benchmarks", "ImageNet-v2", "undeclared"),
    # Ambiguous: scope words but no parseable enumeration, value unmentioned.
    ("holds on several shifted benchmarks", "ImageNet-v2", "ambiguous"),
    # Ambiguous: value mentioned but with no exclusion cue nearby.
    ("the correlation also holds on ImageNet-v2", "ImageNet-v2", "ambiguous"),
    # An unrelated exclusion phrase (outside the cue window) does not flip
    # the mention into "declared".
    (
        "Holds on ImageNet-v2 and other benchmarks broadly, except under label noise",
        "ImageNet-v2",
        "ambiguous",
    ),
    # Bigram guard: inclusive "not only / not just" constructions *include*
    # the value, so their bare "not" must NOT count as an exclusion cue —
    # "declared" here would mask an over_claim as documented_boundary. The
    # guarded mention is left with no valid cue → rule 2 → "ambiguous"
    # (undeclared is not required; the mention's role stays unadjudicated).
    ("improves not only on ImageNet-v2 but everywhere", "ImageNet-v2", "ambiguous"),
    (
        "holds not only on ImageNet-v2 but also on all other shifts",
        "ImageNet-v2",
        "ambiguous",
    ),
    ("gains are not just visible on ImageNet-v2", "ImageNet-v2", "ambiguous"),
    # …while a genuinely negating "not" still counts (the guard must not
    # drop "not" outright).
    ("this does not hold on ImageNet-v2", "ImageNet-v2", "declared"),
    # Ambiguous: value is a member of the claim's own enumeration, yet the
    # spec widened it — a spec/claim disagreement the matcher won't adjudicate.
    ("accuracy improves for k in {1000, 2000, 3000, 4000}", "1000", "ambiguous"),
    # Ambiguous: an enumeration of a different kind (metrics) never counts as
    # a closed scope for a dataset value, even with universal cues present.
    ("improves metrics (R2>0.7, PEA>0.7) across all settings", "ImageNet-v2", "ambiguous"),
    # Ambiguous: an unparsed exclusion hedge blocks a confident over_claim.
    ("all methods work except when noted", "ImageNet-v2", "ambiguous"),
    # A real claim statement: "(ImageNet-S, ImageNet-R, ImageNet-A, ObjectNet)"
    # is a closed enumeration omitting ImageNet-v2 -> declared.
    (_LCA_C01_STATEMENT, "ImgN-v2", "declared"),
    # Its four in-scope table values are MEMBERS of the enumeration, so they
    # must never classify as "declared" (mentioned without an exclusion cue).
    (_LCA_C01_STATEMENT, "ImgN-S", "ambiguous"),
    (_LCA_C01_STATEMENT, "ImgN-R", "ambiguous"),
    (_LCA_C01_STATEMENT, "ImgN-A", "ambiguous"),
    (_LCA_C01_STATEMENT, "ObjNet", "ambiguous"),
    # Documented trade-off (see rule 3 in `_widen`'s module docstring): when a
    # kinship enumeration coexists with universal phrasing, the
    # closed-enumeration route wins -> "declared". Right when the parenthetical
    # is exhaustive (the usual pattern), but it masks an over_claim when the
    # list was merely exemplary; telling the two apart needs robust Conditions
    # parsing.
    ("consistently improves on all benchmarks (F-MNIST, SVHN, CIFAR-10)", "CIFAR-100", "declared"),
    # "S" must not match inside "datasets"/"shifted"; with universal cues and
    # no enumeration this is a plain undeclared, not a false "declared".
    ("results improve on all shifted datasets", "S", "undeclared"),
    # A value with no tokens to match abstains.
    ("improves accuracy across all OOD datasets", "---", "ambiguous"),
]


@pytest.mark.parametrize(("statement", "value", "expected"), _MATRIX)
def test_statement_grounded_matrix(
    statement: str, value: str, expected: WidenClassification
) -> None:
    claim = _synthetic_claim(statement=statement, conditions=None)

    assert classify_widen_value(claim, value) == expected


def test_conditions_take_precedence_over_statement() -> None:
    claim = _synthetic_claim(
        statement="improves accuracy across all OOD datasets",
        conditions="holds everywhere except ImageNet-v2",
    )

    assert classify_widen_value(claim, "ImageNet-v2") == "declared"


# --- false-positive guards (substring hazards) --------------------------------


def test_value_c_never_matches_inside_except() -> None:
    claim = _synthetic_claim("all methods work except when noted")

    assert classify_widen_value(claim, "C") != "declared"


def test_value_1000_never_matches_inside_10000() -> None:
    claim = _synthetic_claim("trained on 10000 samples across all datasets")

    assert classify_widen_value(claim, "1000") != "declared"


# --- enumeration surface boundaries -------------------------------------------

_ENUMERATION_BOUNDARIES: list[tuple[str, WidenClassification]] = [
    # A preposition-led list ending in "and" is a closed scope.
    ("holds across ImageNet-A, ImageNet-R, and ImageNet-S", "declared"),
    # Cue and "and" match in any case, including the long s (U+017F).
    ("HOLDS ACROSS ImageNet-A, ImageNet-R AND ImageNet-S", "declared"),
    ("holds acro\u017fs ImageNet-A, ImageNet-R and ImageNet-S", "declared"),
    # A clause break inside the list stops it; the universal cue then decides.
    ("holds across ImageNet-A, ImageNet-R; and ImageNet-S", "undeclared"),
    # "and" must be a whole word.
    ("holds across ImageNet-A, ImageNet-R, andImageNet-S", "undeclared"),
    # A cue must be a whole word: "in" inside "within" is not one.
    ("holds within ImageNet-A, ImageNet-R and ImageNet-S", "ambiguous"),
    # Only an innermost bracket pair counts as a list.
    ("holds everywhere (ImageNet-A, ImageNet-R)", "declared"),
    ("holds everywhere (ImageNet-A, (see) ImageNet-R)", "ambiguous"),
    ("holds everywhere {ImageNet-A, ImageNet-R}", "declared"),
    # A colon list runs to the next clause break or newline.
    ("Scope: ImageNet-A, ImageNet-R", "declared"),
    ("Scope:\nImageNet-A, ImageNet-R", "declared"),
    ("Scope: all\nImageNet-A, ImageNet-R", "undeclared"),
]


@pytest.mark.parametrize(("statement", "expected"), _ENUMERATION_BOUNDARIES)
def test_enumeration_surface_boundaries(statement: str, expected: WidenClassification) -> None:
    """An omitted value of the enumerated kind is declared only by a recognized list."""

    claim = _synthetic_claim(statement)

    assert classify_widen_value(claim, "ImageNet-V2") == expected
