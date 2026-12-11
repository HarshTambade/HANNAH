"""Connecting mailboxes, reading what was received, and the providers' callbacks and notifications."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import and_, func, or_, select

from ..analysis.ollama import ModelUnavailable, OllamaClassifier
from ..db.models import Email, EmailAccount, EmailAttachment, EmailContent, EmailUrl, Job, MailSubscription
from ..domain.enums import Classification, ConnectionStatus, JobStatus, ProcessingStatus, Provider, PushStatus, ScanStatus, Severity
from ..errors import ServiceError
from ..providers.http import ProviderError
from ..security.redaction import MaskedText
from ..services import accounts, analysis, push, response, sync
from ..services.context import Context
from .deps import Caller, DbSession, Person, caller_address

router = APIRouter(prefix="/api/v1")


def get_context(request: Request) -> Context:
    return request.app.state.context


Ctx = Annotated[Context, Depends(get_context)]


def _limit(request: Request, name: str) -> None:
    # The caller's own address: behind a named proxy, everyone would otherwise share the proxy's one limit.
    request.app.state.public_limiter.check(f"{name}:{caller_address(request)}")


class EmailAccountOut(BaseModel):
    """Named fields only, so a token column can't slip into an answer."""

    model_config = ConfigDict(from_attributes=True)
    id: str
    provider: Provider
    email_address: str
    connection_status: ConnectionStatus
    last_synced_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime
    # May HANNAH quarantine and label messages here, and create filters?
    protection: bool = False
    filters: bool = False

    @classmethod
    def of(cls, row: EmailAccount):
        return cls.model_validate(row).model_copy(update={"protection": response.can(row, "protect"), "filters": response.can(row, "filter")})


class EmailAccountDetail(EmailAccountOut):
    push: PushStatus | None
    messages: int
    # Received but not read, after every retry. They haven't been checked.
    messages_not_read: int


class AttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    filename: str
    file_size: int
    scan_status: ScanStatus


class EmailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    email_account_id: str
    sender_email: str
    sender_name: str
    reply_to: str | None
    subject: MaskedText
    received_at: datetime
    # "pending" means nobody has checked it yet. It never means safe.
    processing_status: ProcessingStatus
    classification: Classification | None = None
    severity: Severity | None = None
    recommended_action: str | None = None


class EmailDetail(EmailOut):
    attachments: list[AttachmentOut]
    content_stored: bool


class EvidenceOut(BaseModel):
    source: str
    code: str
    detail: str
    severity: Severity


class AnalysisOut(BaseModel):
    classification: Classification
    severity: Severity
    # How settled the rules are. Not a probability.
    confidence_score: float
    explanation: str
    recommended_action: str
    evidence: list[EvidenceOut]
    authentication_results: dict
    link_domains: list[str]
    model_version: str
    # The fixed checks have run; the local model hasn't yet.
    awaiting_model: bool
    analyzed_at: datetime


class ConnectOut(BaseModel):
    authorization_url: str


class CompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=20, max_length=100)


# ---------- accounts ----------
@router.get("/email-accounts")
def list_accounts(caller: Caller, db: DbSession) -> list[EmailAccountOut]:
    rows = db.scalars(select(EmailAccount).where(EmailAccount.user_id == caller.user_id).order_by(EmailAccount.created_at))
    return [EmailAccountOut.of(row) for row in rows]


class ConnectIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Let HANNAH move and label messages (quarantine). Read-only without it.
    protection: StrictBool = False
    # Also let it create the provider's own filters for blocked senders.
    filters: StrictBool = False


@router.post("/email-accounts/{provider}/connect")
def connect(provider: Provider, person: Person, context: Ctx, body: ConnectIn | None = None) -> ConnectOut:
    body = body or ConnectIn()
    return ConnectOut(authorization_url=accounts.start(context, person, provider, protection=body.protection, filters=body.filters))


@router.post("/email-accounts/complete")
def complete(body: CompleteIn, person: Person, context: Ctx) -> EmailAccountOut:
    return EmailAccountOut.of(accounts.complete(context, person, body.code))


def _own(db: DbSession, user_id: str, account_id: str) -> EmailAccount:
    # Someone else's account and a missing one look the same.
    row = db.scalar(select(EmailAccount).where(EmailAccount.id == account_id, EmailAccount.user_id == user_id))
    if row is None:
        raise ServiceError(404, "That email account doesn't exist.", "not-found")
    return row


