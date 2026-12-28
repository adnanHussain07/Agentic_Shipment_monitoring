"""A tiny OAuth issuer for development, and the check every HTTP request has to pass."""

import base64
import binascii
import ctypes
import hmac
import os
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Final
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
from pydantic import SecretStr, TypeAdapter
from shipdesk_core.settings import Settings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from app.mcp_server.roles import ROLE_SCOPES, SCOPES, Role

# note: one fixed algorithm. taking it from the token would let a caller choose "none"
ALGORITHM: Final = "ES256"
TOKEN_TYPE: Final = "at+jwt"  # noqa: S105
TOKEN_SECONDS: Final = 600
_KEY_FILE: Final = "signing_key.pem"
_CLIENTS_FILE: Final = "clients.json"
_CLIENTS: Final = TypeAdapter(dict[Role, str])
_NOT_PRIVATE: Final = (
    "Could not make the key files in {folder} private to your account, so none were created. "
    "Set MCP_AUTH_DIR to a folder on a drive that supports file permissions."
)


class AuthNotSetUp(RuntimeError):
    pass


def _is_private(path: Path) -> bool:
    """Sets the permissions and reads them back, some drives accept a change and ignore it."""
    if sys.platform != "win32":
        path.chmod(0o600)
        return not stat.S_IMODE(path.stat().st_mode) & 0o077

    whoami = Path(os.environ["SYSTEMROOT"]) / "System32" / "whoami.exe"
    # note: the sid, because a name can be ambiguous
    user = subprocess.run(  # noqa: S603
        [str(whoami), "/user", "/fo", "csv", "/nh"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout
    sid = user.strip().rsplit(",", 1)[1].strip('"')

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    dacl, protected = 0x4, 0x80000000
    # note: the whole list at once. icacls keeps entries that the folder passed on unmarked
    wanted, found = ctypes.c_void_p(), ctypes.create_string_buffer(65536)
    text, size = ctypes.c_wchar_p(), wintypes.DWORD()
    done = (
        security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            f"D:P(A;;FA;;;{sid})", 1, ctypes.byref(wanted), None
        )
        and security.SetFileSecurityW(str(path), wintypes.DWORD(dacl | protected), wanted)
        and security.GetFileSecurityW(str(path), dacl, found, len(found), ctypes.byref(size))
        and security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            found, 1, dacl, ctypes.byref(text), None
        )
    )
    if not done:
        raise ctypes.WinError(ctypes.get_last_error())
    # note: P means nothing is inherited, and one bracket is one entry
    now = text.value or ""
    return now.startswith("D:P") and now.count("(") == 1


def restrict_to_owner(path: Path) -> None:
    """Whoever reads these files can sign any token, so no other account may."""
    try:
        private = _is_private(path)
    except (OSError, subprocess.SubprocessError, LookupError) as exc:
        raise AuthNotSetUp(_NOT_PRIVATE.format(folder=path.parent)) from exc
    if not private:
        raise AuthNotSetUp(_NOT_PRIVATE.format(folder=path.parent))


def _create_once(path: Path, content: bytes) -> None:
    """Two servers may start at once, so the first file wins and is never half written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # note: on windows mkstemp's file inherits the access of its folder, so restrict it ourselves.
    # before the secret goes in, and the hardlink below keeps the permissions
    handle, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as f:
            restrict_to_owner(Path(name))
            f.write(content)
        Path(path).hardlink_to(name)
    except FileExistsError:
        pass
    finally:
        Path(name).unlink()


def load_or_create_key(folder: Path) -> ec.EllipticCurvePrivateKey:
    path = folder / _KEY_FILE
    if not path.exists():
        new = ec.generate_private_key(ec.SECP256R1())
        _create_once(path, new.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key = load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise AuthNotSetUp(f"{_KEY_FILE} is not an elliptic curve key")
    return key


def load_or_create_clients(folder: Path) -> dict[Role, str]:
    path = folder / _CLIENTS_FILE
    if not path.exists():
        _create_once(
            path, _CLIENTS.dump_json({role: secrets.token_urlsafe(32) for role in ROLE_SCOPES})
        )
    return _CLIENTS.validate_json(path.read_bytes())


def client_secret(settings: Settings, role: Role) -> SecretStr:
    """For our own clients. Only the server creates secrets."""
    path = settings.mcp_auth_dir / _CLIENTS_FILE
    if not path.exists():
        raise AuthNotSetUp("no client secrets yet, start the HTTP server first")
    return SecretStr(_CLIENTS.validate_json(path.read_bytes())[role])


@dataclass(frozen=True)
class Issuer:
    key: ec.EllipticCurvePrivateKey
    url: str
    resource: str
    seconds: int = TOKEN_SECONDS

    def token(self, role: Role, scopes: frozenset[str] | None = None) -> str:
        now = int(time.time())
        claims = {
            "iss": self.url,
            "aud": self.resource,
            "sub": role,
            "client_id": role,
            "scope": " ".join(sorted(ROLE_SCOPES[role] if scopes is None else scopes)),
            "iat": now,
            "exp": now + self.seconds,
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

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            if jwt.get_unverified_header(token).get("typ") != TOKEN_TYPE:
                return None
            claims = jwt.decode(
                token,
                self._key,
                algorithms=[ALGORITHM],
                issuer=self._issuer,
                audience=self._resource,
                options={"require": ["iss", "aud", "sub", "client_id", "scope", "iat", "exp"]},
            )
        except jwt.InvalidTokenError:
            return None
        return AccessToken(
            token=token,
            client_id=str(claims["client_id"]),
            scopes=str(claims["scope"]).split(),
            expires_at=int(claims["exp"]),
            resource=self._resource,
            subject=str(claims["sub"]),
            claims={"iss": claims["iss"]},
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
        # note: the sdk's client asks for every scope we list, so grant the part it may have
        asked = form.get("scope", "").split()
        scopes = ROLE_SCOPES[role].intersection(asked) if asked else ROLE_SCOPES[role]
        if not scopes:
            return _token_error("invalid_scope")
        return JSONResponse(
            {
                "access_token": issuer.token(role, scopes),
                "token_type": "Bearer",
                "expires_in": issuer.seconds,
                "scope": " ".join(sorted(scopes)),
            },
            headers={"Cache-Control": "no-store"},
        )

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
