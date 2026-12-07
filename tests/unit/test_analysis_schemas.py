import pytest
from pydantic import ValidationError

from app.schemas.analysis import HighRiskQuery, VariantQuery


def test_variant_query_has_no_filters_by_default() -> None:
    assert VariantQuery().model_dump(exclude_none=True) == {}


@pytest.mark.parametrize(
    "bounds",
    [{"min_quality": 50, "max_quality": 10}, {"min_af": 0.5, "max_af": 0.1}],
)
def test_variant_query_rejects_minimum_above_maximum(bounds: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        VariantQuery.model_validate(bounds)


def test_variant_query_accepts_equal_bounds() -> None:
    assert VariantQuery(min_af=0.2, max_af=0.2).min_af == 0.2


@pytest.mark.parametrize("field", ["min_af", "max_af"])
@pytest.mark.parametrize("value", [-0.1, 1.1])
def test_variant_query_rejects_frequency_outside_zero_to_one(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        VariantQuery.model_validate({field: value})


def test_variant_query_normalizes_significance() -> None:
    assert VariantQuery(significance=" Likely pathogenic ").significance == "Likely_pathogenic"


@pytest.mark.parametrize("value", ["na", "-"])
def test_variant_query_rejects_missing_value_as_significance(value: str) -> None:
    with pytest.raises(ValidationError):
        VariantQuery(significance=value)


def test_variant_query_rejects_blank_text() -> None:
    with pytest.raises(ValidationError):
        VariantQuery(gene="  ")


def test_high_risk_query_defaults() -> None:
    assert HighRiskQuery().model_dump() == {"min_qual": 100, "min_af": 0.1}


def test_high_risk_query_rejects_frequency_above_one() -> None:
    with pytest.raises(ValidationError):
        HighRiskQuery(min_af=2)
