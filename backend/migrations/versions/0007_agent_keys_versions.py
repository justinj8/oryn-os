"""agents you can make: a key per agent, a one-line description, and a version history

Revision ID: 0007
Revises: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.rls import enable_rls

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column("agents", sa.Column("key", sa.String(length=32), nullable=True))
    op.add_column("agents", sa.Column("description", sa.String(length=300), server_default="", nullable=False))
    # The built-in agents are named by their role; a second agent on the same role gets _2, _3, …
    op.execute(
        """
        UPDATE agents SET key = ranked.k FROM (
            SELECT id, CASE WHEN n = 1 THEN role ELSE role || '_' || n END AS k
            FROM (SELECT id, role, row_number() OVER (PARTITION BY tenant_id, role ORDER BY created_at, id) AS n
                  FROM agents) numbered
        ) ranked
        WHERE agents.id = ranked.id
        """
    )
    op.alter_column("agents", "key", nullable=False)
    op.create_unique_constraint(op.f("uq_agents_tenant_id_key"), "agents", ["tenant_id", "key"])

    op.create_table(
        "agent_versions",
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("note", sa.String(length=200), server_default="", nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name=op.f("fk_agent_versions_agent_id_agents"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_agent_versions_created_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_agent_versions_tenant_id_tenants"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_versions")),
        sa.UniqueConstraint("agent_id", "version", name=op.f("uq_agent_versions_agent_id_version")),
    )
    op.create_index(op.f("ix_agent_versions_tenant_id"), "agent_versions", ["tenant_id"], unique=False)
    op.create_index(op.f("ix_agent_versions_agent_id"), "agent_versions", ["agent_id"], unique=False)
    enable_rls("agent_versions")


def downgrade() -> None:
    op.drop_table("agent_versions")
    op.drop_constraint(op.f("uq_agents_tenant_id_key"), "agents", type_="unique")
    op.drop_column("agents", "description")
    op.drop_column("agents", "key")
