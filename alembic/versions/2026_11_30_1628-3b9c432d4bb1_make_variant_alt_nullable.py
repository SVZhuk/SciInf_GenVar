"""make variant alt nullable

Revision ID: 3b9c432d4bb1
Revises: ca15e941ed40
Create Date: 2026-11-30 16:28:05.915725

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3b9c432d4bb1"
down_revision: str | Sequence[str] | None = "ca15e941ed40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """A reference-only VCF line (ALT is .) is stored with a NULL alt."""
    op.alter_column("variants", "alt", existing_type=sa.TEXT(), nullable=True)


def downgrade() -> None:
    """Write reference-only rows back as the VCF missing value, then restore NOT NULL."""
    op.execute("UPDATE variants SET alt = '.' WHERE alt IS NULL")
    op.alter_column("variants", "alt", existing_type=sa.TEXT(), nullable=False)
