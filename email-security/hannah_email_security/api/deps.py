from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from ..errors import ServiceError
from ..security.identity import Identity

_SAFE = {"GET", "HEAD", "OPTIONS"}


def get_session(request: Request) -> Iterator[Session]:
    with request.app.state.sessions() as session:
        yield session


def _credential(request: Request) -> str:
    header = request.headers.get("authorization")
    if header is not None:
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer":
            raise ServiceError(401, "Sign in to HANNAH first.", "signin-required")
        return token.strip()
    token = request.cookies.get("hannah_session", "")
    # A browser sends the cookie by itself, so a change must come from one of HANNAH's own pages.
    if token and request.method not in _SAFE and request.headers.get("origin") not in request.app.state.config.origins:
        raise ServiceError(403, "This request came from another site, so HANNAH didn't act on it.", "cross-site")
    # The cookie is only ever a browser session, never a developer key.
    return token if token.startswith("hs_") else ""


def caller_address(request: Request) -> str:
    """The connection's address. A forwarded one only from a proxy the operator named: anyone else could forge it."""
    direct = request.client.host if request.client else "unknown"
    if direct in request.app.state.config.proxies:
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if forwarded:
            return forwarded[:64]
    return direct


def current_identity(request: Request) -> Identity:
    """Anyone HANNAH recognizes. Limited by address before the sign-in check, and per person after it."""
    limiter = request.app.state.limiter
    limiter.check(f"ip:{caller_address(request)}")
    identity = request.app.state.identity.resolve(_credential(request), fresh=request.method not in _SAFE)
    limiter.check(f"user:{identity.user_id}")
    return identity


def current_person(identity: Annotated[Identity, Depends(current_identity)]) -> Identity:
    """A signed-in person. A developer key may read but can't change protection."""
    if not identity.is_person:
        raise ServiceError(403, "Sign in to HANNAH to do that. A developer key can't change email protection.", "person-required")
    return identity


DbSession = Annotated[Session, Depends(get_session)]
Caller = Annotated[Identity, Depends(current_identity)]
Person = Annotated[Identity, Depends(current_person)]
