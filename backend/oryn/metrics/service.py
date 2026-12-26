"""Operational and business-impact metrics. Every number is derived from rows real runs wrote."""

import uuid
from datetime import UTC, date, datetime, timedelta

from pydantic import BaseModel
from sqlalchemy import case, distinct, func, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.models import Agent, Approval, ApprovalStatus, Outcome, OutcomeType, Run, RunStatus, Span, SpanKind, Tenant

FINISHED = (RunStatus.completed, RunStatus.failed, RunStatus.escalated, RunStatus.cancelled)
DEFAULT_HOURLY_RATE = 45.0
RESULT_WORDS = {
    OutcomeType.meeting_booked: ("meeting", "booked"),
    OutcomeType.deal_created: ("deal", "created"),
    OutcomeType.ticket_resolved: ("ticket", "resolved"),
    OutcomeType.invoice_collected: ("invoice", "collected"),
    OutcomeType.report_delivered: ("report", "delivered"),
    OutcomeType.lead_nurtured: ("lead", "followed up"),
}


class OverviewMetrics(BaseModel):
    range_days: int
    runs_total: int
    runs_completed: int
    completion_rate: float | None
    failed: int
    escalated: int
    in_flight: int
    p50_duration_s: float | None
    p95_duration_s: float | None
    llm_cost_usd: float
    cost_per_completed_run_usd: float | None
    tokens_in: int
    tokens_out: int
    simulated_cost: bool  # true when none of it is real
    simulated_share: float | None  # how much of the model cost is simulated, 0 to 1; none when nothing was spent
    approvals_pending: int
    avg_approval_wait_s: float | None
    retry_rate: float | None
    meetings_booked: int
    pipeline_usd: float
    tickets_resolved: int
    invoices_collected_usd: float
    reports_delivered: int
    minutes_saved: int  # an estimate, like the two figures worked out from it: ``savings_basis`` says how
    hourly_rate_usd: float
    labor_savings_usd: float
    roi_multiple: float | None
    savings_basis: str
    outcomes_value_usd: float = 0
    # The same metrics for the period just before this one, so every figure can show its change.
    previous: "OverviewMetrics | None" = None


class TimeseriesPoint(BaseModel):
    day: date
    runs: int
    completed: int
    cost_usd: float
    outcomes_value_usd: float


class AgentLeaderboardRow(BaseModel):
    agent_id: uuid.UUID
    name: str
    role: str
    runs: int
    completion_rate: float | None
    cost_usd: float
    avg_llm_calls: float | None


def _since(range_days: int, until: datetime | None = None) -> datetime:
    """Midnight (UTC) at the start of the first of ``range_days`` days, the last being today. Every figure starts here,
    so the totals, the chart and the list of agents agree."""
    last = (until or datetime.now(UTC)).astimezone(UTC).date()
    return datetime.combine(last - timedelta(days=range_days - 1), datetime.min.time(), UTC)


def _savings_basis(counted: list[tuple[OutcomeType, int, int]], hourly_rate: float) -> str:
    """How the hours saved were worked out, in words: ``counted`` is (type, how many, minutes in all)."""
    parts = []
    for kind, n, minutes in counted:
        noun, verb = RESULT_WORDS[kind]
        average = round(minutes / n)
        time = f"{average} minute{'' if average == 1 else 's'}{' each' if n > 1 else ''}"
        parts.append(f"{n:,} {noun}{'s' if n > 1 else ''} {verb} at {time}")
    if not parts:
        return (
            "An estimate: each result counts for the minutes it usually takes a person. No results in this period yet."
        )
    listed = f"{', '.join(parts[:-1])} and {parts[-1]}" if len(parts) > 1 else parts[0]
    rate = f"${hourly_rate:,.2f}".removesuffix(".00")
    return f"An estimate, not a measurement: {listed}, with an hour of work valued at {rate}."


async def _tenant_settings(s: AsyncSession) -> dict:
    tid = (await s.execute(text("select current_setting('app.tenant_id', true)"))).scalar()
    tenant = await s.get(Tenant, uuid.UUID(tid)) if tid else None
    return (tenant.settings or {}) if tenant else {}


