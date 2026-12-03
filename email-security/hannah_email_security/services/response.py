"""What happens to an analyzed email, and what a person can undo.

Policy, from the specification:
  quarantine recommended -> quarantine, if automatic quarantine is on; otherwise flag and alert
  warn (suspicious)      -> flag and alert
  review (uncertain)     -> flag and alert, or a reversible review quarantine if the person chose that
  none                   -> nothing
Nothing is ever deleted by HANNAH. A person's release is final: HANNAH doesn't quarantine
that email again by itself.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..analysis import decision, domains
from ..db.models import Email, EmailAccount, EmailAnalysis, EmailAttachment, QuarantinedEmail, SecurityAction, SecurityAlert, SenderReputation, ThreatIndicator, new_id, utcnow
from ..domain.enums import ActionStatus, ActionType, ActorType, Classification, ConnectionStatus, IndicatorStatus, IndicatorType, NotificationStatus, Provider, QuarantineStatus, Severity, TrustStatus, UncertainPolicy
from ..errors import ServiceError
from ..providers.http import NotFound, ProviderError
from ..providers.respond import responder
from ..security.identity import Identity
from . import audit, blocklist, queue, settings
from .context import Context
from .tokens import TokenSource

log = logging.getLogger("emailsec.response")
RESPOND = "respond"
AUTO_BLOCK = timedelta(days=90)
_PERMISSIONS = {Provider.GMAIL: ("gmail.modify", "gmail.settings.basic"), Provider.OUTLOOK: ("mail.readwrite", "mailboxsettings.readwrite")}
_SPOOFABLE = {"own_domain_spoofed", "protected_domain_spoofed", "not_authorized", "not_aligned"}


def can(account: EmailAccount, what: str) -> bool:
    """`what`: "protect" (move and label messages) or "filter" (create the provider's own filters)."""
    granted = {item.rsplit("/", 1)[-1].lower() for item in (account.granted_scopes or "").split()}
    return _PERMISSIONS[Provider(account.provider)][0 if what == "protect" else 1] in granted


def request(session: Session, account_id: str, analysis_id: str) -> bool:
    return queue.enqueue(session, RESPOND, f"{account_id}:{analysis_id}", {"account_id": account_id, "analysis_id": analysis_id}, max_attempts=12)


def _mailbox(context: Context, account: EmailAccount):
    return responder(context.http, Provider(account.provider), TokenSource(context, account.id).get)


def _action(session: Session, email_id: str, kind: ActionType, reason: str, analysis_id: str | None, status: ActionStatus = ActionStatus.PENDING) -> SecurityAction:
    row = SecurityAction(id=new_id(), email_id=email_id, action_type=kind.value, action_status=status.value, action_reason=reason[:2000], evidence_reference=analysis_id, completed_at=None if status is ActionStatus.PENDING else utcnow())
    session.add(row)
    return row


def _finish(context: Context, action_id: str, status: ActionStatus, reason: str | None = None) -> None:
    with context.sessions() as session:
        values = {"action_status": status.value, "completed_at": utcnow()}
        if reason:
            values["action_reason"] = reason[:2000]
        session.execute(update(SecurityAction).where(SecurityAction.id == action_id).values(**values))
        session.commit()


def _alert(session: Session, user_id: str, email: Email, severity: Severity, title: str, description: str) -> None:
    """One alert per email; a later, worse finding raises it."""
    order = list(Severity)
    existing = session.scalar(select(SecurityAlert).where(SecurityAlert.email_id == email.id, SecurityAlert.acknowledged_at.is_(None)))
    if existing is None:
        session.add(SecurityAlert(user_id=user_id, email_id=email.id, severity=severity.value, title=title[:300], description=description[:4000], notification_status=NotificationStatus.PENDING.value))
    elif order.index(severity) > order.index(Severity(existing.severity)):
        existing.severity, existing.title, existing.description, existing.notification_status = severity.value, title[:300], description[:4000], NotificationStatus.PENDING.value


# ---------- automatic response ----------
def respond(context: Context, analysis_id: str) -> None:
    with context.sessions() as session:
        row = session.execute(select(EmailAnalysis, Email, EmailAccount).join(Email, EmailAnalysis.email_id == Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(EmailAnalysis.id == analysis_id)).one_or_none()
        if row is None:
            return  # deleted meanwhile
        analysis, email, account = row
        latest = session.scalar(select(EmailAnalysis.id).where(EmailAnalysis.email_id == email.id).order_by(EmailAnalysis.analyzed_at.desc(), EmailAnalysis.id.desc()).limit(1))
        if latest != analysis.id:
            return  # a newer analysis has its own response
        chosen = settings.read(session, account.user_id)
        released = session.scalar(select(QuarantinedEmail.id).where(QuarantinedEmail.email_id == email.id, QuarantinedEmail.quarantine_status == QuarantineStatus.RELEASED.value).limit(1))
        _observe(session, account.user_id, email, analysis)
        session.commit()
    action, classification = analysis.recommended_action, Classification(analysis.classification)
    automatic = chosen.automatic_quarantine_enabled and not context.config.automation_disabled
    why = analysis.explanation.split("\n", 1)[0]
    if action == decision.QUARANTINE:
        if automatic and not released:
            if quarantine(context, email.id, reason=f"{classification.value.replace('_', ' ')}: {why}", analysis_id=analysis.id, actor=ActorType.SYSTEM):
                _raise(context, account, email, Severity(analysis.severity), f"Quarantined: {email.subject[:120]}", f"{why} I moved it out of your inbox. You can release it from quarantine if I'm wrong.")
                _auto_block(context, account, email, analysis)
            return
        flag(context, email.id, analysis.id)
        held = "" if automatic else " Automatic quarantine is off, so it is still in your mailbox."
        _raise(context, account, email, Severity(analysis.severity), f"Dangerous email: {email.subject[:120]}", f"{why}{held} Don't open its links or attachments.")
    elif action == decision.WARN:
        flag(context, email.id, analysis.id)
        _raise(context, account, email, Severity(analysis.severity), f"Suspicious email: {email.subject[:120]}", f"{why} Don't open its links or attachments until you have checked it.")
    elif action == decision.REVIEW:
        if automatic and not released and chosen.uncertain_email_policy is UncertainPolicy.REVIEW_QUARANTINE:
            quarantine(context, email.id, reason=f"held for your review: {why}", analysis_id=analysis.id, actor=ActorType.SYSTEM, review=True)
        else:
            flag(context, email.id, analysis.id)
        _raise(context, account, email, Severity.MEDIUM if Severity(analysis.severity) is Severity.MEDIUM else Severity.LOW, f"Please review: {email.subject[:120]}", f"I'm not sure about this email. {why}")


def _raise(context: Context, account: EmailAccount, email: Email, severity: Severity, title: str, description: str) -> None:
    with context.sessions() as session:
        _alert(session, account.user_id, email, severity, title, description)
        session.commit()


def quarantine(context: Context, email_id: str, *, reason: str, analysis_id: str | None, actor: ActorType, user_id: str | None = None, review: bool = False) -> bool:
    """True when the email is (now) in quarantine."""
    with context.sessions() as session:
        email, account = session.execute(select(Email, EmailAccount).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == email_id)).one()
        if not can(account, "protect") or account.connection_status != ConnectionStatus.CONNECTED.value:
            _action(session, email_id, ActionType.QUARANTINE, f"Not done: {'HANNAH may only read this mailbox. Turn on protection to let it quarantine.' if account.connection_status == ConnectionStatus.CONNECTED.value else 'the mailbox has to be connected again.'}", analysis_id, ActionStatus.FAILED)
            audit.record(session, user_id=account.user_id, actor=actor, action="email.quarantine", target_type="email", target_id=email_id, result="failed", detail={"reason": "no permission"})
            _alert(session, account.user_id, email, Severity.HIGH, f"Couldn't quarantine: {email.subject[:120]}", f"HANNAH would have quarantined this email ({reason[:300]}), but may only read this mailbox. Turn on protection, and don't open the email meanwhile.")
            session.commit()
            return False
        row = session.scalar(select(QuarantinedEmail).where(QuarantinedEmail.email_id == email_id, QuarantinedEmail.quarantine_status.in_([QuarantineStatus.PENDING.value, QuarantineStatus.QUARANTINED.value])))
        if row is not None and row.quarantine_status == QuarantineStatus.QUARANTINED.value:
            return True
        if row is None:
            row = QuarantinedEmail(id=new_id(), email_id=email_id, quarantine_reason=reason[:2000], quarantine_status=QuarantineStatus.PENDING.value, kind="review" if review else "automatic" if actor is ActorType.SYSTEM else "manual")
            try:
                with session.begin_nested():
                    session.add(row)
            except IntegrityError:
                return False  # another worker is on it
        action = _action(session, email_id, ActionType.QUARANTINE, reason, analysis_id)
        session.commit()
        row_id, action_id, reference, message_id = row.id, action.id, row.provider_reference, email.provider_message_id
    mailbox = _mailbox(context, account)
    try:
        if reference is None:
            reference = mailbox.prepare(message_id)
            with context.sessions() as session:
                session.execute(update(QuarantinedEmail).where(QuarantinedEmail.id == row_id).values(provider_reference=reference))
                session.commit()
        mailbox.apply(message_id, reference)
        confirmed = mailbox.is_quarantined(message_id, reference)
    except NotFound:
        _settle(context, row_id, action_id, account.user_id, actor, email_id, QuarantineStatus.FAILED, ActionStatus.FAILED, "The email is no longer in the mailbox.")
        return False
    except ProviderError:
        _finish(context, action_id, ActionStatus.FAILED, "The provider couldn't be reached; trying again.")
        raise
    _settle(context, row_id, action_id, account.user_id, actor, email_id, QuarantineStatus.QUARANTINED if confirmed else QuarantineStatus.FAILED, ActionStatus.COMPLETED if confirmed else ActionStatus.UNVERIFIED,
            None if confirmed else "The provider accepted the change, but the email isn't shown as quarantined.", user_id=user_id)
    return confirmed


def _settle(context: Context, row_id: str, action_id: str, owner: str, actor: ActorType, email_id: str, status: QuarantineStatus, outcome: ActionStatus, why: str | None, user_id: str | None = None) -> None:
    with context.sessions() as session:
        session.execute(update(QuarantinedEmail).where(QuarantinedEmail.id == row_id).values(quarantine_status=status.value))
        session.execute(update(SecurityAction).where(SecurityAction.id == action_id).values(action_status=outcome.value, completed_at=utcnow(), **({"action_reason": why} if why else {})))
        audit.record(session, user_id=owner, actor=actor, action="email.quarantine", target_type="email", target_id=email_id, result="ok" if status is QuarantineStatus.QUARANTINED else "failed", detail={"quarantine_id": row_id, **({"reason": why} if why else {})})
        session.commit()


def flag(context: Context, email_id: str, analysis_id: str | None) -> None:
    """A visible label in the mailbox when HANNAH may change it, and always in HANNAH."""
    with context.sessions() as session:
        email, account = session.execute(select(Email, EmailAccount).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == email_id)).one()
        if session.scalar(select(SecurityAction.id).where(SecurityAction.email_id == email_id, SecurityAction.action_type == ActionType.FLAG.value, SecurityAction.action_status == ActionStatus.COMPLETED.value).limit(1)):
            return
        allowed = can(account, "protect") and account.connection_status == ConnectionStatus.CONNECTED.value
        action = _action(session, email_id, ActionType.FLAG, "Marked as suspicious." if allowed else "Marked as suspicious in HANNAH; HANNAH may only read this mailbox.", analysis_id, ActionStatus.PENDING if allowed else ActionStatus.COMPLETED)
        session.commit()
        action_id, message_id = action.id, email.provider_message_id
    if not allowed:
        return
    try:
        reference = _mailbox(context, account).flag(message_id)
    except NotFound:
        _finish(context, action_id, ActionStatus.FAILED, "The email is no longer in the mailbox.")
        return
    except ProviderError:
        _finish(context, action_id, ActionStatus.FAILED, "The provider couldn't be reached; trying again.")
        raise
    _finish(context, action_id, ActionStatus.COMPLETED, f"Marked as suspicious. ref={reference}")


