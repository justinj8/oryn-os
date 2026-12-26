import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    ARRAY,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from oryn.models.base import Base, TenantScoped, str_enum
from oryn.models.enums import AgentRole, Autonomy, ConnectorKind


class Connector(Base, TenantScoped):
    __tablename__ = "connectors"
    kind: Mapped[ConnectorKind] = mapped_column(str_enum(ConnectorKind))
    provider: Mapped[str] = mapped_column(String(32), default="sandbox")
    name: Mapped[str] = mapped_column(String(200))
    config_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(String(32), default="connected")


def _key_from_role(ctx: Any) -> str:
    role = ctx.get_current_parameters()["role"]
    return str(getattr(role, "value", role))


class Agent(Base, TenantScoped):
    __tablename__ = "agents"
    __table_args__ = (UniqueConstraint("tenant_id", "key"),)
    name: Mapped[str] = mapped_column(String(200))
    # What workflows, schedules and hand-offs call it (unique in the workspace, fixed once made).
    # Left unset, it's the role, which is what the built-in agents are called.
    key: Mapped[str] = mapped_column(String(32), default=_key_from_role)
    # What it's built on: picks its starting tools and its offline (replay) behaviour.
    role: Mapped[AgentRole] = mapped_column(str_enum(AgentRole), index=True)
    description: Mapped[str] = mapped_column(String(300), default="", server_default="")
    channels: Mapped[list[str]] = mapped_column(ARRAY(String(16)), default=list)
    model: Mapped[str] = mapped_column(String(64), default="claude-opus-5-5")
    # Tried in order when the model fails (outage, missing key, retired model).
    fallback_models: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list, server_default="{}")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    allowed_tools: Mapped[list[str]] = mapped_column(ARRAY(String(64)), default=list)
    autonomy: Mapped[Autonomy] = mapped_column(str_enum(Autonomy), default=Autonomy.act_with_approval)
    max_tokens_per_run: Mapped[int] = mapped_column(Integer, default=20000)
    max_cost_usd_per_run: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=Decimal("0.50"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Paused is not disabled: work that reaches a paused agent waits for it instead of failing.
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    paused_reason: Mapped[str] = mapped_column(String(300), default="", server_default="")


class AgentVersion(Base, TenantScoped):
    """One saved state of an agent's settings: what changed, who changed it, and a way back."""

    __tablename__ = "agent_versions"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict[str, Any]] = mapped_column()
    note: Mapped[str] = mapped_column(String(200), default="", server_default="")
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AgentTest(Base, TenantScoped):
    """A saved scenario for an agent: a goal, what came in, and what should happen.

    It runs as a practice run (nothing real is sent or changed) and is graded against its
    expectations, so a settings change that breaks one shows up before it reaches a customer."""

    __tablename__ = "agent_tests"
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    goal: Mapped[str] = mapped_column(Text)
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    expectations: Mapped[list[Any]] = mapped_column(default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AgentTestSuite(Base, TenantScoped):
    """One press of "Run tests": against the saved settings, or against changes not saved yet."""

    __tablename__ = "agent_test_suites"
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"), index=True)
    draft: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int | None] = mapped_column(Integer)  # the saved version it ran against
    started_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class AgentTestResult(Base, TenantScoped):
    __tablename__ = "agent_test_results"
    suite_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_test_suites.id", ondelete="CASCADE"), index=True)
    test_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_tests.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("runs.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | passed | failed | error
    checks: Mapped[list[Any]] = mapped_column(default=list)
    summary: Mapped[str] = mapped_column(Text, default="", server_default="")
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), default=Decimal(0))
