"""OrynScheduleWorkflow — one per scheduled task. Sleeps until the task is due, then starts its run.

The plan (next occurrence, jitter, skips, window, max runs) comes from an activity, so this code
stays pure. Runs start as child workflows with ``ABANDON``: a run outlives the scheduler (an edit
restarts the scheduler; a long run keeps going). Firing is idempotent per (task, occurrence).
"""

import contextlib
from datetime import timedelta

from temporalio import workflow
from temporalio.exceptions import WorkflowAlreadyStartedError

with workflow.unsafe.imports_passed_through():
    from oryn.orchestration.activities import OrynActivities
    from oryn.orchestration.models import (
        PlanScheduleInput,
        PreparedRun,
        PrepareScheduledRunInput,
        ScheduleInput,
        SchedulePlan,
    )
    from oryn.orchestration.retry import QUICK_RETRY, QUICK_START_TO_CLOSE
    from oryn.orchestration.run_workflow import OrynRunWorkflow

LATE_AFTER = timedelta(minutes=5)
CONTINUE_AS_NEW_AFTER = 50


@workflow.defn(name="OrynScheduleWorkflow")
class OrynScheduleWorkflow:
    def __init__(self) -> None:
        self.refresh_requested = False
        self.next_fire: str | None = None

    @workflow.signal
    def refresh(self) -> None:
        """Re-plan now (e.g. after an occurrence was skipped or un-skipped)."""
        self.refresh_requested = True

    @workflow.query
    def next_run(self) -> str | None:
        return self.next_fire

    async def _plan(self, inp: ScheduleInput) -> SchedulePlan:
        return await workflow.execute_activity_method(
            OrynActivities.plan_schedule,
            PlanScheduleInput(
                tenant_id=inp.tenant_id, schedule_id=inp.schedule_id, generation=inp.generation, now=workflow.now()
            ),
            start_to_close_timeout=QUICK_START_TO_CLOSE,
            retry_policy=QUICK_RETRY,
        )

    @workflow.run
    async def run(self, inp: ScheduleInput) -> str:
        fired = inp.fired
        while True:
            plan = await self._plan(inp)
            if plan.status != "active" or plan.occurrence is None or plan.fire_at is None:
                self.next_fire = None
                return plan.status
            self.next_fire = plan.fire_at.isoformat()
            delay = plan.fire_at - workflow.now()
            if delay > timedelta(0):
                try:
                    await workflow.wait_condition(lambda: self.refresh_requested, timeout=delay)
                    self.refresh_requested = False
                    continue  # woken early: plan again
                except TimeoutError:
                    pass
            prepared: PreparedRun = await workflow.execute_activity_method(
                OrynActivities.prepare_scheduled_run,
                PrepareScheduledRunInput(
                    tenant_id=inp.tenant_id,
                    schedule_id=inp.schedule_id,
                    generation=inp.generation,
                    occurrence=plan.occurrence,
                    late=workflow.now() - plan.fire_at > LATE_AFTER,
                ),
                start_to_close_timeout=QUICK_START_TO_CLOSE,
                retry_policy=QUICK_RETRY,
            )
            if prepared.outcome == "stale":
                return "stopped"
            if prepared.run_input is not None and prepared.workflow_id:
                with contextlib.suppress(WorkflowAlreadyStartedError):  # a retried fire: already going
                    await workflow.start_child_workflow(
                        OrynRunWorkflow.run,
                        prepared.run_input,
                        id=prepared.workflow_id,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
            fired += 1
            if fired - inp.fired >= CONTINUE_AS_NEW_AFTER:
                workflow.continue_as_new(inp.model_copy(update={"fired": fired}))