def _observe(session: Session, user_id: str, email: Email, analysis: EmailAnalysis) -> None:
    """Indicators of a harmful email, kept per person as observed: evidence for later, not a block."""
    if Classification(analysis.classification) not in decision.MALICIOUS:
        return
    found = [(IndicatorType.SENDER_EMAIL, email.sender_email)]
    domain = domains.registrable(domains.address_domain(email.sender_email))
    if domain and domain not in domains.FREEMAIL and not domains.is_protected(domain):
        found.append((IndicatorType.SENDER_DOMAIN, domain))
    if analysis.authentication_results.get("sending_ip"):
        found.append((IndicatorType.INFRASTRUCTURE_IP, analysis.authentication_results["sending_ip"]))
    found += [(IndicatorType.FILE_SHA256, sha) for sha in session.scalars(select(EmailAttachment.sha256).where(EmailAttachment.email_id == email.id, EmailAttachment.sha256.is_not(None)))]
    for kind, value in found:
        if not value:
            continue
        row = session.scalar(select(ThreatIndicator).where(ThreatIndicator.user_id == user_id, ThreatIndicator.indicator_type == kind.value, ThreatIndicator.indicator_value == value))
        if row is not None:
            row.last_seen = utcnow()
            continue
        try:
            with session.begin_nested():
                session.add(ThreatIndicator(user_id=user_id, indicator_type=kind.value, indicator_value=value[:320], reputation="suspicious", threat_category=analysis.classification, evidence_source="analysis", confidence=analysis.confidence_score, status=IndicatorStatus.OBSERVED.value))
        except IntegrityError:
            pass


