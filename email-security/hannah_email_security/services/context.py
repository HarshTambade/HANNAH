"""What the API and the worker share."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from ..config import Config
from ..domain.enums import Provider
from ..intel.enrich import Intel
from ..interfaces.ports import EmailClassifier, MailProvider
from ..providers.gmail import GmailClient
from ..providers.http import ProviderHttp
from ..providers.outlook import OutlookClient
from ..security.vault import Vault


@dataclass(frozen=True)
class Context:
    config: Config
    sessions: sessionmaker[Session]
    vault: Vault
    http: ProviderHttp
    classifier: EmailClassifier | None = None
    intel: Intel | None = None

    def mailbox(self, account_id: str, provider: str) -> MailProvider:
        from .tokens import TokenSource

        client = GmailClient if Provider(provider) is Provider.GMAIL else OutlookClient
        return client(self.http, TokenSource(self, account_id).get)
