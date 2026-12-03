"""Builds the threat intelligence the configuration asks for."""
from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from ..config import Config
from ..providers.http import ProviderHttp
from .enrich import Intel
from .reputation import Pace, Reputations
from .scanners import ClamAV, load_yara
from .shortlinks import ShortLinks
from .sources import HOSTS, AbuseIpDb, SafeBrowsing, UrlHaus, VirusTotal


def build(config: Config, sessions: sessionmaker[Session], http: ProviderHttp | None = None) -> Intel:
    http = http or ProviderHttp(hosts=HOSTS)
    sources = []
    for source, key, per_minute in (
        (VirusTotal, config.virustotal_api_key, config.virustotal_requests_per_minute), (UrlHaus, config.urlhaus_auth_key, 60),
        (AbuseIpDb, config.abuseipdb_api_key, 30), (SafeBrowsing, config.safe_browsing_api_key, 120),
    ):
        if key.get_secret_value():
            sources.append((source(http, key.get_secret_value()), Pace(per_minute)))
    return Intel(
        reputations=Reputations(sessions, sources), clamav=ClamAV(config.clamav_address) if config.clamav_address else None, yara=load_yara(config.yara_rules_dir),
        short_links=ShortLinks(), max_attachment_bytes=config.max_attachment_mb * 1024 * 1024,
    )
