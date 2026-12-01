"""Query and response schemas of the analysis endpoints."""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.parsers.clinvar import Assembly, normalize_significance
from app.schemas.vcf_file import VariantRead

Frequency = Field(default=None, ge=0, le=1)


class VariantQuery(BaseModel):
    """Filters of the variant query; every bound is inclusive and every filter optional."""

    model_config = ConfigDict(str_strip_whitespace=True)

    min_quality: float | None = None
    max_quality: float | None = None
    min_af: float | None = Frequency
    max_af: float | None = Frequency
    chrom: str | None = Field(default=None, min_length=1, max_length=100)
    gene: str | None = Field(default=None, min_length=1, max_length=100)
    significance: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("significance")
    @classmethod
    def _normalize_significance(cls, value: str | None) -> str | None:
        """Accept "Likely pathogenic" as well as "Likely_pathogenic"; reject "na" and "-"."""
        if value is None:
            return None
        normalized = normalize_significance(value)
        if normalized is None:
            raise ValueError("significance must name a clinical significance")
        return normalized

    @model_validator(mode="after")
    def _check_ranges(self) -> Self:
        """A minimum above its maximum can match nothing, so it is a client error."""
        for low, high, name in (
            (self.min_quality, self.max_quality, "quality"),
            (self.min_af, self.max_af, "af"),
        ):
            if low is not None and high is not None and low > high:
                raise ValueError(f"min_{name} must not be greater than max_{name}")
        return self


class HighRiskQuery(BaseModel):
    """Thresholds of the high-risk report; both bounds are inclusive."""

    min_qual: float = 100
    min_af: float = Field(default=0.1, ge=0, le=1)


class AnnotationRead(BaseModel):
    """An annotation of a variant as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    annotation_file_id: UUID
    gene: str | None
    clinical_significance: str | None


class AnnotatedVariantRead(VariantRead):
    """A variant with every annotation it has."""

    annotations: list[AnnotationRead]


class AnnotationRunRead(BaseModel):
    """Outcome of an annotation run."""

    vcf_file_id: UUID
    assembly: Assembly
    annotation_files: int
    entries: int
    annotations: int
    annotated_variants: int


class QualityStats(BaseModel):
    """Statistics of the QUAL values of a VCF file; variants without QUAL are not counted."""

    count: int
    mean: float | None
    median: float | None
    min: float | None
    max: float | None


class AfBucket(BaseModel):
    """Variants with lower <= AF < upper; the last bucket also holds AF 1.0."""

    lower: float
    upper: float
    count: int


class AfDistribution(BaseModel):
    """Allele frequencies in equal-width buckets, plus the variants without AF."""

    buckets: list[AfBucket]
    missing: int


class GeneCount(BaseModel):
    """Number of distinct variants annotated with a gene."""

    gene: str
    variant_count: int


class SignificanceCount(BaseModel):
    """Number of distinct variants with a clinical significance."""

    clinical_significance: str
    variant_count: int


class VcfSummaryRead(BaseModel):
    """Scientific overview of a VCF file."""

    vcf_file_id: UUID
    total_variants: int
    quality: QualityStats
    allele_frequency: AfDistribution
    top_genes: list[GeneCount]
    clinical_significance: list[SignificanceCount]
