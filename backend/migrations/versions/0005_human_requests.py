"""human requests: approvals become typed requests (action, gate, question, failure, budget)

Revision ID: 0005
Revises: 0004
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KIND = sa.Enum("action", "gate", "question", "failure", "budget", name="requestkind", native_enum=False, length=32)


def upgrade() -> None:
    op.add_column("approvals", sa.Column("kind", KIND, server_default="action", nullable=False))
    op.add_column(
        "approvals",
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
    )
    op.add_column("approvals", sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    # Approval steps were stored without a tool; they are gates.
    op.execute("UPDATE approvals SET kind = 'gate' WHERE action_tool IS NULL")


def downgrade() -> None:
    op.drop_column("approvals", "response")
    op.drop_column("approvals", "options")
    op.drop_column("approvals", "kind")
