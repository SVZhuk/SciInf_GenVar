"""Response schema shared by uploaded files."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ProjectFileRead(BaseModel):
    """Fields shared by every uploaded file."""

    model_config = ConfigDict(from_attributes=True)

    project_id: UUID
    filename: str
    sha256: str | None
    uploaded_at: datetime
