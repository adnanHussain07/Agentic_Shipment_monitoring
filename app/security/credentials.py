"""Where the executor gets its token: one per message, short-lived. Stands in for a Vault."""

from typing import Final, Protocol

import httpx2
from pydantic import SecretStr
from shipdesk_core.settings import Settings

from app.mcp_server.auth import client_secret, open_issuer
from app.mcp_server.roles import ActionGrant

TIMEOUT_SECONDS: Final = 10.0


class CredentialProvider(Protocol):
    def action_token(self, grant: ActionGrant) -> SecretStr: ...


class LocalIssuer:
    """For stdio. Server and client are the same account, so this process signs the token."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def action_token(self, grant: ActionGrant) -> SecretStr:
        return SecretStr(open_issuer(self._settings).action_token(grant))


class IssuerClient:
    """For HTTP. The executor logs in with its secret, which can do nothing but ask for a token."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def action_token(self, grant: ActionGrant) -> SecretStr:
        secret = client_secret(self._settings, "executor").get_secret_value()
        answer = httpx2.post(
            f"{self._settings.mcp_auth_issuer}/token",
            auth=("executor", secret),
            data={"grant_type": "client_credentials", **grant.model_dump()},
            timeout=TIMEOUT_SECONDS,
        )
        answer.raise_for_status()
        return SecretStr(answer.json()["access_token"])


def credential_provider(settings: Settings) -> CredentialProvider:
    return IssuerClient(settings) if settings.mcp_transport == "http" else LocalIssuer(settings)
