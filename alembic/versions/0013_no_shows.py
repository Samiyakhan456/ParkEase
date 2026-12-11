"""No-show bookings (Gate 8b, DECISIONS D75).

`bookings.no_show_at`: set once by the worker when a confirmed booking's pass expired unused
(its end time plus the exit allowance), so the host's earnings for it can be paid out. The
status stays CONFIRMED (the spec has no no-show status). A partial index serves the job.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-11 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("no_show_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "bookings_confirmed_unmarked_end_idx",
        "bookings",
        ["end_time"],
        unique=False,
        postgresql_where=sa.text("status = 'CONFIRMED' AND no_show_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "bookings_confirmed_unmarked_end_idx",
        table_name="bookings",
        postgresql_where=sa.text("status = 'CONFIRMED' AND no_show_at IS NULL"),
    )
    op.drop_column("bookings", "no_show_at")
