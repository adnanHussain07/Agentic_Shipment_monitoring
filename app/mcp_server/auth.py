"""A tiny OAuth issuer for development, and the check every HTTP request has to pass."""

import base64
import binascii
import hmac
import os
import secrets
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final
from urllib.parse import unquote_plus

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    load_pem_private_key,
)
from mcp.server.auth.provider import AccessToken
from pydantic import SecretStr, TypeAdapter, ValidationError
from shipdesk_core.settings import Settings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.mcp_server.roles import ROLE_SCOPES, SCOPES, ActionGrant, Caller, Role
from app.security.private_files import NotPrivate, check_private, make_private

# note: one fixed algorithm. taking it from the token would let a caller choose "none"
ALGORITHM: Final = "ES256"
TOKEN_TYPE: Final = "at+jwt"  # noqa: S105
TOKEN_SECONDS: Final = 600
ACTION_TOKEN_SECONDS: Final = 60
_KEY_FILE: Final = "signing_key.pem"
_CLIENTS_FILE: Final = "clients.json"
_CLIENTS: Final = TypeAdapter(dict[Role, str])
_NOT_PRIVATE: Final = (
    "Could not make the key files in {folder} private to your account, so none were created. "
    "Set MCP_AUTH_DIR to a folder on a drive that supports file permissions."
)
_CHANGED: Final = (
    "Another account could have read or changed {file}, so it is not used. Stop the server, delete "
    "the files in {folder} and start it again. It makes new ones."
)


class AuthNotSetUp(RuntimeError):
    pass


def _open_folder(folder: Path) -> None:
    """Whoever can write here can swap the files, however private the files are."""
    folder.mkdir(parents=True, exist_ok=True)
    try:
        make_private(folder)
    except NotPrivate as exc:
        raise AuthNotSetUp(_NOT_PRIVATE.format(folder=folder)) from exc


def _read(path: Path) -> bytes:
    _open_folder(path.parent)
    try:
        check_private(path)
    except NotPrivate as exc:
        raise AuthNotSetUp(_CHANGED.format(file=path.name, folder=path.parent)) from exc
    return path.read_bytes()


def _create_once(path: Path, content: bytes) -> None:
    """Two servers may start at once, so the first file wins and is never half written."""
    _open_folder(path.parent)
    # note: restricted before the secret goes in, and the hardlink below keeps the permissions
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as f:
            make_private(Path(name))
            f.write(content)
        Path(path).hardlink_to(name)
    except FileExistsError:
        pass
    except NotPrivate as exc:
        raise AuthNotSetUp(_NOT_PRIVATE.format(folder=path.parent)) from exc
    finally:
        Path(name).unlink()


