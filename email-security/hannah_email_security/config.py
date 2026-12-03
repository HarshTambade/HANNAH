"""Configuration, from environment variables only. Invalid settings stop the service."""
from __future__ import annotations

import ipaddress
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .domain.enums import Provider
from .security.vault import parse_key


def is_loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


class Config(BaseSettings):
    # hide_input_in_errors: a bad key or database URL must never be echoed in a startup error.
    model_config = SettingsConfigDict(env_prefix="EMAIL_SECURITY_", env_file=".env", extra="ignore", hide_input_in_errors=True)

    environment: Literal["development", "test", "production"] = "development"
    database_url: SecretStr = SecretStr("sqlite:///./email-security.db")
    hannah_api_url: str = "http://127.0.0.1:3001"
    allow_insecure_hannah_url: bool = False
    vault_key: SecretStr = SecretStr("")
    vault_previous_keys: SecretStr = SecretStr("")
    allowed_origins: str = ""
    # Addresses of proxies, such as the HANNAH server, whose X-Forwarded-For names the real caller.
    trusted_proxies: str = ""
    # Where people's browsers and the providers reach this service. https, except on this machine.
    public_url: str = ""
    # HANNAH's page that finishes a connection. Without it the callback shows a code to paste.
    connect_return_url: str = ""
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    microsoft_client_id: str = ""
    microsoft_client_secret: SecretStr = SecretStr("")
    microsoft_tenant: str = Field(default="common", pattern=r"^[A-Za-z0-9.-]{1,100}$")
    gmail_pubsub_topic: str = Field(default="", pattern=r"^(projects/[^/\s]+/topics/[^/\s]+)?$")
    gmail_push_audience: str = ""
    gmail_push_service_account: str = ""
    # Empty turns the local model off; the fixed checks go on.
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = Field(default="qwen3.5:9b", pattern=r"^[A-Za-z0-9._/:-]{1,120}$")
    ollama_timeout_seconds: int = Field(default=300, ge=10, le=1800)
    # True only for an Ollama you run yourself, reached over a private network.
    allow_remote_ollama: bool = False
    # Reputation services. Each is used only when its key is set; only indicators are sent.
    virustotal_api_key: SecretStr = SecretStr("")
    virustotal_requests_per_minute: float = Field(default=4, gt=0, le=1000)
    urlhaus_auth_key: SecretStr = SecretStr("")
    abuseipdb_api_key: SecretStr = SecretStr("")
    safe_browsing_api_key: SecretStr = SecretStr("")
    # clamd's address, such as 127.0.0.1:3310. Empty: no ClamAV.
    clamav_address: str = Field(default="", pattern=r"^(|[A-Za-z0-9.-]{1,253}:\d{1,5}|\[[0-9A-Fa-f:]{2,45}\]:\d{1,5})$")
    yara_rules_dir: str = ""
    max_attachment_mb: int = Field(default=25, ge=1, le=150)
    poll_seconds: int = Field(default=120, ge=30, le=3600)
    initial_lookback_days: int = Field(default=1, ge=0, le=30)
    automation_disabled: bool = False
    rate_limit_per_minute: int = Field(default=120, ge=1, le=10_000)
    max_body_bytes: int = Field(default=256 * 1024, ge=1024, le=10 * 1024 * 1024)
    identity_cache_seconds: int = Field(default=15, ge=0, le=60)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @property
    def origins(self) -> frozenset[str]:
        return frozenset(item.strip().rstrip("/") for item in self.allowed_origins.split(",") if item.strip())

    @property
    def proxies(self) -> frozenset[str]:
        return frozenset(item.strip() for item in self.trusted_proxies.split(",") if item.strip())

    @property
    def previous_keys(self) -> list[str]:
        return [item.strip() for item in self.vault_previous_keys.get_secret_value().split(",") if item.strip()]

    def oauth_client(self, provider: Provider) -> tuple[str, str]:
        if provider is Provider.GMAIL:
            return self.google_client_id, self.google_client_secret.get_secret_value()
        return self.microsoft_client_id, self.microsoft_client_secret.get_secret_value()

    @property
    def gmail_push(self) -> bool:
        return bool(self.gmail_pubsub_topic and self.gmail_push_audience and self.gmail_push_service_account)

    @property
    def outlook_push(self) -> bool:
        return self.public_url.startswith("https://")

    @model_validator(mode="after")
    def _check(self) -> Config:
        url = urlsplit(self.hannah_api_url)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("EMAIL_SECURITY_HANNAH_API_URL must be a plain http(s) address.")
        # People's session tokens are sent to this address.
        if url.scheme == "http" and not is_loopback(url.hostname) and not self.allow_insecure_hannah_url:
            raise ValueError("EMAIL_SECURITY_HANNAH_API_URL must use https unless it is this machine.")
        for name, value in (("PUBLIC_URL", self.public_url), ("CONNECT_RETURN_URL", self.connect_return_url)):
            parts = urlsplit(value)
            secure = parts.scheme == "https" or (parts.scheme == "http" and is_loopback(parts.hostname))
            if value and (not secure or not parts.hostname or parts.username or parts.query or parts.fragment):
                raise ValueError(f"EMAIL_SECURITY_{name} must be a plain https address (http only on this machine).")
        if self.ollama_url:
            model_url = urlsplit(self.ollama_url)
            if model_url.scheme not in {"http", "https"} or not model_url.hostname or model_url.username or model_url.query:
                raise ValueError("EMAIL_SECURITY_OLLAMA_URL must be a plain http(s) address.")
            # Whole emails are sent there.
            if not is_loopback(model_url.hostname) and not self.allow_remote_ollama:
                raise ValueError("EMAIL_SECURITY_OLLAMA_URL must be this machine, unless EMAIL_SECURITY_ALLOW_REMOTE_OLLAMA is true.")
        if self.ollama_model.lower().endswith(("-cloud", ":cloud")):
            raise ValueError("EMAIL_SECURITY_OLLAMA_MODEL must run on your own computer, not in the cloud.")
        self.public_url = self.public_url.rstrip("/")
        if "*" in self.origins:
            raise ValueError("EMAIL_SECURITY_ALLOWED_ORIGINS can't be a wildcard: requests carry a session cookie.")
        for raw in [self.vault_key.get_secret_value(), *self.previous_keys]:
            if raw:
                parse_key(raw)
        if self.environment == "production":
            if not self.vault_key.get_secret_value():
                raise ValueError("EMAIL_SECURITY_VAULT_KEY is required in production.")
            if not self.database_url.get_secret_value().startswith("postgresql"):
                raise ValueError("EMAIL_SECURITY_DATABASE_URL must be PostgreSQL in production.")
        return self


@lru_cache
def get_config() -> Config:
    return Config()