@router.get("/email-accounts/{account_id}")
def get_account(account_id: str, caller: Caller, db: DbSession) -> EmailAccountDetail:
    row = _own(db, caller.user_id, account_id)
    channel = db.get(MailSubscription, account_id)
    return EmailAccountDetail(
        **EmailAccountOut.of(row).model_dump(), push=channel.status if channel else None,
        messages=db.scalar(select(func.count()).select_from(Email).where(Email.email_account_id == account_id)),
        messages_not_read=db.scalar(select(func.count()).select_from(Job).where(Job.kind == sync.FETCH, Job.status == JobStatus.DEAD.value, Job.idempotency_key.startswith(f"{account_id}:"))),
    )


@router.post("/email-accounts/{account_id}/sync", status_code=202)
def sync_now(account_id: str, person: Person, db: DbSession) -> dict[str, str]:
    row = _own(db, person.user_id, account_id)
    if row.connection_status != ConnectionStatus.CONNECTED.value:
        raise ServiceError(409, "Connect this mailbox again first.", "reauthorization-required")
    sync.request_sync(db, account_id)
    db.commit()
    return {"status": "queued"}


@router.delete("/email-accounts/{account_id}")
def disconnect(account_id: str, person: Person, context: Ctx) -> dict[str, bool | str]:
    return accounts.disconnect(context, person, account_id)


# ---------- emails ----------
@router.get("/emails")
def list_emails(caller: Caller, db: DbSession, account_id: str | None = None, limit: Annotated[int, Query(ge=1, le=200)] = 50, before: AwareDatetime | None = None, before_id: str | None = None) -> list[EmailOut]:
    query = select(Email).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAccount.user_id == caller.user_id)
    if account_id is not None:
        query = query.where(Email.email_account_id == account_id)
    if before is not None:
        earlier = Email.received_at < before
        query = query.where(or_(earlier, and_(Email.received_at == before, Email.id < before_id)) if before_id else earlier)
    return [_email_out(db, row) for row in db.scalars(query.order_by(Email.received_at.desc(), Email.id.desc()).limit(limit)).all()]


def _email_out(db: DbSession, row: Email) -> EmailOut:
    out, latest = EmailOut.model_validate(row), analysis.latest_for(db, row.id)
    if latest is not None:
        out.classification, out.severity, out.recommended_action = Classification(latest.classification), Severity(latest.severity), latest.recommended_action
    return out


def _own_email(db: DbSession, user_id: str, email_id: str) -> Email:
    row = db.scalar(select(Email).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == email_id, EmailAccount.user_id == user_id))
    if row is None:
        raise ServiceError(404, "That email doesn't exist.", "not-found")
    return row


@router.get("/emails/{email_id}/analysis")
def get_analysis(email_id: str, caller: Caller, db: DbSession) -> AnalysisOut:
    _own_email(db, caller.user_id, email_id)
    row = analysis.latest_for(db, email_id)
    if row is None:
        raise ServiceError(404, "This email hasn't been analyzed yet. That doesn't mean it is safe.", "not-analyzed")
    return AnalysisOut(
        classification=row.classification, severity=row.severity, confidence_score=row.confidence_score, explanation=row.explanation, recommended_action=row.recommended_action, evidence=row.suspicious_indicators,
        authentication_results=row.authentication_results, link_domains=sorted(set(db.scalars(select(EmailUrl.normalized_domain).where(EmailUrl.email_id == email_id)))), model_version=row.model_version,
        awaiting_model=analysis.awaiting_model(row), analyzed_at=row.analyzed_at,
    )


@router.post("/emails/{email_id}/analyze", status_code=202)
def analyze_again(email_id: str, person: Person, db: DbSession) -> dict[str, str]:
    row = _own_email(db, person.user_id, email_id)
    if db.get(EmailContent, email_id) is None:
        raise ServiceError(409, "This email's content is no longer kept, so it can't be analyzed again.", "content-gone")
    analysis.request(db, row.email_account_id, email_id, again=True)
    db.commit()
    return {"status": "queued"}


@router.get("/integrations/local-model")
def local_model(caller: Caller, context: Ctx) -> dict[str, str | bool | None]:
    if not context.config.ollama_url:
        return {"configured": False, "available": False, "model": None, "problem": None}
    probe = OllamaClassifier(context.config.ollama_url, context.config.ollama_model, timeout=5)
    try:
        return {"configured": True, "available": True, "model": probe.check(), "problem": None}
    except ModelUnavailable as problem:
        return {"configured": True, "available": False, "model": context.config.ollama_model, "problem": str(problem)}
    finally:
        probe.close()


