"""python -m hannah_email_security.worker: polls mailboxes, runs jobs, renews push channels, deletes old data.

Several may run at once.
"""
from __future__ import annotations

import logging
import signal
import threading
import uuid
from dataclasses import replace
from datetime import timedelta

from sqlalchemy import or_, select, update

from .analysis.ollama import OllamaClassifier
from .config import Config, get_config
from .db.models import EmailAccount, Job, MailSubscription, utcnow
from .db.session import make_engine, make_sessions
from .domain.enums import ActorType, ConnectionStatus, JobStatus
from .intel.build import build as build_intel
from .logs import configure_logging, correlation_id
from .providers.http import ProviderError, ProviderHttp, ReauthorizationRequired, Rejected
from .security.vault import Vault
from .services import alerts, analysis, audit, push, queue, response, retention, sync
from .services.context import Context
from .services.tokens import AccountGone

log = logging.getLogger("emailsec.worker")
_TICK_SECONDS = 5
_HEARTBEAT_SECONDS = 20
_PURGE_EVERY = timedelta(hours=1)
PURGE = "purge"


class Worker:
    def __init__(self, context: Context):
        self.context = context
        self._handlers = {
            sync.SYNC: lambda payload: sync.sync_account(context, payload["account_id"]),
            sync.FETCH: lambda payload: sync.fetch_message(context, payload["account_id"], payload["message_id"]),
            push.PUSH: lambda payload: push.ensure_channel(context, payload["account_id"]),
            PURGE: lambda payload: retention.purge(context),
            analysis.ANALYZE: lambda payload: analysis.analyze_email(context, payload["email_id"]),
            response.RESPOND: lambda payload: response.respond(context, payload["analysis_id"]),
            alerts.SUMMARY: lambda payload: alerts.write_summary(context, payload["user_id"], payload["day"]),
        }

    def schedule(self) -> None:
        """Queue what is due. Safe to run in several workers: each job has one key."""
        now = utcnow()
        with self.context.sessions() as session:
            overdue = or_(EmailAccount.last_synced_at.is_(None), EmailAccount.last_synced_at <= now - timedelta(seconds=self.context.config.poll_seconds))
            for account_id in session.scalars(select(EmailAccount.id).where(EmailAccount.connection_status == ConnectionStatus.CONNECTED.value, overdue)).all():
                running = session.scalar(select(Job.id).where(Job.kind == sync.SYNC, Job.idempotency_key.startswith(f"{account_id}:"), Job.status == JobStatus.RUNNING.value).limit(1))
                if running is None:
                    sync.request_sync(session, account_id)
            channels = select(EmailAccount, MailSubscription).outerjoin(MailSubscription, MailSubscription.email_account_id == EmailAccount.id).where(
                EmailAccount.connection_status == ConnectionStatus.CONNECTED.value, or_(MailSubscription.renew_at.is_(None), MailSubscription.renew_at <= now))
            for account, _subscription in session.execute(channels).all():
                if push.enabled(self.context.config, account.provider):
                    queue.enqueue(session, push.PUSH, f"{account.id}:push:{int(now.timestamp() // 300)}", {"account_id": account.id})
            analysis.request_waiting(session)
            alerts.schedule_summaries(session, now)
            queue.enqueue(session, PURGE, f"purge:{int(now.timestamp() // _PURGE_EVERY.total_seconds())}", {})
            session.commit()

    def run_one(self, kinds: list[str] | None = None) -> bool:
        with self.context.sessions() as session:
            job = queue.claim(session, kinds=kinds or list(self._handlers))
            session.commit()
        if job is None:
            return False
        reset = correlation_id.set(uuid.uuid4().hex)
        stop = threading.Event()
        beat = threading.Thread(target=self._heartbeat, args=(job, stop), daemon=True)
        beat.start()
        try:
            self._handlers[job.kind](job.payload)
        except AccountGone:
            self._finish(queue.complete, job)
        except ReauthorizationRequired:
            # Waits for the person; connecting again starts it at once. A sync isn't kept: polling makes a new one.
            self._fail(job, "The mailbox has to be connected again.", permanent=job.kind != sync.FETCH, retry_after=3600)
        except Rejected as error:
            self._fail(job, str(error), permanent=True)
        except ProviderError as error:
            self._fail(job, str(error), retry_after=error.retry_after)
        except Exception as error:
            log.exception("job failed", extra={"fields": {"kind": job.kind, "job_id": job.id, "attempt": job.attempts}})
            self._fail(job, type(error).__name__)
        else:
            self._finish(queue.complete, job)
        finally:
            stop.set()
            beat.join()
            correlation_id.reset(reset)
        return True

    def _finish(self, how, job: queue.ClaimedJob, *args, **options) -> None:
        with self.context.sessions() as session:
            if not how(session, job, *args, **options):
                log.warning("lease lost", extra={"fields": {"kind": job.kind, "job_id": job.id}})
            session.commit()

    def _fail(self, job: queue.ClaimedJob, error: str, *, permanent: bool = False, retry_after: float | None = None) -> None:
        last = permanent or job.attempts >= job.max_attempts
        self._finish(queue.fail, job, error, permanent=permanent, retry_after=retry_after)
        log.warning("job not done", extra={"fields": {"kind": job.kind, "job_id": job.id, "attempt": job.attempts, "final": last, "reason": error}})
        account_id = job.payload.get("account_id")
        if not account_id or job.kind not in {sync.SYNC, sync.FETCH}:
            return
        with self.context.sessions() as session:
            account = session.get(EmailAccount, account_id)
            if account is not None and account.connection_status == ConnectionStatus.CONNECTED.value and job.kind == sync.SYNC:
                session.execute(update(EmailAccount).where(EmailAccount.id == account_id).values(last_error=error[:200]))
            if account is not None and last and job.kind == sync.FETCH:
                # Someone received this and nobody looked at it. That must be visible.
                audit.record(session, user_id=account.user_id, actor=ActorType.SYSTEM, action="email.not_read", target_type="email_account", target_id=account_id, result="failed", detail={"reason": error})
            session.commit()

    def _heartbeat(self, job: queue.ClaimedJob, stop: threading.Event) -> None:
        while not stop.wait(_HEARTBEAT_SECONDS):
            try:
                with self.context.sessions() as session:
                    alive = queue.heartbeat(session, job)
                    session.commit()
                if not alive:
                    return
            except Exception:
                log.warning("heartbeat failed", exc_info=True)

    def run(self, stop: threading.Event) -> None:
        """Two lanes: a model that takes minutes must not hold up finding new mail."""
        reading = [kind for kind in self._handlers if kind != analysis.ANALYZE]
        lane = threading.Thread(target=self._lane, args=(stop, [analysis.ANALYZE], False), daemon=True)
        lane.start()
        self._lane(stop, reading, True)
        # A model call in progress is left; its lease ends and the job runs again.
        lane.join(timeout=20)

    def _lane(self, stop: threading.Event, kinds: list[str], schedules: bool) -> None:
        while not stop.is_set():
            busy = False
            try:
                if schedules:
                    self.schedule()
                # A bounded run, so new work is scheduled between long queues.
                for _ in range(50):
                    if stop.is_set() or not self.run_one(kinds):
                        break
                    busy = True
            except Exception:
                log.exception("worker round failed")
                busy = False
            if not busy:
                stop.wait(_TICK_SECONDS)


def make_context(config: Config, http: ProviderHttp | None = None) -> Context:
    context = Context(config, make_sessions(make_engine(config.database_url.get_secret_value())), Vault(config.vault_key.get_secret_value(), config.previous_keys), http or ProviderHttp(),
                   OllamaClassifier(config.ollama_url, config.ollama_model, timeout=config.ollama_timeout_seconds) if config.ollama_url else None, None)
    # The cache needs the sessions, so the intelligence comes second.
    return replace(context, intel=build_intel(config, context.sessions))


def main() -> None:
    config = get_config()
    configure_logging(config.log_level)
    context = make_context(config)
    if not context.vault.configured:
        raise SystemExit("EMAIL_SECURITY_VAULT_KEY is needed to read mailboxes.")
    stop = threading.Event()
    for name in ("SIGTERM", "SIGINT"):
        signal.signal(getattr(signal, name), lambda *_: stop.set())
    intel = context.intel
    log.info("worker started", extra={"fields": {"model": config.ollama_model if config.ollama_url else None, "reputation": intel.reputations.configured, "clamav": bool(intel.clamav), "yara": bool(intel.yara)}})
    Worker(context).run(stop)
    log.info("worker stopped")


if __name__ == "__main__":
    main()
