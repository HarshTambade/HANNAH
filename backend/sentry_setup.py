"""Optional Sentry initialization for the Python FastAPI service.

The integration is metadata-only by construction: `data_collection` turns off
identity, cookies, headers, query strings, request and response bodies, AI
prompts and outputs, and stack-frame variables (sentry-sdk 3 collects all of
them by default), and Authorization headers plus chat payloads are redacted
again before transmission.
"""

from __future__ import annotations

import os

from backend.privacy_scrub import sanitize_breadcrumb, sanitize_event, sanitize_span

_initialized = False


def _sample_rate(value: str | None, fallback: float) -> float:
    try:
        parsed = float(value) if value is not None else fallback
    except (TypeError, ValueError):
        return fallback
    return max(0.0, min(1.0, parsed))


def init_sentry() -> bool:
    """Initialize Sentry once; returns True when error tracking is active."""
    global _initialized
    if _initialized:
        return True
    if os.getenv("SENTRY_ENABLED", "").strip().lower() == "false":
        return False
    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        return False

    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
        from sentry_sdk.integrations.starlette import StarletteIntegration
    except ImportError:
        print("[observability] SENTRY_DSN is set but sentry-sdk is not installed; error tracking is disabled.")
        return False

    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=os.getenv("SENTRY_ENVIRONMENT") or os.getenv("NODE_ENV") or "development",
            release=os.getenv("SENTRY_RELEASE") or None,
            # sentry-sdk 3 replaced send_default_pii with per-category switches; all off.
            data_collection={
                "user_info": False,
                "cookies": {"mode": "off"},
                "http_headers": {"request": {"mode": "off"}},
                "url_query_params": {"mode": "off"},
                "http_bodies": [],
                "gen_ai": {"inputs": False, "outputs": False},
                "mcp": {"inputs": False, "outputs": False},
                "graphql": {"document": False, "variables": False},
                "database_query_data": False,
                "stack_frame_variables": False,
            },
            attach_stacktrace=True,
            max_breadcrumbs=20,
            traces_sample_rate=_sample_rate(os.getenv("SENTRY_TRACES_SAMPLE_RATE"), 0.1),
            integrations=[
                StarletteIntegration(),
                FastApiIntegration(),
            ],
            before_send=lambda event, _hint: sanitize_event(event),
            before_send_span=lambda span, _hint: sanitize_span(span),
            before_breadcrumb=sanitize_breadcrumb,
        )
    except Exception as error:  # Telemetry must never prevent the agent from starting.
        print(f"[observability] Sentry could not initialize ({type(error).__name__}); error tracking is disabled.")
        return False
    sentry_sdk.set_tag("service", "hannah-python")
    _initialized = True
    print("[observability] Sentry error tracking enabled for the Python service.")
    return True


def is_sentry_enabled() -> bool:
    return _initialized
