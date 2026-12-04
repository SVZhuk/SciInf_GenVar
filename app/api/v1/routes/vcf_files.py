"""/projects/{project_id}/vcf resource: thin async handlers, HTTP concerns only."""

from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from app.api.deps import UploadDep, VcfFileServiceDep
from app.api.v1.pagination import DEFAULT_PAGE_SIZE, Limit, Offset
from app.schemas.vcf_file import VariantRead, VcfFileDetail, VcfFileRead

router = APIRouter(prefix="/projects/{project_id}/vcf", tags=["vcf files"])


@router.post("/", status_code=status.HTTP_201_CREATED)
async def upload_vcf_file(
    project_id: UUID,
    upload: UploadDep,
    service: VcfFileServiceDep,
    request: Request,
    response: Response,
) -> VcfFileRead:
    """Upload and parse a VCF file."""
    vcf_file = await service.upload(
        project_id, upload.filename, upload.file, upload.expected_sha256
    )
    response.headers["Location"] = str(
        request.url_for("get_vcf_file", project_id=project_id, vcf_id=vcf_file.vcf_file_id)
    )
    return VcfFileRead.model_validate(vcf_file)


@router.get("/")
async def list_vcf_files(
    project_id: UUID,
    service: VcfFileServiceDep,
    limit: Limit = DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> list[VcfFileRead]:
    """List a page of the VCF files of a project, oldest first."""
    vcf_files = await service.list_vcf_files(project_id, limit, offset)
    return [VcfFileRead.model_validate(item) for item in vcf_files]


@router.get("/{vcf_id}")
async def get_vcf_file(
    project_id: UUID,
    vcf_id: UUID,
    service: VcfFileServiceDep,
    limit: Limit = DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> VcfFileDetail:
    """Return a VCF file with a page of its variants."""
    vcf_file, variants = await service.get_vcf_file(project_id, vcf_id, limit, offset)
    return VcfFileDetail(
        **VcfFileRead.model_validate(vcf_file).model_dump(),
        variants=[VariantRead.model_validate(variant) for variant in variants],
    )


@router.delete("/{vcf_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_vcf_file(project_id: UUID, vcf_id: UUID, service: VcfFileServiceDep) -> None:
    """Delete a VCF file."""
    await service.delete_vcf_file(project_id, vcf_id)
