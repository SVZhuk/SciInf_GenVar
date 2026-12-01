"""/analysis/{vcf_id} resource: thin async handlers, HTTP concerns only."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import AnalysisServiceDep
from app.api.v1.pagination import Limit, Offset
from app.parsers.clinvar import Assembly
from app.schemas.analysis import (
    AnnotatedVariantRead,
    AnnotationRunRead,
    HighRiskQuery,
    VariantQuery,
    VcfSummaryRead,
)

router = APIRouter(prefix="/analysis/{vcf_id}", tags=["analysis"])

ANALYSIS_PAGE_SIZE = 50


@router.post("/annotate")
async def annotate_vcf_file(
    vcf_id: UUID, service: AnalysisServiceDep, assembly: Assembly = Assembly.GRCH38
) -> AnnotationRunRead:
    """Annotate every variant of a VCF file with the annotation files of its project."""
    return await service.annotate(vcf_id, assembly)


@router.get("/variants")
async def query_variants(
    vcf_id: UUID,
    query: Annotated[VariantQuery, Query()],
    service: AnalysisServiceDep,
    limit: Limit = ANALYSIS_PAGE_SIZE,
    offset: Offset = 0,
) -> list[AnnotatedVariantRead]:
    """Return a page of the variants of a VCF file that pass every given filter."""
    return await service.list_variants(vcf_id, query, limit, offset)


@router.get("/summary")
async def summarize_vcf_file(vcf_id: UUID, service: AnalysisServiceDep) -> VcfSummaryRead:
    """Return the scientific overview of a VCF file."""
    return await service.summarize(vcf_id)


@router.get("/high-risk-variants")
async def high_risk_variants(
    vcf_id: UUID,
    query: Annotated[HighRiskQuery, Query()],
    service: AnalysisServiceDep,
    limit: Limit = ANALYSIS_PAGE_SIZE,
    offset: Offset = 0,
) -> list[AnnotatedVariantRead]:
    """Return a page of the pathogenic and likely pathogenic variants above the thresholds."""
    return await service.high_risk_variants(vcf_id, query, limit, offset)