@router.get("/emails/{email_id}")
def get_email(email_id: str, caller: Caller, db: DbSession) -> EmailDetail:
    row = _own_email(db, caller.user_id, email_id)
    attachments = db.scalars(select(EmailAttachment).where(EmailAttachment.email_id == email_id).order_by(EmailAttachment.id)).all()
    return EmailDetail(**_email_out(db, row).model_dump(), attachments=[AttachmentOut.model_validate(item) for item in attachments], content_stored=db.get(EmailContent, email_id) is not None)


# ---------- the provider sends a browser back ----------
def _page(title: str, text: str, code: str = "", status: int = 200) -> HTMLResponse:
    # Fixed words and our own code only: nothing from the request is shown.
    shown = f"<p><code>{code}</code></p>" if code else ""
    return HTMLResponse(f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width'><title>{title}</title><h1>{title}</h1><p>{text}</p>{shown}</html>", status_code=status)


@router.get("/oauth/{provider}/callback", include_in_schema=False)
def oauth_callback(provider: Provider, request: Request, context: Ctx, state: Annotated[str, Query(max_length=200)] = "", code: Annotated[str, Query(max_length=4000)] = "", error: Annotated[str, Query(max_length=200)] = "") -> Response:
    _limit(request, "callback")
    if error or not state or not code:
        return _page("Not connected", "The sign-in was cancelled or is incomplete. Start again in HANNAH.", status=400)
    try:
        completion = accounts.callback(context, provider, state=state, code=code)
    except ServiceError as problem:
        return _page("Not connected", problem.message, status=problem.status)
    if context.config.connect_return_url:
        # After the #, so it reaches no server and no log.
        return RedirectResponse(f"{context.config.connect_return_url}#email-connect={completion}", status_code=303)
    return _page("One more step", "Paste this code in HANNAH within ten minutes to finish. Only do this if you started the connection yourself, and don't give it to anyone.", completion)


# ---------- notifications ----------
class PubSubMessage(BaseModel):
    data: str = Field(max_length=10_000)


class PubSubPush(BaseModel):
    message: PubSubMessage


@router.post("/webhooks/gmail", include_in_schema=False, status_code=204)
def gmail_webhook(body: PubSubPush, request: Request, db: DbSession) -> None:
    _limit(request, "webhook")
    verifier = request.app.state.push_verifier
    if verifier is None:
        raise ServiceError(404, "Gmail notifications aren't set up on this server.", "not-configured")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    try:
        if scheme.lower() != "bearer" or not verifier.verify(token.strip()):
            raise ServiceError(401, "This notification isn't from Gmail.", "unverified")
    except ProviderError:
        raise ServiceError(503, "The notification can't be checked right now.", "unavailable", retry_after=30) from None
    try:
        address = json.loads(base64.b64decode(body.message.data, validate=True))["emailAddress"]
    except (binascii.Error, ValueError, KeyError, TypeError):
        return  # genuine but unreadable: accepted, so it isn't sent for ever
    if isinstance(address, str):
        push.gmail_notification(db, address[:320])
        db.commit()


class GraphNotification(BaseModel):
    subscriptionId: str = Field(max_length=255)
    clientState: str = Field(default="", max_length=255)
    lifecycleEvent: str | None = Field(default=None, max_length=100)


class GraphNotifications(BaseModel):
    value: list[GraphNotification] = Field(max_length=1000)


@router.post("/webhooks/outlook", include_in_schema=False, status_code=202)
async def outlook_webhook(request: Request, validationToken: Annotated[str | None, Query(max_length=2000)] = None) -> Response:
    _limit(request, "webhook")
    if validationToken is not None:
        # Microsoft checks a new address by having it repeat this. As plain text, so a browser runs nothing.
        return PlainTextResponse(validationToken)
    try:
        notifications = GraphNotifications.model_validate_json(await request.body())
    except ValueError:
        raise ServiceError(422, "The request isn't valid.", "invalid") from None
    from starlette.concurrency import run_in_threadpool

    await run_in_threadpool(_outlook_notifications, request.app.state.context, notifications)
    return Response(status_code=202)


def _outlook_notifications(context: Context, notifications: GraphNotifications) -> None:
    with context.sessions() as db:
        for item in {(entry.subscriptionId, entry.clientState, entry.lifecycleEvent) for entry in notifications.value}:
            push.outlook_notification(db, *item)
        db.commit()
