import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("meeting_sessions", sa.Column("live_seconds_cap", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("meeting_sessions", "live_seconds_cap")