async def overview(
    s: AsyncSession, range_days: int, *, until: datetime | None = None, compare: bool = False
) -> OverviewMetrics:
    """Metrics for the ``range_days`` days up to ``until`` (default: now).

    With ``compare`` the result carries ``previous``: the same window shifted back by its own length. Today isn't
    over, so it stops at the same time of day.
    Point-in-time figures (pending approvals) describe now in both, since history isn't kept for them.
    """
    since = _since(range_days, until)
    in_window = (Run.started_at >= since) & (Run.kind != "practice")  # practice runs never count
    if until is not None:
        in_window = in_window & (Run.started_at < until)
    by_status = dict((await s.execute(select(Run.status, func.count()).where(in_window).group_by(Run.status))).all())
    total = sum(by_status.values())
    completed = by_status.get(RunStatus.completed, 0)
    finished = sum(by_status.get(x, 0) for x in FINISHED)

    duration = func.extract("epoch", Run.ended_at - Run.started_at)
    p50, p95 = (
        await s.execute(
            select(
                func.percentile_cont(0.5).within_group(duration), func.percentile_cont(0.95).within_group(duration)
            ).where(in_window, Run.status == RunStatus.completed)
        )
    ).one()
    cost, tin, tout, real_cost_runs = (
        await s.execute(
            select(
                func.coalesce(func.sum(Run.total_cost_usd), 0),
                func.coalesce(func.sum(Run.total_input_tokens), 0),
                func.coalesce(func.sum(Run.total_output_tokens), 0),
                func.count().filter(Run.simulated_cost.is_(False)),
            ).where(in_window)
        )
    ).one()
    # From the model calls themselves: one run can mix real and simulated ones.
    spent, simulated = (
        await s.execute(
            select(func.sum(Span.cost_usd), func.sum(Span.cost_usd).filter(Span.simulated))
            .join(Run, Run.id == Span.run_id)
            .where(Span.kind == SpanKind.llm_call, in_window)
        )
    ).one()
    pending = (
        await s.execute(select(func.count()).select_from(Approval).where(Approval.status == ApprovalStatus.pending))
    ).scalar_one()
    wait = (
        await s.execute(
            select(func.avg(func.extract("epoch", Approval.decided_at - Approval.requested_at))).where(
                Approval.decided_at.is_not(None),
                Approval.requested_at >= since,
                Approval.requested_at < until if until is not None else true(),
            )
        )
    ).scalar()
    retried = (
        await s.execute(
            select(func.count(distinct(Span.run_id)))
            .join(Run, Run.id == Span.run_id)
            .where(Span.kind == SpanKind.retry, in_window)
        )
    ).scalar_one()

    o = Outcome.occurred_at >= since
    if until is not None:
        o = o & (Outcome.occurred_at < until)
    agg = (
        await s.execute(
            select(
                func.count().filter(Outcome.type == OutcomeType.meeting_booked),
                func.coalesce(
                    func.sum(Outcome.value_usd).filter(
                        Outcome.type.in_([OutcomeType.meeting_booked, OutcomeType.deal_created])
                    ),
                    0,
                ),
                func.count().filter(Outcome.type == OutcomeType.ticket_resolved),
                func.coalesce(func.sum(Outcome.value_usd).filter(Outcome.type == OutcomeType.invoice_collected), 0),
                func.count().filter(Outcome.type == OutcomeType.report_delivered),
                func.coalesce(func.sum(Outcome.minutes_saved), 0),
                func.coalesce(func.sum(Outcome.value_usd), 0),
            ).where(o)
        )
    ).one()
    meetings, pipeline, tickets, collected, reports, minutes, outcome_value = agg

    minutes_sum = func.sum(Outcome.minutes_saved)
    counted = (
        await s.execute(
            select(Outcome.type, func.count(), minutes_sum)
            .where(o)
            .group_by(Outcome.type)
            .having(minutes_sum > 0)
            .order_by(minutes_sum.desc(), Outcome.type)
        )
    ).all()

    rate = float((await _tenant_settings(s)).get("hourly_rate_usd", DEFAULT_HOURLY_RATE))
    labor = minutes / 60 * rate
    cost_f = float(cost)
    return OverviewMetrics(
        range_days=range_days,
        runs_total=total,
        runs_completed=completed,
        completion_rate=completed / finished if finished else None,
        failed=by_status.get(RunStatus.failed, 0),
        escalated=by_status.get(RunStatus.escalated, 0),
        in_flight=by_status.get(RunStatus.running, 0) + by_status.get(RunStatus.waiting_approval, 0),
        p50_duration_s=float(p50) if p50 is not None else None,
        p95_duration_s=float(p95) if p95 is not None else None,
        llm_cost_usd=cost_f,
        cost_per_completed_run_usd=cost_f / completed if completed else None,
        tokens_in=int(tin),
        tokens_out=int(tout),
        simulated_cost=real_cost_runs == 0,
        simulated_share=float((simulated or 0) / spent) if spent else None,
        approvals_pending=pending,
        avg_approval_wait_s=float(wait) if wait is not None else None,
        retry_rate=retried / total if total else None,
        meetings_booked=meetings,
        pipeline_usd=float(pipeline),
        tickets_resolved=tickets,
        invoices_collected_usd=float(collected),
        reports_delivered=reports,
        minutes_saved=int(minutes),
        hourly_rate_usd=rate,
        labor_savings_usd=labor,
        roi_multiple=labor / cost_f if cost_f > 0 else None,
        savings_basis=_savings_basis([(kind, n, m) for kind, n, m in counted], rate),
        outcomes_value_usd=float(outcome_value),
        previous=await overview(s, range_days, until=(until or datetime.now(UTC)) - timedelta(days=range_days))
        if compare
        else None,
    )


