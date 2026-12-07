import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "meeting_sessions",
        sa.Column("join_requested_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "meeting_sessions", sa.Column("admitted_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "meeting_sessions", sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("meeting_sessions", "scheduled_at")
    op.drop_column("meeting_sessions", "admitted_at")
    op.drop_column("meeting_sessions", "join_requested_at")
