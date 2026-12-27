import secrets

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from oryn import __version__
from oryn.api.limits import RequestLimits
from oryn.api.routes import (
    activity,
    admin,
    agent_tests,
    agents,
    alerts,
    approvals,
    auth,
    calendar,
    channels,
    chat,
    connectors,
    events,
    lessons,
    metrics,
    public_v1,
    runs,
    schedules,
    search,
    simulate,
    system,
    webhooks,
    workflows,
)
from oryn.core.config import get_settings
from oryn.core.logging import configure_logging, log


def create_app() -> FastAPI:
    configure_logging()
    get_settings()  # refuses to start in production with the published secrets
    app = FastAPI(title="Oryn OS", version=__version__)
    app.add_middleware(RequestLimits)

    @app.exception_handler(Exception)
    async def unplanned(request: Request, exc: Exception) -> JSONResponse:
        # The server logs the traceback itself; the reference ties what the person saw to that line of the log.
        reference = secrets.token_hex(4)
        log.error("api.unplanned_error", reference=reference, path=request.url.path, error=type(exc).__name__)
        return JSONResponse(
            {
                "detail": "Something went wrong on our side. Try again. "
                f"If it keeps happening, pass on this reference: {reference}."
            },
            500,
        )

    @app.get("/api/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {
            "status": "ok",
            "version": __version__,
            "llm_provider": get_settings().effective_llm_provider,
        }

    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(events.router)
    app.include_router(runs.router)
    app.include_router(approvals.router)
    app.include_router(alerts.router)
    app.include_router(webhooks.router)
    app.include_router(chat.router)
    app.include_router(channels.router)
    app.include_router(public_v1.router)
    app.include_router(workflows.router)
    app.include_router(agents.router)
    app.include_router(agent_tests.router)
    app.include_router(lessons.router)
    app.include_router(connectors.router)
    app.include_router(simulate.router)
    app.include_router(metrics.router)
    app.include_router(search.router)
    app.include_router(activity.router)
    app.include_router(system.router)
    app.include_router(schedules.router)
    app.include_router(calendar.router)
    return app
