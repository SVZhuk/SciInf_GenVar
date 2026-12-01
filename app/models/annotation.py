"""Table model for variant annotations."""

from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, Identity, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class AnnotationModel(Base):
    """A variant matched to an entry of an annotation file."""

    __tablename__ = "annotations"
    # The unique index leads with variant_id, so it also serves joins and cascades from variants.
    __table_args__ = (UniqueConstraint("variant_id", "annotation_file_id"),)

    annotation_id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    variant_id: Mapped[int] = mapped_column(ForeignKey("variants.variant_id", ondelete="CASCADE"))
    annotation_file_id: Mapped[UUID] = mapped_column(
        ForeignKey("annotation_files.annotation_file_id", ondelete="CASCADE"), index=True
    )
    gene: Mapped[str | None] = mapped_column(Text, index=True)
    clinical_significance: Mapped[str | None] = mapped_column(Text, index=True)