def _auto_block(context: Context, account: EmailAccount, email: Email, analysis: EmailAnalysis) -> None:
    """After a confirmed threat, its sender's address is blocked for a while, unless it may have been forged.

    A forged sender is someone else's address: blocking it would hold that person's real mail.
    """
    if Severity(analysis.severity) not in {Severity.HIGH, Severity.CRITICAL} or not email.sender_email:
        return
    codes = {item.get("code") for item in analysis.suspicious_indicators}
    owned = analysis.authentication_results.get("aligned") or codes & {"sender_lookalike", "sender_typo"}
    if not owned or codes & _SPOOFABLE:
        return
    try:
        value = blocklist.normalize(IndicatorType.SENDER_EMAIL, email.sender_email)
    except ServiceError:
        return
    _block(context, account.user_id, IndicatorType.SENDER_EMAIL, value, expires=utcnow() + AUTO_BLOCK, actor=ActorType.SYSTEM, note=f"After a {analysis.classification.replace('_', ' ')} email.", provider_filter=True)


# ---------- blocking ----------
def _block(context: Context, user_id: str, kind: IndicatorType, value: str, *, expires, actor: ActorType, note: str, provider_filter: bool) -> ThreatIndicator:
    with context.sessions() as session:
        row = session.scalar(select(ThreatIndicator).where(ThreatIndicator.user_id == user_id, ThreatIndicator.indicator_type == kind.value, ThreatIndicator.indicator_value == value))
        if row is None:
            row = ThreatIndicator(id=new_id(), user_id=user_id, indicator_type=kind.value, indicator_value=value, reputation="malicious", evidence_source="person" if actor is not ActorType.SYSTEM else "automatic", confidence=1.0, provider_filters={})
            session.add(row)
        row.status, row.expires_at, row.note, row.last_seen = IndicatorStatus.BLOCKED.value, expires, note[:500], utcnow()
        # Who blocked it decides whether "HANNAH was wrong" may end it.
        row.evidence_source = "person" if actor is not ActorType.SYSTEM else "automatic"
        audit.record(session, user_id=user_id, actor=actor, action="indicator.blocked", target_type="threat_indicator", target_id=row.id, detail={"type": kind.value, "value": value, "expires_at": expires.isoformat() if expires else None})
        session.commit()
        indicator_id, filters = row.id, dict(row.provider_filters or {})
        accounts = session.scalars(select(EmailAccount).where(EmailAccount.user_id == user_id, EmailAccount.connection_status == ConnectionStatus.CONNECTED.value)).all()
    criterion = blocklist.filter_criterion(kind, value)
    if provider_filter and criterion:
        for account in accounts:
            if not can(account, "filter") or account.id in filters:
                continue
            try:
                filters[account.id] = _mailbox(context, account).add_filter(criterion)
            except ProviderError as error:
                log.warning("filter not created", extra={"fields": {"account_id": account.id, "reason": str(error)}})
        with context.sessions() as session:
            session.execute(update(ThreatIndicator).where(ThreatIndicator.id == indicator_id).values(provider_filters=filters))
            session.commit()
    with context.sessions() as session:
        return session.get(ThreatIndicator, indicator_id)


