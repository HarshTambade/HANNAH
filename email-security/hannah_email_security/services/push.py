"""Push channels: opening, renewing and reading notifications.

A notification only ever means "look again". Nothing in it is believed: the sync
asks the provider itself.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import Config
from ..db.models import EmailAccount, MailSubscription, utcnow
from ..domain.enums import ConnectionStatus, Provider, PushStatus
from ..providers.http import NotFound, Rejected
from .context import Context
from .sync import request_sync

log = logging.getLogger("emailsec.push")
PUSH = "push"
_AGAIN_AFTER_FAILURE = timedelta(hours=6)


def enabled(config: Config, provider: str) -> bool:
    return config.gmail_push if Provider(provider) is Provider.GMAIL else config.outlook_push


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def ensure_channel(context: Context, account_id: str) -> None:
    """Open the mailbox's push channel, or renew it."""
    with context.sessions() as session:
        account = session.get(EmailAccount, account_id)
        row = session.get(MailSubscription, account_id)
    if account is None or account.connection_status != ConnectionStatus.CONNECTED.value or not enabled(context.config, account.provider):
        return
    client_state = secrets.token_urlsafe(32)
    options = {"topic": context.config.gmail_pubsub_topic, "url": f"{context.config.public_url}/api/v1/webhooks/outlook", "client_state": client_state}
    mailbox = context.mailbox(account_id, account.provider)
    renewed = row is not None and row.status == PushStatus.ACTIVE.value and bool(row.channel_id) and row.expires_at is not None and row.expires_at > utcnow()
    try:
        if renewed:
            try:
                channel = mailbox.renew_push(row.channel_id, **options)
            except NotFound:
                renewed = False
                channel = mailbox.open_push(**options)
        else:
            channel = mailbox.open_push(**options)
    except Rejected as error:
        # A setup problem, such as an address Microsoft can't reach. Polling goes on meanwhile.
        log.error("push channel refused", extra={"fields": {"account_id": account_id, "reason": str(error)}})
        _save(context, account_id, status=PushStatus.FAILED.value, renew_at=utcnow() + _AGAIN_AFTER_FAILURE)
        return
    left = channel.expires_at - utcnow()
    values = {"channel_id": channel.channel_id, "expires_at": channel.expires_at, "renew_at": utcnow() + max(timedelta(minutes=5), min(timedelta(days=1), left / 2)), "status": PushStatus.ACTIVE.value}
    if not renewed:
        values["client_state_hash"] = _hash(client_state)
    _save(context, account_id, **values)
    if not renewed:
        # Whatever arrived while no channel was open.
        with context.sessions() as session:
            request_sync(session, account_id)
            session.commit()


def _save(context: Context, account_id: str, **values) -> None:
    with context.sessions() as session:
        if session.scalar(select(EmailAccount.id).where(EmailAccount.id == account_id).with_for_update()) is None:
            return
        if not session.execute(update(MailSubscription).where(MailSubscription.email_account_id == account_id).values(**values)).rowcount:
            session.add(MailSubscription(email_account_id=account_id, **values))
        session.commit()


def gmail_notification(session: Session, email_address: str) -> int:
    accounts = session.scalars(select(EmailAccount.id).where(EmailAccount.provider == Provider.GMAIL.value, EmailAccount.email_address == email_address.lower(), EmailAccount.connection_status == ConnectionStatus.CONNECTED.value)).all()
    for account_id in accounts:
        request_sync(session, account_id)
    return len(accounts)


def outlook_notification(session: Session, subscription_id: str, client_state: str, lifecycle: str | None) -> bool:
    row = session.scalar(select(MailSubscription).where(MailSubscription.channel_id == subscription_id).limit(1))
    # Compared either way, so an unknown channel takes as long as a wrong secret.
    if not hmac.compare_digest((row.client_state_hash or "") if row else "", _hash(client_state)) or row is None:
        return False
    if lifecycle == "subscriptionRemoved":
        row.status, row.renew_at = PushStatus.FAILED.value, utcnow()
    elif lifecycle == "reauthorizationRequired":
        row.renew_at = utcnow()
    request_sync(session, row.email_account_id)
    return True
