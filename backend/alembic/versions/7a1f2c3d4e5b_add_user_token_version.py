"""add per-user session generation (token_version)

Revision ID: 7a1f2c3d4e5b
Revises: d4f8e2a1b9c3
Create Date: 2026-12-18

Additive, non-destructive for existing rows: every existing user receives 0.

Deployment note: tokens issued before this migration carry no "tv" claim and
the authentication dependency rejects tokens without one, so every user
re-authenticates once after deploy. From then on, each credential change
(password reset, forced temporary-password issue) increments the generation
and invalidates that user's older sessions while leaving other accounts
untouched.
"""

from alembic import op
import sqlalchemy as sa

revision = "7a1f2c3d4e5b"
down_revision = "d4f8e2a1b9c3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "token_version")