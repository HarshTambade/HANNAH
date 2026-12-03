from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from .. import __version__
from ..config import Config, get_config
from ..db.session import make_engine, make_sessions
from ..errors import ServiceError
from ..logs import configure_logging
from ..migrate import alembic_config
from ..providers.http import ProviderHttp
from ..providers.pubsub import PushVerifier
from ..security.identity import HannahIdentity
from ..security.ratelimit import RateLimiter
from ..security.vault import Vault
from ..services.context import Context
from .alerts import router as alerts
from .dashboard import router as dashboard
from .mailboxes import router as mailboxes
from .middleware import RequestMiddleware
from .protection import router as protection
from .routes import router

log = logging.getLogger("emailsec")


def create_app(config: Config | None = None, *, identity: HannahIdentity | None = None, http: ProviderHttp | None = None) -> FastAPI:
    config = config or get_config()
    configure_logging(config.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        log.info("started", extra={"fields": {"version": __version__, "environment": config.environment, "automation_disabled": config.automation_disabled}})
        yield
        app.state.identity.close()
        app.state.context.http.close()
        app.state.engine.dispose()

    documented = config.environment != "production"
    app = FastAPI(title="HANNAH Email Security", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url="/openapi.json" if documented else None)
    app.state.config = config
    app.state.engine = make_engine(config.database_url.get_secret_value())
    app.state.sessions = make_sessions(app.state.engine)
    app.state.identity = identity or HannahIdentity(config.hannah_api_url, cache_seconds=config.identity_cache_seconds)
    app.state.limiter = RateLimiter(config.rate_limit_per_minute)
    app.state.vault = Vault(config.vault_key.get_secret_value(), config.previous_keys)
    # Callbacks and notifications come from the providers' shared addresses, so they have their own, higher limit.
    app.state.public_limiter = RateLimiter(config.rate_limit_per_minute * 5)
    http = http or ProviderHttp()
    app.state.context = Context(config, app.state.sessions, app.state.vault, http)
    app.state.push_verifier = PushVerifier(http, audience=config.gmail_push_audience, service_account=config.gmail_push_service_account) if config.gmail_push else None
    expected_revision = ScriptDirectory.from_config(alembic_config()).get_current_head()

    @app.exception_handler(ServiceError)
    async def _service_error(_request: Request, error: ServiceError):
        headers = {"Retry-After": str(error.retry_after)} if error.retry_after else None
        return JSONResponse({"error": error.message, "code": error.code}, status_code=error.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _invalid(_request: Request, error: RequestValidationError):
        # Where the problem is, without echoing what was sent.
        problems = [{"field": ".".join(str(part) for part in item["loc"])[:200], "problem": item["type"]} for item in error.errors()[:20]]
        return JSONResponse({"error": "The request isn't valid.", "code": "invalid", "problems": problems}, status_code=422)

    @app.exception_handler(HTTPException)
    async def _http_error(_request: Request, error: HTTPException):
        return JSONResponse({"error": str(error.detail), "code": "http-error"}, status_code=error.status_code, headers=error.headers)

    @app.get("/health/live")
    def live():
        return {"status": "ok"}

    @app.get("/health/ready")
    def ready():
        """Ready only when the database answers and has this version's tables. Says nothing about addresses or keys."""
        try:
            with app.state.engine.connect() as connection:
                revision = MigrationContext.configure(connection).get_current_revision()
            database = "ok" if revision == expected_revision else "migration-needed"
        except Exception:
            log.warning("database check failed", exc_info=True)
            database = "unavailable"
        ok = database == "ok"
        return JSONResponse({"status": "ready" if ok else "not-ready", "database": database, "token_storage": app.state.vault.configured}, status_code=200 if ok else 503)

    app.include_router(router)
    app.include_router(mailboxes)
    app.include_router(protection)
    app.include_router(alerts)
    app.include_router(dashboard)
    if config.origins:
        app.add_middleware(CORSMiddleware, allow_origins=sorted(config.origins), allow_credentials=True, allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type"])
    app.add_middleware(RequestMiddleware, max_body_bytes=config.max_body_bytes)
    return app
