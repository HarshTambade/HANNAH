"""Sign-in with Google and Microsoft: authorization code with PKCE, read-only permissions."""
from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from urllib.parse import urlencode

from ..config import Config
from ..domain.enums import Provider
from .http import ProviderError, ProviderHttp

GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"
_SCOPES = {
    Provider.GMAIL: ("openid", "email", GMAIL_READ),
    Provider.OUTLOOK: ("openid", "offline_access", "User.Read", "Mail.Read"),
}
# Asked for only when the person turns them on: moving and labelling messages, and the provider's own filters.
PROTECTION = {Provider.GMAIL: ("https://www.googleapis.com/auth/gmail.modify",), Provider.OUTLOOK: ("Mail.ReadWrite",)}
FILTERS = {Provider.GMAIL: ("https://www.googleapis.com/auth/gmail.settings.basic",), Provider.OUTLOOK: ("MailboxSettings.ReadWrite",)}


def scopes(provider: Provider, *, protection: bool = False, filters: bool = False) -> tuple[str, ...]:
    return _SCOPES[provider] + (PROTECTION[provider] if protection or filters else ()) + (FILTERS[provider] if filters else ())


@dataclass(frozen=True)
class Tokens:
    access: str
    refresh: str | None
    expires_in: int
    scopes: str


@dataclass(frozen=True)
class MailboxOwner:
    account_id: str
    email: str


def redirect_uri(config: Config, provider: Provider) -> str:
    return f"{config.public_url}/api/v1/oauth/{provider.value}/callback"


def configured(config: Config, provider: Provider) -> bool:
    return all(config.oauth_client(provider)) and bool(config.public_url)


def challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def authorize_url(config: Config, provider: Provider, *, state: str, verifier: str, protection: bool = False, filters: bool = False) -> str:
    params = {
        "client_id": config.oauth_client(provider)[0], "redirect_uri": redirect_uri(config, provider), "response_type": "code",
        "scope": " ".join(scopes(provider, protection=protection, filters=filters)), "state": state, "code_challenge": challenge(verifier), "code_challenge_method": "S256",
    }
    if provider is Provider.GMAIL:
        # Google gives a refresh token only for offline access with consent. Earlier, wider grants are left out.
        return "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode({**params, "access_type": "offline", "prompt": "consent", "include_granted_scopes": "false"})
    return f"https://login.microsoftonline.com/{config.microsoft_tenant}/oauth2/v2.0/authorize?" + urlencode({**params, "prompt": "select_account", "response_mode": "query"})


def _token_url(config: Config, provider: Provider) -> str:
    return "https://oauth2.googleapis.com/token" if provider is Provider.GMAIL else f"https://login.microsoftonline.com/{config.microsoft_tenant}/oauth2/v2.0/token"


def _tokens(body: dict) -> Tokens:
    access = body.get("access_token")
    if not isinstance(access, str) or not access:
        raise ProviderError("The provider gave no access token.")
    try:
        expires = max(60, min(86_400, int(body.get("expires_in", 3600))))
    except (TypeError, ValueError):
        expires = 3600
    refresh = body.get("refresh_token")
    return Tokens(access, refresh if isinstance(refresh, str) and refresh else None, expires, str(body.get("scope", ""))[:2000])


def exchange(http: ProviderHttp, config: Config, provider: Provider, *, code: str, verifier: str) -> Tokens:
    client_id, secret = config.oauth_client(provider)
    return _tokens(http.request("POST", _token_url(config, provider), form={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri(config, provider), "client_id": client_id, "client_secret": secret, "code_verifier": verifier}))


def refresh(http: ProviderHttp, config: Config, provider: Provider, refresh_token: str) -> Tokens:
    client_id, secret = config.oauth_client(provider)
    return _tokens(http.request("POST", _token_url(config, provider), form={"grant_type": "refresh_token", "refresh_token": refresh_token, "client_id": client_id, "client_secret": secret}))


def missing_permission(provider: Provider, scopes: str) -> bool:
    """People can untick a permission on the consent screen."""
    granted = {item.rsplit("/", 1)[-1].lower() for item in scopes.split()}
    reading = {"gmail.readonly", "gmail.modify"} if provider is Provider.GMAIL else {"mail.read", "mail.readwrite"}
    return not granted & reading


def owner(http: ProviderHttp, provider: Provider, access_token: str) -> MailboxOwner:
    if provider is Provider.GMAIL:
        body = http.request("GET", "https://openidconnect.googleapis.com/v1/userinfo", token=access_token)
        account_id, email = body.get("sub"), body.get("email")
    else:
        body = http.request("GET", "https://graph.microsoft.com/v1.0/me", token=access_token, params={"$select": "id,mail,userPrincipalName"})
        account_id, email = body.get("id"), body.get("mail") or body.get("userPrincipalName")
    if not isinstance(account_id, str) or not account_id or not isinstance(email, str) or "@" not in email:
        raise ProviderError("The provider didn't say whose mailbox this is.")
    return MailboxOwner(account_id[:255], email[:320].lower())


def revoke(http: ProviderHttp, provider: Provider, refresh_token: str) -> bool:
    """True when the provider itself withdrew access. Microsoft offers apps no way to do that."""
    if provider is not Provider.GMAIL:
        return False
    http.request("POST", "https://oauth2.googleapis.com/revoke", form={"token": refresh_token})
    return True
