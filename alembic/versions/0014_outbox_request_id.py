"""Outbox events remember who published them (Gate 8b, spec 16.4).

`outbox_events.request_id`: the request id (or the worker job run's id) that published the
event. The worker binds it to its log lines while it runs the event's handlers, so one id
follows a change from the API through the worker. Nullable: older events have none.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-11 14:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outbox_events", sa.Column("request_id", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("outbox_events", "request_id")
