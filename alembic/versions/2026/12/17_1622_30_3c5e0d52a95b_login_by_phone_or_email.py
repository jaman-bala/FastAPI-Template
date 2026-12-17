"""login by phone or email

Revision ID: 3c5e0d52a95b
Revises: 007539ee1a06
Create Date: 2026-12-17 16:22:30.682547

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3c5e0d52a95b"
down_revision: str | Sequence[str] | None = "007539ee1a06"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.alter_column("users", "phone", existing_type=sa.String(length=16), nullable=True)
    op.create_check_constraint(
        op.f("ck_users_login_present"), "users", "phone IS NOT NULL OR email IS NOT NULL"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_users_login_present"), "users", type_="check")
    op.alter_column("users", "phone", existing_type=sa.String(length=16), nullable=False)
