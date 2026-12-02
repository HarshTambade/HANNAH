"""Finding new messages and storing them, once each.

A sync job asks the provider what is new and queues one fetch job per message,
then saves the position, in that order. A crash or a repeated notification
repeats work; it doesn't lose or duplicate a message.
"""
from __future__ import annotations

import hashlib
import logging
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db.models import Email, EmailAccount, EmailAttachment, EmailContent, Job, new_id, utcnow
from ..domain.enums import ActorType, ConnectionStatus, JobStatus
from ..domain.messages import NormalizedEmail
from ..providers.http import CursorExpired, NotFound, Rejected
from . import audit, queue
from .context import Context
from .tokens import AccountGone

log = logging.getLogger("emailsec.sync")
SYNC, FETCH = "sync", "fetch"
# With the backoff's hour at most, about two days: a long provider outage must not lose messages.
FETCH_ATTEMPTS = 60
_OVERLAP = timedelta(hours=1)


def request_sync(session: Session, account_id: str, *, immediately: bool = False) -> bool:
    """Queue a sync unless one is already waiting. A running one doesn't count: it may have looked already."""
    waiting = session.scalar(select(Job).where(Job.kind == SYNC, Job.idempotency_key.startswith(f"{account_id}:"), Job.status == JobStatus.QUEUED.value).limit(1))
    if waiting is not None:
        if immediately:
            session.execute(update(Job).where(Job.id == waiting.id, Job.status == JobStatus.QUEUED.value).values(run_at=utcnow()).execution_options(synchronize_session=False))
        return False
    return queue.enqueue(session, SYNC, f"{account_id}:{new_id()}", {"account_id": account_id})


def _fetch_key(account_id: str, message_id: str) -> str:
    key = f"{account_id}:{message_id}"
    return key if len(key) <= 255 else f"{account_id}:{hashlib.sha256(message_id.encode()).hexdigest()}"


def sync_account(context: Context, account_id: str) -> None:
    with context.sessions() as session:
        account = session.get(EmailAccount, account_id)
    if account is None:
        raise AccountGone
    if account.connection_status != ConnectionStatus.CONNECTED.value:
        return
    started, cursor = utcnow(), account.sync_cursor
    since = account.last_synced_at - _OVERLAP if account.last_synced_at else account.created_at - timedelta(days=context.config.initial_lookback_days)
    mailbox = context.mailbox(account_id, account.provider)
    if cursor is None:
        _take(context, account_id, mailbox.backfill(since), cursor, started)
        return
    try:
        _take(context, account_id, mailbox.changes(cursor), cursor, started)
    except (CursorExpired, Rejected):  # a position the provider calls malformed is as useless as an expired one
        _note(context, account_id, "sync.position_expired", {"since": since.isoformat()})
        _take(context, account_id, mailbox.backfill(since), cursor, started)


def _take(context: Context, account_id: str, pages, cursor: str | None, started) -> None:
    following, truncated = None, False
    for page in pages:
        truncated = truncated or page.truncated
        following = page.next_cursor
        with context.sessions() as session:
            # Locked so that disconnecting can't leave jobs behind.
            if session.scalar(select(EmailAccount.id).where(EmailAccount.id == account_id).with_for_update()) is None:
                raise AccountGone
            known = set(session.scalars(select(Email.provider_message_id).where(Email.email_account_id == account_id, Email.provider_message_id.in_(page.message_ids))))
            for message_id in page.message_ids:
                if message_id in known:
                    continue
                if len(message_id) > 255:
                    log.error("message id too long", extra={"fields": {"account_id": account_id}})
                    audit.record(session, user_id=session.get(EmailAccount, account_id).user_id, actor=ActorType.SYSTEM, action="email.not_read", target_type="email_account", target_id=account_id, result="failed", detail={"reason": "message id too long"})
                    continue
                queue.enqueue(session, FETCH, _fetch_key(account_id, message_id), {"account_id": account_id, "message_id": message_id}, max_attempts=FETCH_ATTEMPTS)
            session.commit()
    with context.sessions() as session:
        same = EmailAccount.sync_cursor.is_(None) if cursor is None else EmailAccount.sync_cursor == cursor
        # If another sync moved the position meanwhile, that one's is kept; this one's messages are queued either way.
        session.execute(update(EmailAccount).where(EmailAccount.id == account_id, same).values(sync_cursor=following, last_synced_at=started, last_error=None))
        session.commit()
    if truncated:
        _note(context, account_id, "sync.truncated", {"note": "The provider had more messages than one catch-up reads. Older ones weren't read."})


def _note(context: Context, account_id: str, action: str, detail: dict) -> None:
    with context.sessions() as session:
        account = session.get(EmailAccount, account_id)
        if account is not None:
            audit.record(session, user_id=account.user_id, actor=ActorType.SYSTEM, action=action, target_type="email_account", target_id=account_id, result="warning", detail=detail)
            session.commit()


def fetch_message(context: Context, account_id: str, message_id: str) -> None:
    with context.sessions() as session:
        account = session.get(EmailAccount, account_id)
        if account is None:
            raise AccountGone
        if session.scalar(select(Email.id).where(Email.email_account_id == account_id, Email.provider_message_id == message_id)):
            return
    try:
        message = context.mailbox(account_id, account.provider).fetch(message_id)
    except NotFound:
        return  # deleted before it was read
    store(context, account_id, message)


def store(context: Context, account_id: str, message: NormalizedEmail) -> str | None:
    """None when it is stored already."""
    email_id = new_id()
    sealed = context.vault.seal(message.model_dump_json(), owner=email_id, purpose="content")
    with context.sessions() as session:
        session.add(Email(
            id=email_id, email_account_id=account_id, provider_message_id=message.provider_message_id, provider_thread_id=message.provider_thread_id, message_id_header=message.message_id_header,
            sender_email=message.sender.email, sender_name=message.sender.name, reply_to=", ".join(item.email for item in message.reply_to) or None,
            subject=message.subject, received_at=message.received_at, normalized_content_reference=f"email_contents:{email_id}",
        ))
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            if session.get(EmailAccount, account_id) is None:
                raise AccountGone from None
            if session.scalar(select(Email.id).where(Email.email_account_id == account_id, Email.provider_message_id == message.provider_message_id)) is None:
                raise
            return None
        session.add(EmailContent(email_id=email_id, sealed=sealed))
        queue.enqueue(session, "analyze", f"{account_id}:{email_id}", {"account_id": account_id, "email_id": email_id}, max_attempts=60)
        session.add_all([EmailAttachment(email_id=email_id, provider_reference=item.provider_attachment_id, filename=item.filename, file_size=item.size) for item in message.attachments])
        session.commit()
    return email_id


def load_content(context: Context, session: Session, email_id: str) -> NormalizedEmail | None:
    row = session.get(EmailContent, email_id)
    return NormalizedEmail.model_validate_json(context.vault.open(row.sealed, owner=email_id, purpose="content")) if row else None
