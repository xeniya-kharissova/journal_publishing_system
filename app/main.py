"""FastAPI application entry point."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.api.deps import get_email_adapter
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.database import SessionLocal
from app.core.errors import register_exception_handlers
from app.services import sla_service

logger = logging.getLogger(__name__)


class HealthResponse(BaseModel):
    """Service health check payload."""

    status: str
    service: str
    version: str


def _execute_background_sweep(cfg: Settings) -> None:
    """Run one defensive SLA sweep pass in an isolated synchronous DB session."""
    email_adapter = get_email_adapter(cfg)
    with SessionLocal() as db:
        summary = sla_service.run_sla_sweep(db, email_adapter=email_adapter)
        if (
            summary.reminders_sent
            or summary.editor_invitations_expired
            or summary.review_invitations_expired
            or summary.escalations_sent
        ):
            logger.info(
                "Background SLA sweep completed: reminders=%s editor_expired=%s "
                "editor_reassigned=%s review_expired=%s reviewer_reassigned=%s escalations=%s",
                summary.reminders_sent,
                summary.editor_invitations_expired,
                summary.editor_reassignments_created,
                summary.review_invitations_expired,
                summary.reviewer_reassignments_created,
                summary.escalations_sent,
            )


async def _sla_sweep_background_loop(cfg: Settings) -> None:
    """Periodically run SLA sweeps in-process without crashing on transient DB errors."""
    interval = max(1, cfg.automation_sweep_interval_seconds)
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(_execute_background_sweep, cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background SLA sweep failed with an unexpected error (non-fatal).")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    cfg = settings or get_settings()
    cfg.validate_runtime_security()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        sweep_task: asyncio.Task[None] | None = None
        if (
            cfg.automation_sweep_interval_seconds > 0
            and cfg.environment.strip().lower() != "test"
        ):
            sweep_task = asyncio.create_task(_sla_sweep_background_loop(cfg))
            logger.info(
                "Started in-process SLA automation sweep loop (interval=%ss).",
                cfg.automation_sweep_interval_seconds,
            )
        try:
            yield
        finally:
            if sweep_task is not None:
                sweep_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sweep_task

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description=(
            "REST API for the Integrated Scholarly Journal Publishing and "
            "Peer-Review Management System."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Content-Disposition"],
    )

    register_exception_handlers(application)

    @application.get(
        "/health",
        response_model=HealthResponse,
        tags=["System"],
        summary="Service health check",
    )
    def health_check() -> HealthResponse:
        return HealthResponse(
            status="ok",
            service="scholarly-journal-backend",
            version=cfg.app_version,
        )

    application.include_router(api_router)
    return application


app = create_app()