def load_or_create_key(folder: Path) -> ec.EllipticCurvePrivateKey:
    path = folder / _KEY_FILE
    if not path.exists():
        new = ec.generate_private_key(ec.SECP256R1())
        _create_once(path, new.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key = load_pem_private_key(_read(path), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise AuthNotSetUp(f"{_KEY_FILE} is not an elliptic curve key")
    return key


def load_or_create_clients(folder: Path) -> dict[Role, str]:
    path = folder / _CLIENTS_FILE
    if not path.exists():
        _create_once(
            path, _CLIENTS.dump_json({role: secrets.token_urlsafe(32) for role in ROLE_SCOPES})
        )
    return _CLIENTS.validate_json(_read(path))


def client_secret(settings: Settings, role: Role) -> SecretStr:
    """For our own clients. Only the server creates secrets."""
    path = settings.mcp_auth_dir / _CLIENTS_FILE
    if not path.exists():
        raise AuthNotSetUp("no client secrets yet, start the HTTP server first")
    return SecretStr(_CLIENTS.validate_json(_read(path))[role])


@dataclass(frozen=True)
class Issuer:
    key: ec.EllipticCurvePrivateKey
    url: str
    resource: str
    seconds: int = TOKEN_SECONDS

    def token(self, role: Role, scopes: frozenset[str] | None = None) -> str:
        return self._sign(role, ROLE_SCOPES[role] if scopes is None else scopes, self.seconds)

    def action_token(self, grant: ActionGrant) -> str:
        """For one message of one run. The server also checks that it is used only once."""
        scopes = frozenset({"notify:write"})
        return self._sign("executor", scopes, ACTION_TOKEN_SECONDS, grant.model_dump())

    def _sign(
        self, role: Role, scopes: frozenset[str], seconds: int, more: dict[str, str] | None = None
    ) -> str:
        now = int(time.time())
        claims = (more or {}) | {
            "iss": self.url,
            "aud": self.resource,
            "sub": role,
            "client_id": role,
            "scope": " ".join(sorted(scopes)),
            "iat": now,
            "exp": now + seconds,
            "jti": uuid.uuid4().hex,
        }
        return jwt.encode(claims, self.key, algorithm=ALGORITHM, headers={"typ": TOKEN_TYPE})


def open_issuer(settings: Settings) -> Issuer:
    return Issuer(
        key=load_or_create_key(settings.mcp_auth_dir),
        url=settings.mcp_auth_issuer,
        resource=settings.mcp_http_url,
    )


class JwtVerifier:
    """Only needs the public key, so the issuer could move to another process."""

    def __init__(self, key: ec.EllipticCurvePublicKey, issuer: str, resource: str) -> None:
        self._key = key
        self._issuer = issuer
        self._resource = resource

    def claims(self, token: str) -> dict[str, Any] | None:
        try:
            if jwt.get_unverified_header(token).get("typ") != TOKEN_TYPE:
                return None
            claims: dict[str, Any] = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                issuer=self._issuer,
                audience=self._resource,
                options={
                    "require": ["iss", "aud", "sub", "client_id", "scope", "iat", "exp", "jti"]
                },
            )
        except jwt.InvalidTokenError:
            return None
        return claims

    async def verify_token(self, token: str) -> AccessToken | None:
        claims = self.claims(token)
        if claims is None:
            return None
        return AccessToken(
            token=token,
            client_id=str(claims["client_id"]),
            scopes=str(claims["scope"]).split(),
            expires_at=int(claims["exp"]),
            resource=self._resource,
            subject=str(claims["sub"]),
            claims=claims,
        )


def caller_of(claims: dict[str, Any] | None) -> Caller:
    """What a checked token allows. No token means nothing, never everything."""
    if claims is None:
        return Caller(frozenset())
    asked = str(claims["scope"]).split()
    try:
        grant = ActionGrant.model_validate(
            {field: claims[field] for field in ActionGrant.model_fields if field in claims}
        )
    except ValidationError:
        grant = None
    return Caller(
        scopes=frozenset(s for s in SCOPES if s in asked),
        grant=grant,
        token_id=str(claims["jti"]),
        expires_at=int(claims["exp"]),
    )


def _basic_auth(header: str) -> tuple[str, str]:
    try:
        text = base64.b64decode(header[6:], validate=True).decode()
    except (binascii.Error, UnicodeDecodeError):
        return "", ""
    name, _, secret = text.partition(":")
    return unquote_plus(name), unquote_plus(secret)


def _token_error(error: str, status: int = 400) -> Response:
    headers = {"Cache-Control": "no-store"}
    if status == 401:
        headers["WWW-Authenticate"] = "Basic"
    return JSONResponse({"error": error}, status, headers)


def _token_answer(token: str, seconds: int, scopes: frozenset[str]) -> Response:
    return JSONResponse(
        {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": seconds,
            "scope": " ".join(sorted(scopes)),
        },
        headers={"Cache-Control": "no-store"},
    )


def issuer_routes(issuer: Issuer, clients: dict[Role, str]) -> list[Route]:
    async def token(request: Request) -> Response:
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            name, secret = _basic_auth(header)
        else:
            name, secret = form.get("client_id", ""), form.get("client_secret", "")
        role = next((r for r in clients if r == name), None)
        # note: compare something for an unknown client too, so the time tells nothing
        expected = clients[role] if role else secrets.token_urlsafe(32)
        if not hmac.compare_digest(secret.encode(), expected.encode()) or role is None:
            return _token_error("invalid_client", 401)
        if form.get("grant_type") != "client_credentials":
            return _token_error("unsupported_grant_type")
        if form.get("resource", issuer.resource) != issuer.resource:
            return _token_error("invalid_target")
        fields = {name: form[name] for name in ActionGrant.model_fields if name in form}
        if role == "executor" and fields:
            try:
                granted = issuer.action_token(ActionGrant.model_validate(fields))
            except ValidationError:
                return _token_error("invalid_request")
            return _token_answer(granted, ACTION_TOKEN_SECONDS, frozenset({"notify:write"}))
        # note: the sdk's client asks for every scope we list, so grant the part it may have
        asked = form.get("scope", "").split()
        scopes = ROLE_SCOPES[role].intersection(asked) if asked else ROLE_SCOPES[role]
        if not scopes:
            return _token_error("invalid_scope")
        return _token_answer(issuer.token(role, scopes), issuer.seconds, scopes)

    async def metadata(_: Request) -> Response:
        return JSONResponse(
            {
                "issuer": issuer.url,
                "token_endpoint": f"{issuer.url}/token",
                # note: the sdk's client insists on this field. there is no browser login here
                "authorization_endpoint": f"{issuer.url}/authorize",
                "response_types_supported": [],
                "grant_types_supported": ["client_credentials"],
                "token_endpoint_auth_methods_supported": [
                    "client_secret_basic",
                    "client_secret_post",
                ],
                "scopes_supported": list(SCOPES),
            }
        )

    return [
        Route("/token", token, methods=["POST"]),
        Route("/.well-known/oauth-authorization-server", metadata, methods=["GET"]),
    ]