def block(context: Context, person: Identity, kind: IndicatorType, value: str, *, days: int | None, provider_filter: bool, note: str = "") -> ThreatIndicator:
    value = blocklist.normalize(kind, value)
    longest = blocklist.LONGEST.get(kind)
    if longest is not None and (days is None or timedelta(days=days) > longest):
        raise ServiceError(422, f"A sending server's address can be blocked for at most {longest.days} days: mail servers are shared and change hands.", "too-long")
    with context.sessions() as session:
        settings.ensure_user(session, person)
        session.commit()
    return _block(context, person.user_id, kind, value, expires=utcnow() + timedelta(days=days) if days else None, actor=audit.actor_of(person), note=note or "Blocked by you.", provider_filter=provider_filter)


def unblock(context: Context, person: Identity, indicator_id: str) -> ThreatIndicator:
    with context.sessions() as session:
        row = session.scalar(select(ThreatIndicator).where(ThreatIndicator.id == indicator_id, ThreatIndicator.user_id == person.user_id))
        if row is None:
            raise ServiceError(404, "That block doesn't exist.", "not-found")
        filters = dict(row.provider_filters or {})
        accounts = {account.id: account for account in session.scalars(select(EmailAccount).where(EmailAccount.id.in_(list(filters))))}
    left = {}
    for account_id, filter_id in filters.items():
        account = accounts.get(account_id)
        if account is None:
            continue
        try:
            _mailbox(context, account).remove_filter(filter_id)
        except ProviderError:
            left[account_id] = filter_id
    with context.sessions() as session:
        session.execute(update(ThreatIndicator).where(ThreatIndicator.id == indicator_id).values(status=IndicatorStatus.REMOVED.value, provider_filters=left))
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="indicator.unblocked", target_type="threat_indicator", target_id=indicator_id, result="ok" if not left else "partial", detail={"filters_left": len(left)})
        session.commit()
        return session.get(ThreatIndicator, indicator_id)


