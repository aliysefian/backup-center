from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .. import __version__
from ..core.config import get_settings
from ..core.logging import correlation_id, setup_logging
from .routes import applications, auth, export, groups, infrastructure, jobs, offsite, ops, snapshots, sources

log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):  # noqa: ANN202
    setup_logging("api")
    yield


def create_app() -> FastAPI:
    app = FastAPI(title="Backup Center API", version=__version__, lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json", redoc_url=None)

    @app.middleware("http")
    async def correlation(request: Request, call_next):  # noqa: ANN202
        cid = request.headers.get("x-correlation-id") or uuid.uuid4().hex[:16]
        token = correlation_id.set(cid[:64])
        try:
            resp = await call_next(request)
        finally:
            correlation_id.reset(token)
        resp.headers["X-Correlation-ID"] = cid[:64]
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Cache-Control", "no-store") if request.url.path.startswith("/api/") and "text/event-stream" not in resp.headers.get("content-type", "") else None
        return resp

    def err(status: int, code: str, message: str, details=None) -> JSONResponse:  # noqa: ANN001
        return JSONResponse({"error": {"code": code, "message": message, "correlation_id": correlation_id.get(), "details": details}}, status_code=status)

    @app.exception_handler(HTTPException)
    async def http_exc(_r: Request, e: HTTPException):  # noqa: ANN202
        detail = e.detail
        return err(e.status_code, {401: "unauthenticated", 403: "forbidden", 404: "not_found", 409: "conflict", 429: "rate_limited"}.get(e.status_code, "error"), detail if isinstance(detail, str) else "request rejected", None if isinstance(detail, str) else detail)

    @app.exception_handler(RequestValidationError)
    async def val_exc(_r: Request, e: RequestValidationError):  # noqa: ANN202
        return err(422, "validation_error", "request validation failed", jsonable_encoder(e.errors()))

    @app.exception_handler(Exception)
    async def any_exc(_r: Request, e: Exception):  # noqa: ANN202
        log.exception("unhandled error")
        return err(500, "internal_error", "internal server error")

    prefix = "/api/v1"
    for r in (auth.router, sources.router, jobs.router, snapshots.router, offsite.router, ops.router, applications.router, infrastructure.router, groups.router, export.router):
        app.include_router(r, prefix=prefix)
    get_settings()
    return app


app = create_app()
