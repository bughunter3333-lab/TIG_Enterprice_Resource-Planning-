import logging
import uuid
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from slowapi.errors import RateLimitExceeded
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm.exc import StaleDataError

from app.core.limiter import limiter
from app.core.config import settings
from app.core.logging_config import configure_logging, request_id_var
from app.routers import (
    accounting,
    auth,
    users,
    jobs,
    inventory,
    customers,
    suppliers,
    purchase_orders,
    ai,
    import_data,
    card_files,
    open_freight,
    reports,
    email_router,
    settings_router,
    styles,
    document_templates,
)
from app.routers import (
    health,
    pdf,
    ship_to,
    supplier_price_list,
    goods_receipt,
    accounts_payable,
    analytics,
    saved_lists,
    dispatch_sessions,
    rack_sections,
    logos,
    crash_reports,
    credit_notes,
    job_lines,
    status_times,
    production_board,
    remittances,
    xero,
)
from app.routers.admin_settings import router as admin_settings_router

configure_logging(json_logs=settings.is_production)

# The interactive docs and the schema behind them are a complete, clickable map
# of every endpoint and payload. Useful in development; in production, on a
# public URL, they hand that map to anyone who asks. `openapi_url=None` turns
# off all three routes, since /docs and /redoc both read from it.
_docs = (
    {}
    if not settings.is_production
    else {
        "docs_url": None,
        "redoc_url": None,
        "openapi_url": None,
    }
)
app = FastAPI(title="Total Image ERP API", version="1.0.0", **_docs)

app.state.limiter = limiter


async def _rate_limited(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    # slowapi's own handler answers `{"error": ...}`. Every other error in this
    # API is `{"detail": ...}`, which is the one field the frontend reads — so a
    # rate-limited sign-in showed "Request failed: 429" instead of a reason.
    return JSONResponse(
        status_code=429,
        content={"detail": "Too many requests. Wait a minute and try again."},
    )


app.add_exception_handler(RateLimitExceeded, _rate_limited)


async def _invalid_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # FastAPI's own answer repeats what was sent — `input` — beside each
    # error: a refused password, or the whole body (current password and all)
    # when another field was missing. Which field, and why, is all the screen
    # reads and all that goes back.
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {
                    "type": e.get("type"),
                    "loc": list(e.get("loc", ())),
                    "msg": e.get("msg"),
                }
                for e in exc.errors()
            ]
        },
    )


app.add_exception_handler(RequestValidationError, _invalid_request)

# Postgres stops one of two requests that waited on each other: a deadlock, a
# serialization failure, a wait past lock_timeout. A job another request saved
# first fails its version check. Nothing of it was saved, and the next attempt
# meets nothing — a conflict to try again, not a server error and a crash
# report. The lock order (app/core/row_locks.py) keeps the known paths from
# meeting at all; this is for whatever still does.
_TRY_AGAIN_PGCODES = frozenset({"40P01", "40001", "55P03"})


async def _try_again(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, OperationalError):
        if getattr(exc.orig, "pgcode", None) not in _TRY_AGAIN_PGCODES:
            raise exc
    logging.getLogger(__name__).warning(
        "Two requests met on the same rows: %s %s: %s",
        request.method,
        request.url.path,
        str(exc).splitlines()[0],
    )
    return JSONResponse(
        status_code=409,
        content={
            "detail": (
                "Someone else changed the same records at the same moment, so "
                "nothing was saved. Try again."
            )
        },
    )


app.add_exception_handler(OperationalError, _try_again)
app.add_exception_handler(StaleDataError, _try_again)


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = request_id
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
        except Exception:
            # An unhandled error still answers with its request id — in the
            # header and the body — so a crash report can name the log lines
            # that go with it (docs/superpowers/specs/2026-11-08-crash-reports.md).
            logging.getLogger("app").exception("unhandled error")
            response = JSONResponse(
                status_code=500,
                content={"detail": "Internal Server Error", "request_id": request_id},
            )
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        )
        # Browsers reach the API through the frontend host's proxy, whose CDN
        # may keep an answer for the next caller. Answers carry one person's
        # data, so none is stored — by the CDN or by the browser.
        response.headers.setdefault("Cache-Control", "no-store")
        return response


# Every open screen re-fetches its lists each minute, through two hops that
# meter the bytes they carry (the API function, then the frontend's rewrite,
# both on Vercel).
# JSON shrinks several times over; answers under 1 KB are not worth it. Added
# first so it sits next to the routes: the middleware added after it re-sends
# a body in pieces, and a body that arrives in pieces is compressed whatever
# its size.
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(SecurityHeadersMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
)

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(jobs.router)
app.include_router(inventory.router)
app.include_router(customers.router)
app.include_router(suppliers.router)
app.include_router(purchase_orders.router)
app.include_router(ai.router)
app.include_router(import_data.router)
app.include_router(card_files.router)
app.include_router(open_freight.router)
app.include_router(reports.router)
app.include_router(email_router.router)
app.include_router(settings_router.router)
app.include_router(styles.router)
app.include_router(pdf.router)
app.include_router(ship_to.router)
app.include_router(supplier_price_list.router)
app.include_router(goods_receipt.router)
app.include_router(document_templates.router)
app.include_router(accounts_payable.router)
app.include_router(analytics.router)
app.include_router(admin_settings_router)
app.include_router(saved_lists.router)
app.include_router(dispatch_sessions.router)
app.include_router(rack_sections.router)
app.include_router(accounting.router)
app.include_router(xero.router)
app.include_router(logos.router)
app.include_router(remittances.router)
app.include_router(production_board.router)
app.include_router(crash_reports.router)
app.include_router(credit_notes.router)
app.include_router(job_lines.router)
app.include_router(status_times.router)
