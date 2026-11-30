"""agent tests: saved scenarios, suite runs and graded results

Revision ID: 0008
Revises: 0007
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.rls import enable_rls

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())


def _base(table: str) -> list[Any]:
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f(f"fk_{table}_tenant_id_tenants"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
    ]


def upgrade() -> None:
    op.create_table(
        "agent_tests",
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("goal", sa.Text(), nullable=False),
        sa.Column("details", JSONB, nullable=False),
        sa.Column("expectations", JSONB, nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name=op.f("fk_agent_tests_agent_id_agents"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_agent_tests_created_by_users"), ondelete="SET NULL"
        ),
        *_base("agent_tests"),
    )
    op.create_table(
        "agent_test_suites",
        sa.Column("agent_id", sa.Uuid(), nullable=False),
        sa.Column("draft", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("started_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name=op.f("fk_agent_test_suites_agent_id_agents"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["started_by"], ["users.id"], name=op.f("fk_agent_test_suites_started_by_users"), ondelete="SET NULL"
        ),
        *_base("agent_test_suites"),
    )
    op.create_table(
        "agent_test_results",
        sa.Column("suite_id", sa.Uuid(), nullable=False),
        sa.Column("test_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("checks", JSONB, nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["suite_id"],
            ["agent_test_suites.id"],
            name=op.f("fk_agent_test_results_suite_id_agent_test_suites"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["test_id"], ["agent_tests.id"], name=op.f("fk_agent_test_results_test_id_agent_tests"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["runs.id"], name=op.f("fk_agent_test_results_run_id_runs"), ondelete="SET NULL"
        ),
        *_base("agent_test_results"),
    )
    for table, cols in (
        ("agent_tests", ["agent_id"]),
        ("agent_test_suites", ["agent_id"]),
        ("agent_test_results", ["suite_id", "test_id"]),
    ):
        op.create_index(op.f(f"ix_{table}_tenant_id"), table, ["tenant_id"], unique=False)
        for c in cols:
            op.create_index(op.f(f"ix_{table}_{c}"), table, [c], unique=False)
        enable_rls(table)


def downgrade() -> None:
    op.drop_table("agent_test_results")
    op.drop_table("agent_test_suites")
    op.drop_table("agent_tests")