# ---------- what a person does with quarantine ----------
def _own_quarantine(session: Session, person: Identity, quarantine_id: str) -> tuple[QuarantinedEmail, Email, EmailAccount]:
    row = session.execute(select(QuarantinedEmail, Email, EmailAccount).join(Email, QuarantinedEmail.email_id == Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id)
                          .where(QuarantinedEmail.id == quarantine_id, EmailAccount.user_id == person.user_id)).one_or_none()
    if row is None:
        raise ServiceError(404, "That quarantined email doesn't exist.", "not-found")
    return row


def release(context: Context, person: Identity, quarantine_id: str, *, not_a_threat: bool) -> QuarantinedEmail:
    with context.sessions() as session:
        row, email, account = _own_quarantine(session, person, quarantine_id)
        if row.quarantine_status != QuarantineStatus.QUARANTINED.value:
            raise ServiceError(409, f"This email is {row.quarantine_status}, so there is nothing to release.", "not-quarantined")
        action = _action(session, email.id, ActionType.RELEASE, "Released by you." + (" You said it isn't a threat." if not_a_threat else ""), None)
        session.commit()
        action_id = action.id
    mailbox = _mailbox(context, account)
    try:
        mailbox.restore(email.provider_message_id, row.provider_reference)
        restored = mailbox.is_restored(email.provider_message_id, row.provider_reference)
    except NotFound:
        restored = False
    except ProviderError as error:
        _finish(context, action_id, ActionStatus.FAILED, f"Not released: {error}")
        raise ServiceError(502, "The provider couldn't be reached, so the email is still in quarantine. Try again.", "provider-failed") from None
    if not restored:
        _finish(context, action_id, ActionStatus.UNVERIFIED, "The provider accepted the change, but the email isn't shown back in place. Check the HANNAH Quarantine label or folder.")
    with context.sessions() as session:
        session.execute(update(QuarantinedEmail).where(QuarantinedEmail.id == quarantine_id).values(quarantine_status=QuarantineStatus.RELEASED.value, released_at=utcnow(), released_by=person.user_id))
        if restored:
            session.execute(update(SecurityAction).where(SecurityAction.id == action_id).values(action_status=ActionStatus.COMPLETED.value, completed_at=utcnow()))
        session.execute(update(SecurityAlert).where(SecurityAlert.email_id == email.id, SecurityAlert.acknowledged_at.is_(None)).values(acknowledged_at=utcnow()))
        if not_a_threat:
            _action(session, email.id, ActionType.REPORT, "You said this email isn't a threat.", None, ActionStatus.COMPLETED)
            _trust(session, account.user_id, email.sender_email)
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="email.released", target_type="email", target_id=email.id, result="ok" if restored else "unverified", detail={"quarantine_id": quarantine_id, "not_a_threat": not_a_threat})
        session.commit()
    if not_a_threat:
        _end_auto_block(context, person, email.sender_email)
    with context.sessions() as session:
        return session.get(QuarantinedEmail, quarantine_id)


