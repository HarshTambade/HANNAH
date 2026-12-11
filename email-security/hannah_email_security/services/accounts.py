"""Connecting and disconnecting mailboxes.

A connection has two halves. The provider's callback proves the browser was sent
back with consent, but not whose browser it is: someone could start a connection
and trick another person into consenting. So the callback only parks the tokens
and gives that browser a code; the connection exists once the HANNAH account that
started it presents the code.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
from datetime import timedelta

from sqlalchemy import delete, select, update

from ..db.models import EmailAccount, Job, MailSubscription, OAuthRequest, new_id, utcnow
from ..domain.enums import ConnectionStatus, JobStatus, Provider
from ..errors import ServiceError
from ..providers import oauth
from ..providers.http import ProviderError
from ..security.identity import Identity
from ..security.vault import VaultError
from . import audit
from .context import Context
from .settings import ensure_user
from .sync import request_sync
from .tokens import ACCESS, REFRESH, AccountGone

log = logging.getLogger("emailsec.accounts")
_LIFETIME = timedelta(minutes=10)
MAX_ACCOUNTS = 20
_MAX_PENDING = 5


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def start(context: Context, person: Identity, provider: Provider, *, protection: bool = False, filters: bool = False) -> str:
    if not oauth.configured(context.config, provider):
        raise ServiceError(503, f"Connecting {provider.value.title()} isn't set up on this server.", "provider-not-configured")
    if not context.vault.configured:
        raise ServiceError(503, "Mailbox sign-ins can't be stored on this server yet.", "vault-not-configured")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    with context.sessions() as session:
        ensure_user(session, person)
        # Only the newest attempts count, so they can't pile up.
        pending = session.scalars(select(OAuthRequest.id).where(OAuthRequest.user_id == person.user_id).order_by(OAuthRequest.expires_at.desc()).offset(_MAX_PENDING - 1)).all()
        session.execute(delete(OAuthRequest).where(OAuthRequest.id.in_(pending)))
        row = OAuthRequest(id=new_id(), user_id=person.user_id, provider=provider.value, state_hash=_hash(state), expires_at=utcnow() + _LIFETIME, sealed_verifier="")
        row.sealed_verifier = context.vault.seal(verifier, owner=row.id, purpose="verifier")
        session.add(row)
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="account.connect_started", target_type="email_account", detail={"provider": provider.value, "protection": protection or filters, "filters": filters})
        session.commit()
    return oauth.authorize_url(context.config, provider, state=state, verifier=verifier, protection=protection, filters=filters)


def callback(context: Context, provider: Provider, *, state: str, code: str) -> str:
    """The provider sent a browser back. Returns the code that finishes the connection."""
    expired = ServiceError(400, "This sign-in expired or was already used. Start again in HANNAH.", "expired")
    with context.sessions() as session:
        row = session.scalar(select(OAuthRequest).where(OAuthRequest.state_hash == _hash(state), OAuthRequest.provider == provider.value, OAuthRequest.expires_at > utcnow()))
        # Used up before anything else happens, whatever the outcome.
        if row is None or not session.execute(update(OAuthRequest).where(OAuthRequest.id == row.id, OAuthRequest.state_hash == _hash(state)).values(state_hash=None)).rowcount:
            raise expired
        request_id, sealed = row.id, row.sealed_verifier
        session.commit()
    try:
        verifier = context.vault.open(sealed, owner=request_id, purpose="verifier")
    except VaultError:
        # Sealed with a vault key this server no longer has: the person starts again, as with an expired one.
        raise expired from None
    try:
        tokens = oauth.exchange(context.http, context.config, provider, code=code, verifier=verifier)
        if oauth.missing_permission(provider, tokens.scopes):
            raise ServiceError(400, "Permission to read mail wasn't given. Start again and leave every box ticked.", "permission-missing")
        if not tokens.refresh:
            raise ServiceError(400, "The provider gave no lasting permission. Remove HANNAH from that account's connected apps and start again.", "permission-missing")
        owner = oauth.owner(context.http, provider, tokens.access)
    except ProviderError as error:
        log.warning("connection failed", extra={"fields": {"provider": provider.value, "reason": str(error)}})
        raise ServiceError(502, "The provider didn't complete the sign-in. Start again in HANNAH.", "provider-failed") from None
    completion = secrets.token_urlsafe(32)
    result = {"access": tokens.access, "refresh": tokens.refresh, "expires_in": tokens.expires_in, "scopes": tokens.scopes, "account_id": owner.account_id, "email": owner.email}
    with context.sessions() as session:
        done = session.execute(update(OAuthRequest).where(OAuthRequest.id == request_id, OAuthRequest.completion_hash.is_(None)).values(
            completion_hash=_hash(completion), sealed_result=context.vault.seal(json.dumps(result), owner=request_id, purpose="result"), expires_at=utcnow() + _LIFETIME))
        session.commit()
    if not done.rowcount:
        raise expired
    return completion


def complete(context: Context, person: Identity, code: str) -> EmailAccount:
    refused = ServiceError(400, "That code isn't valid or has expired. Start the connection again.", "expired")
    with context.sessions() as session:
        request = session.scalar(select(OAuthRequest).where(OAuthRequest.completion_hash == _hash(code), OAuthRequest.user_id == person.user_id, OAuthRequest.expires_at > utcnow()))
        if request is None or not session.execute(delete(OAuthRequest).where(OAuthRequest.id == request.id)).rowcount:
            raise refused
        try:
            result = json.loads(context.vault.open(request.sealed_result or "", owner=request.id, purpose="result"))
        except VaultError:
            raise refused from None
        account = session.scalar(select(EmailAccount).where(EmailAccount.user_id == person.user_id, EmailAccount.provider == request.provider, EmailAccount.provider_account_id == result["account_id"]))
        reconnected = account is not None
        if account is None:
            if len(session.scalars(select(EmailAccount.id).where(EmailAccount.user_id == person.user_id)).all()) >= MAX_ACCOUNTS:
                session.rollback()
                raise ServiceError(409, f"Up to {MAX_ACCOUNTS} mailboxes can be connected. Disconnect one first.", "too-many")
            account = EmailAccount(id=new_id(), user_id=person.user_id, provider=request.provider, provider_account_id=result["account_id"])
            session.add(account)
        account.email_address = result["email"]
        account.granted_scopes = result["scopes"]
        account.encrypted_refresh_token = context.vault.seal(result["refresh"], owner=account.id, purpose=REFRESH)
        account.encrypted_access_token = context.vault.seal(result["access"], owner=account.id, purpose=ACCESS)
        account.token_expiry = utcnow() + timedelta(seconds=result["expires_in"])
        account.connection_status = ConnectionStatus.CONNECTED.value
        account.last_error = None
        session.flush()
        # Messages that couldn't be read while the sign-in was broken are tried again.
        session.execute(update(Job).where(Job.kind == "fetch", Job.idempotency_key.startswith(f"{account.id}:"), Job.status.in_([JobStatus.DEAD.value, JobStatus.QUEUED.value])).values(status=JobStatus.QUEUED.value, attempts=0, run_at=utcnow(), finished_at=None).execution_options(synchronize_session=False))
        session.execute(update(MailSubscription).where(MailSubscription.email_account_id == account.id).values(renew_at=utcnow()).execution_options(synchronize_session=False))
        request_sync(session, account.id, immediately=True)
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="account.reconnected" if reconnected else "account.connected", target_type="email_account", target_id=account.id, detail={"provider": account.provider, "email_address": account.email_address})
        session.commit()
        return account


def disconnect(context: Context, person: Identity, account_id: str) -> dict[str, bool | str]:
    """Ends the provider's permission where it can, then deletes the mailbox and everything read from it. The audit log stays."""
    with context.sessions() as session:
        account = session.scalar(select(EmailAccount).where(EmailAccount.id == account_id, EmailAccount.user_id == person.user_id))
        if account is None:
            raise ServiceError(404, "That email account doesn't exist.", "not-found")
        subscription = session.get(MailSubscription, account_id)
    provider = Provider(account.provider)
    # Each step is worth trying, and none may keep the person from disconnecting.
    if subscription is not None and subscription.channel_id:
        try:
            context.mailbox(account.id, account.provider).close_push(subscription.channel_id)
        except (ProviderError, VaultError, AccountGone) as error:
            log.warning("push channel not closed", extra={"fields": {"provider": provider.value, "reason": type(error).__name__}})
    revoked = False
    try:
        if account.encrypted_refresh_token:
            # Google withdraws the whole grant, so another HANNAH account using this same mailbox must connect again.
            with context.sessions() as session:
                latest = session.get(EmailAccount, account_id)
            revoked = oauth.revoke(context.http, provider, context.vault.open((latest or account).encrypted_refresh_token, owner=account.id, purpose=REFRESH))
    except (ProviderError, VaultError) as error:
        log.warning("access not revoked", extra={"fields": {"provider": provider.value, "reason": type(error).__name__}})
    with context.sessions() as session:
        session.execute(delete(Job).where(Job.idempotency_key.startswith(f"{account_id}:"), Job.status != JobStatus.RUNNING.value).execution_options(synchronize_session=False))
        session.execute(delete(EmailAccount).where(EmailAccount.id == account_id))
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="account.disconnected", target_type="email_account", target_id=account_id, detail={"provider": provider.value, "email_address": account.email_address, "access_withdrawn": revoked})
        session.commit()
    where = "Google Account → Security → Third-party access" if provider is Provider.GMAIL else "account.live.com/consent/Manage (work accounts: myapps.microsoft.com)"
    return {"disconnected": True, "provider_access_revoked": revoked, **({} if revoked else {"note": f"HANNAH deleted its copy of the sign-in. To withdraw the permission at the provider too, open {where}."})}
