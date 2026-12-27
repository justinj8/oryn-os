"""operator control: paused agents, lessons, customers waiting, invites, no double bookings, faster lists

Revision ID: 0009
Revises: 0008
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from migrations.rls import enable_rls

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
TZ = sa.DateTime(timezone=True)

# Every list in the app reads one workspace, newest first; the old single-column indexes sort all of them.
LIST_INDEXES = {
    "ix_runs_tenant_started": ("runs", "tenant_id, started_at DESC, id DESC"),
    "ix_approvals_tenant_requested": ("approvals", "tenant_id, requested_at DESC, id DESC"),
    "ix_outcomes_tenant_occurred": ("outcomes", "tenant_id, occurred_at DESC"),
    "ix_audit_log_tenant_created": ("audit_log", "tenant_id, created_at DESC, id DESC"),
    "ix_sb_messages_tenant_created": ("sb_messages", "tenant_id, created_at DESC"),
}


def upgrade() -> None:
    # Pausing an agent: its steps wait, nothing fails, and everyone can see who paused it and why.
    op.add_column("agents", sa.Column("paused_at", TZ, nullable=True))
    op.add_column("agents", sa.Column("paused_by", sa.Uuid(), nullable=True))
    op.add_column("agents", sa.Column("paused_reason", sa.String(length=300), server_default="", nullable=False))
    op.create_foreign_key(
        op.f("fk_agents_paused_by_users"), "agents", "users", ["paused_by"], ["id"], ondelete="SET NULL"
    )

    # Limits are per turn: what the thread had already used when the current turn began.
    op.add_column("agent_threads", sa.Column("turn_base", JSONB, nullable=True))

    # What the person deciding needs to see, and the chat a waiting customer is in.
    op.add_column("approvals", sa.Column("context", JSONB, server_default="{}", nullable=False))
    op.add_column("approvals", sa.Column("conversation_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_approvals_conversation_id_conversations"),
        "approvals",
        "conversations",
        ["conversation_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_approvals_conversation_id"), "approvals", ["conversation_id"])

    # A lesson is a memory a person wrote for an agent; a fact is one an agent noted.
    op.add_column("memories", sa.Column("kind", sa.String(length=16), server_default="fact", nullable=False))
    op.add_column("memories", sa.Column("created_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_memories_created_by_users"), "memories", "users", ["created_by"], ["id"], ondelete="SET NULL"
    )

    op.add_column("workflows", sa.Column("archived_at", TZ, nullable=True))
    op.add_column("memberships", sa.Column("alerts", JSONB, server_default="{}", nullable=False))
    op.add_column("users", sa.Column("password_changed_at", TZ, nullable=True))
    op.add_column("runs", sa.Column("started_by_api_key_id", sa.Uuid(), nullable=True))
    op.add_column("audit_log", sa.Column("actor_api_key_id", sa.Uuid(), nullable=True))
    # The record of who did what is append-only for the app.
    op.execute("REVOKE UPDATE, DELETE ON audit_log FROM oryn_app")

    _invites()
    _no_double_bookings()

    for name, (table, columns) in LIST_INDEXES.items():
        op.execute(f"CREATE INDEX {name} ON {table} ({columns})")
    op.execute(
        "CREATE INDEX ix_spans_tenant_kind_started ON spans (tenant_id, kind, started_at) "
        "INCLUDE (run_id, agent_id, cost_usd)"
    )


def _invites() -> None:
    op.create_table(
        "invites",
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=128), nullable=False),
        sa.Column("expires_at", TZ, nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", TZ, nullable=True),
        sa.Column("accepted_by", sa.Uuid(), nullable=True),
        sa.Column("revoked_at", TZ, nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", TZ, server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", TZ, server_default=sa.text("now()"), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_invites_created_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["accepted_by"], ["users.id"], name=op.f("fk_invites_accepted_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], name=op.f("fk_invites_tenant_id_tenants"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_invites")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_invites_token_hash")),
    )
    op.create_index(op.f("ix_invites_tenant_id"), "invites", ["tenant_id"])
    enable_rls("invites")
    # Someone opening an invite isn't in a workspace yet, so (like an API key) it is found by its secret's hash.
    op.execute(
        """
        CREATE FUNCTION resolve_invite(p_token_hash varchar)
        RETURNS TABLE (id uuid, tenant_id uuid, tenant_name varchar, email varchar, role varchar,
                       expires_at timestamptz, accepted_at timestamptz, revoked_at timestamptz)
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
          SELECT i.id, i.tenant_id, t.name, i.email, i.role, i.expires_at, i.accepted_at, i.revoked_at
          FROM invites i JOIN tenants t ON t.id = i.tenant_id WHERE i.token_hash = p_token_hash
        $$
        """
    )
    op.execute("REVOKE ALL ON FUNCTION resolve_invite(varchar) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION resolve_invite(varchar) TO oryn_app")


def _no_double_bookings() -> None:
    """Two people can't be booked into the same slot, however many agents book at once.

    Overlaps already on the calendar are real customers' appointments: they are kept and exempted, not cancelled."""
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    op.add_column(
        "sb_calendar_events", sa.Column("overlap_ok", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )
    op.execute(
        """
        UPDATE sb_calendar_events a SET overlap_ok = true
        WHERE a.kind = 'booking' AND a.status = 'confirmed' AND a.ends_at > a.starts_at AND EXISTS (
          SELECT 1 FROM sb_calendar_events b
          WHERE b.tenant_id = a.tenant_id AND b.id <> a.id AND b.kind = 'booking' AND b.status = 'confirmed'
            AND b.ends_at > b.starts_at AND a.starts_at < b.ends_at AND b.starts_at < a.ends_at)
        """
    )
    op.execute(
        """
        ALTER TABLE sb_calendar_events ADD CONSTRAINT ex_sb_calendar_events_no_overlap
        EXCLUDE USING gist (tenant_id WITH =, tstzrange(starts_at, ends_at) WITH &&)
        WHERE (status = 'confirmed' AND kind = 'booking' AND ends_at > starts_at AND NOT overlap_ok)
        """
    )


def downgrade() -> None:
    op.drop_index("ix_spans_tenant_kind_started", table_name="spans")
    for name, (table, _) in LIST_INDEXES.items():
        op.drop_index(name, table_name=table)
    op.drop_constraint("ex_sb_calendar_events_no_overlap", "sb_calendar_events")
    op.drop_column("sb_calendar_events", "overlap_ok")
    op.execute("DROP FUNCTION IF EXISTS resolve_invite(varchar)")
    op.drop_table("invites")
    op.execute("GRANT UPDATE, DELETE ON audit_log TO oryn_app")
    op.drop_column("audit_log", "actor_api_key_id")
    op.drop_column("runs", "started_by_api_key_id")
    op.drop_column("users", "password_changed_at")
    op.drop_column("memberships", "alerts")
    op.drop_column("workflows", "archived_at")
    op.drop_column("memories", "created_by")
    op.drop_column("memories", "kind")
    op.drop_column("approvals", "conversation_id")
    op.drop_column("approvals", "context")
    op.drop_column("agent_threads", "turn_base")
    op.drop_column("agents", "paused_reason")
    op.drop_column("agents", "paused_by")
    op.drop_column("agents", "paused_at")