def _trust(session: Session, user_id: str, sender: str) -> None:
    row = session.scalar(select(SenderReputation).where(SenderReputation.user_id == user_id, SenderReputation.sender_email == sender))
    if row is not None:
        # The person's word replaces the history; it doesn't make a sender immune to evidence.
        row.reputation_score, row.trust_status = max(row.reputation_score, 0.0), TrustStatus.TRUSTED.value


def _end_auto_block(context: Context, person: Identity, sender: str) -> None:
    with context.sessions() as session:
        found = session.scalar(select(ThreatIndicator.id).where(ThreatIndicator.user_id == person.user_id, ThreatIndicator.indicator_type == IndicatorType.SENDER_EMAIL.value, ThreatIndicator.indicator_value == sender, ThreatIndicator.status == IndicatorStatus.BLOCKED.value, ThreatIndicator.evidence_source == "automatic"))
    if found:
        unblock(context, person, found)


def report(context: Context, person: Identity, quarantine_id: str) -> dict[str, object]:
    """The person confirms it is a threat: recorded, and its sender blocked where that is safe."""
    with context.sessions() as session:
        _row, email, account = _own_quarantine(session, person, quarantine_id)
        _action(session, email.id, ActionType.REPORT, "You confirmed this email is a threat.", None, ActionStatus.COMPLETED)
        reputation = session.scalar(select(SenderReputation).where(SenderReputation.user_id == account.user_id, SenderReputation.sender_email == email.sender_email))
        if reputation is not None:
            reputation.reputation_score, reputation.trust_status = -1.0, TrustStatus.BLOCKED.value
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="email.reported", target_type="email", target_id=email.id, detail={"quarantine_id": quarantine_id})
        session.commit()
    try:
        indicator = block(context, person, IndicatorType.SENDER_EMAIL, email.sender_email, days=None, provider_filter=True, note="You reported an email from this sender.")
    except ServiceError as refused:
        return {"reported": True, "sender_blocked": False, "note": refused.message}
    return {"reported": True, "sender_blocked": True, "indicator_id": indicator.id}


def to_bin(context: Context, person: Identity, quarantine_id: str) -> QuarantinedEmail:
    """Moves it to the mailbox's bin, where the provider keeps it for a while. Never a permanent delete."""
    with context.sessions() as session:
        row, email, account = _own_quarantine(session, person, quarantine_id)
        if row.quarantine_status not in {QuarantineStatus.QUARANTINED.value, QuarantineStatus.FAILED.value}:
            raise ServiceError(409, f"This email is {row.quarantine_status}.", "not-quarantined")
    try:
        _mailbox(context, account).to_bin(email.provider_message_id)
    except NotFound:
        pass
    except ProviderError:
        raise ServiceError(502, "The provider couldn't be reached. Try again.", "provider-failed") from None
    with context.sessions() as session:
        session.execute(update(QuarantinedEmail).where(QuarantinedEmail.id == quarantine_id).values(quarantine_status=QuarantineStatus.DELETED.value))
        _action(session, email.id, ActionType.DELETE, "Moved to the mailbox's bin by you.", None, ActionStatus.COMPLETED)
        audit.record(session, user_id=person.user_id, actor=audit.actor_of(person), action="email.binned", target_type="email", target_id=email.id, detail={"quarantine_id": quarantine_id})
        session.commit()
        return session.get(QuarantinedEmail, quarantine_id)


def quarantine_by_person(context: Context, person: Identity, email_id: str) -> QuarantinedEmail:
    with context.sessions() as session:
        owned = session.scalar(select(Email.id).join(EmailAccount, Email.email_account_id == EmailAccount.id).where(Email.id == email_id, EmailAccount.user_id == person.user_id))
    if owned is None:
        raise ServiceError(404, "That email doesn't exist.", "not-found")
    try:
        quarantine(context, email_id, reason="Quarantined by you.", analysis_id=None, actor=audit.actor_of(person), user_id=person.user_id)
    except ProviderError:
        raise ServiceError(502, "The provider couldn't be reached. Try again.", "provider-failed") from None
    with context.sessions() as session:
        row = session.scalar(select(QuarantinedEmail).where(QuarantinedEmail.email_id == email_id).order_by(QuarantinedEmail.quarantine_timestamp.desc()).limit(1))
    if row is None:
        raise ServiceError(409, "HANNAH may only read this mailbox. Turn on protection to let it quarantine.", "permission-missing")
    return row
