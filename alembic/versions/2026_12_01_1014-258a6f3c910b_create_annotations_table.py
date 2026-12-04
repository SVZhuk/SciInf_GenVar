"""create annotations table

Revision ID: 258a6f3c910b
Revises: 3b9c432d4bb1
Create Date: 2026-12-01 10:14:33.256742

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "258a6f3c910b"
down_revision: str | Sequence[str] | None = "3b9c432d4bb1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Variant annotations: one row per variant and annotation file, deleted with either."""
    op.create_table(
        "annotations",
        sa.Column("annotation_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("variant_id", sa.BigInteger(), nullable=False),
        sa.Column("annotation_file_id", sa.Uuid(), nullable=False),
        sa.Column("gene", sa.Text(), nullable=True),
        sa.Column("clinical_significance", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["annotation_file_id"],
            ["annotation_files.annotation_file_id"],
            name=op.f("fk_annotations_annotation_file_id_annotation_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["variants.variant_id"],
            name=op.f("fk_annotations_variant_id_variants"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("annotation_id", name=op.f("pk_annotations")),
        sa.UniqueConstraint(
            "variant_id",
            "annotation_file_id",
            name=op.f("uq_annotations_variant_id_annotation_file_id"),
        ),
    )
    op.create_index(
        op.f("ix_annotations_annotation_file_id"),
        "annotations",
        ["annotation_file_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_annotations_clinical_significance"),
        "annotations",
        ["clinical_significance"],
        unique=False,
    )
    op.create_index(op.f("ix_annotations_gene"), "annotations", ["gene"], unique=False)


def downgrade() -> None:
    """Drop the annotations table and its indexes."""
    op.drop_index(op.f("ix_annotations_gene"), table_name="annotations")
    op.drop_index(op.f("ix_annotations_clinical_significance"), table_name="annotations")
    op.drop_index(op.f("ix_annotations_annotation_file_id"), table_name="annotations")
    op.drop_table("annotations")
