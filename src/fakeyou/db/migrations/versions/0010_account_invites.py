import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("accounts", sa.Column("invite_sha256", sa.Text(), nullable=True))
    op.add_column(
        "accounts", sa.Column("invite_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_unique_constraint("uq_accounts_invite_sha256", "accounts", ["invite_sha256"])


def downgrade() -> None:
    op.drop_constraint("uq_accounts_invite_sha256", "accounts", type_="unique")
    op.drop_column("accounts", "invite_expires_at")
    op.drop_column("accounts", "invite_sha256")