OverviewMetrics.model_rebuild()


async def timeseries(s: AsyncSession, range_days: int) -> list[TimeseriesPoint]:
    since = _since(range_days)
    days = [since.date() + timedelta(days=i) for i in range(range_days)]
    day_expr = func.date(func.timezone("UTC", Run.started_at))
    runs = {
        d: (n, c, cost)
        for d, n, c, cost in (
            await s.execute(
                select(
                    day_expr,
                    func.count(),
                    func.count().filter(Run.status == RunStatus.completed),
                    func.coalesce(func.sum(Run.total_cost_usd), 0),
                )
                .where(Run.started_at >= since, Run.kind != "practice")
                .group_by(day_expr)
            )
        ).all()
    }
    o_day = func.date(func.timezone("UTC", Outcome.occurred_at))
    values: dict[date, float] = dict(
        (
            await s.execute(
                select(o_day, func.coalesce(func.sum(Outcome.value_usd), 0))
                .where(Outcome.occurred_at >= since)
                .group_by(o_day)
            )
        ).all()
    )
    return [
        TimeseriesPoint(
            day=d,
            runs=runs.get(d, (0, 0, 0))[0],
            completed=runs.get(d, (0, 0, 0))[1],
            cost_usd=float(runs.get(d, (0, 0, 0))[2]),
            outcomes_value_usd=float(values.get(d, 0)),
        )
        for d in days
    ]


async def agent_leaderboard(s: AsyncSession, range_days: int) -> list[AgentLeaderboardRow]:
    since = _since(range_days)
    steps = (
        select(Span.agent_id, Span.run_id)
        .join(Run, Run.id == Span.run_id)
        .where(Span.kind == SpanKind.agent, Run.started_at >= since, Run.kind != "practice")
        .distinct()
        .subquery()
    )
    runs_q = (
        select(
            steps.c.agent_id,
            func.count(),
            func.count().filter(Run.status == RunStatus.completed),
            func.count().filter(Run.status.in_(FINISHED)),
        )
        .join(Run, Run.id == steps.c.run_id)
        .group_by(steps.c.agent_id)
    )
    run_stats = {a: (n, c, f) for a, n, c, f in (await s.execute(runs_q)).all()}
    llm = dict(
        (
            await s.execute(
                select(Span.agent_id, func.coalesce(func.sum(Span.cost_usd), 0))
                .join(Run, Run.id == Span.run_id)
                .where(Span.kind == SpanKind.llm_call, Run.started_at >= since, Run.kind != "practice")
                .group_by(Span.agent_id)
            )
        ).all()
    )
    calls = dict(
        (
            await s.execute(
                select(
                    Span.agent_id,
                    func.sum(case((Span.kind == SpanKind.llm_call, 1), else_=0))
                    / func.nullif(func.sum(case((Span.kind == SpanKind.agent, 1), else_=0)), 0),
                )
                .join(Run, Run.id == Span.run_id)
                .where(Run.started_at >= since, Run.kind != "practice")
                .group_by(Span.agent_id)
            )
        ).all()
    )
    agents = (await s.execute(select(Agent))).scalars().all()
    rows = []
    for a in agents:
        n, c, f = run_stats.get(a.id, (0, 0, 0))
        rows.append(
            AgentLeaderboardRow(
                agent_id=a.id,
                name=a.name,
                role=a.role.value,
                runs=n,
                completion_rate=c / f if f else None,
                cost_usd=float(llm.get(a.id, 0)),
                avg_llm_calls=float(calls[a.id]) if calls.get(a.id) is not None else None,
            )
        )
    return sorted(rows, key=lambda r: -r.runs)
