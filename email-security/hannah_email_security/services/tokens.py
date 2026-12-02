"""Access tokens for one mailbox, refreshed when needed. No database transaction is open during a provider call."""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy import update

from ..db.models import EmailAccount, utcnow
from ..domain.enums import ActorType, ConnectionStatus, Provider
from ..providers import oauth
from ..providers.http import ReauthorizationRequired
from ..security.vault import VaultError
from . import audit
from .context import Context

REFRESH, ACCESS = "refresh", "access"
_EARLY = timedelta(minutes=5)


class AccountGone(Exception):
    """The mailbox was disconnected while work for it was waiting."""


class TokenSource:
    def __init__(self, context: Context, account_id: str):
        self._context, self._id = context, account_id

    def _load(self) -> EmailAccount:
        with self._context.sessions() as session:
            account = session.get(EmailAccount, self._id)
        if account is None:
            raise AccountGone
        if account.connection_status != ConnectionStatus.CONNECTED.value or not account.encrypted_refresh_token:
            raise ReauthorizationRequired("This mailbox has to be connected again.")
        return account

    def _open(self, sealed: str, purpose: str) -> str:
        return self._context.vault.open(sealed, owner=self._id, purpose=purpose)

    def get(self, refused: bool = False) -> str:
        """`refused`: the provider didn't accept the last token, so get a new one."""
        account = self._load()
        if not refused and account.encrypted_access_token and account.token_expiry and account.token_expiry - _EARLY > utcnow():
            try:
                return self._open(account.encrypted_access_token, ACCESS)
            except VaultError:
                pass  # sealed with a key that is gone; a new one follows
        return self._refresh(account)

    def _refresh(self, account: EmailAccount) -> str:
        before = account.encrypted_refresh_token
        try:
            tokens = oauth.refresh(self._context.http, self._context.config, Provider(account.provider), self._open(before, REFRESH))
        except VaultError:
            self._disconnected(before, "The stored sign-in can't be read.")
            raise ReauthorizationRequired("The stored sign-in can't be read.") from None
        except ReauthorizationRequired:
            # Another worker may have just replaced it, or the person reconnected.
            latest = self._load()
            if latest.encrypted_refresh_token != before and latest.encrypted_access_token:
                return self._open(latest.encrypted_access_token, ACCESS)
            self._disconnected(before, "The provider ended this mailbox's permission.")
            raise
        values = {"encrypted_access_token": self._context.vault.seal(tokens.access, owner=self._id, purpose=ACCESS), "token_expiry": utcnow() + timedelta(seconds=tokens.expires_in)}
        # Microsoft gives a new refresh token each time.
        if tokens.refresh or self._context.vault.needs_rewrap(before):
            values["encrypted_refresh_token"] = self._context.vault.seal(tokens.refresh or self._open(before, REFRESH), owner=self._id, purpose=REFRESH)
        with self._context.sessions() as session:
            # Only if nobody replaced the sign-in meanwhile: a newer connection must not be overwritten.
            session.execute(update(EmailAccount).where(EmailAccount.id == self._id, EmailAccount.encrypted_refresh_token == before).values(**values))
            session.commit()
        return tokens.access

    def _disconnected(self, before: str, why: str) -> None:
        with self._context.sessions() as session:
            changed = session.execute(
                update(EmailAccount).where(EmailAccount.id == self._id, EmailAccount.encrypted_refresh_token == before, EmailAccount.connection_status == ConnectionStatus.CONNECTED.value)
                .values(connection_status=ConnectionStatus.REAUTHORIZATION_REQUIRED.value, last_error=why, encrypted_access_token=None, token_expiry=None),
            )
            if changed.rowcount:
                account = session.get(EmailAccount, self._id)
                audit.record(session, user_id=account.user_id, actor=ActorType.SYSTEM, action="account.reauthorization_required", target_type="email_account", target_id=self._id, result="failed", detail={"reason": why})
            session.commit()
