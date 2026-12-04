"""/projects/{project_id}/annotation resource: thin async handlers, HTTP concerns only."""

from uuid import UUID

from fastapi import APIRouter, Request, Response, status

from app.api.deps import AnnotationFileServiceDep, UploadDep
from app.api.v1.pagination import DEFAULT_PAGE_SIZE, Limit, Offset
from app.schemas.annotation_file import AnnotationFileRead

router = APIRouter(prefix="/projects/{project_id}/annotation", tags=["annotation files"])


@router.post("/", status_code=status.HTTP_201_CREATED)
async def upload_annotation_file(
    project_id: UUID,
    upload: UploadDep,
    service: AnnotationFileServiceDep,
    request: Request,
    response: Response,
) -> AnnotationFileRead:
    """Upload an annotation file to a project."""
    annotation_file = await service.upload(
        project_id, upload.filename, upload.file, upload.expected_sha256
    )
    response.headers["Location"] = str(
        request.url_for(
            "get_annotation_file",
            project_id=project_id,
            annotation_id=annotation_file.annotation_file_id,
        )
    )
    return AnnotationFileRead.model_validate(annotation_file)


@router.get("/")
async def list_annotation_files(
    project_id: UUID,
    service: AnnotationFileServiceDep,
    limit: Limit = DEFAULT_PAGE_SIZE,
    offset: Offset = 0,
) -> list[AnnotationFileRead]:
    """List a page of the annotation files of a project, oldest first."""
    annotation_files = await service.list_annotation_files(project_id, limit, offset)
    return [AnnotationFileRead.model_validate(item) for item in annotation_files]


@router.get("/{annotation_id}")
async def get_annotation_file(
    project_id: UUID, annotation_id: UUID, service: AnnotationFileServiceDep
) -> AnnotationFileRead:
    """Return one annotation file."""
    annotation_file = await service.get_annotation_file(project_id, annotation_id)
    return AnnotationFileRead.model_validate(annotation_file)


@router.delete("/{annotation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_annotation_file(
    project_id: UUID, annotation_id: UUID, service: AnnotationFileServiceDep
) -> None:
    """Delete an annotation file."""
    await service.delete_annotation_file(project_id, annotation_id)
