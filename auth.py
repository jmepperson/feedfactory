"""Login: a local account, single sign-on through OpenID Connect, and sessions.

The app has one user. Signing in decides who may enter; everyone allowed in sees the same data.

Login data lives in its own file, auth.db, next to the main database. Backups therefore never
contain it, and restoring one cannot bring back an old password or session.

Forgotten password:  docker compose exec feedfactory python auth.py reset-password
"""
import base64
import getpass
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import quote_plus, urlencode, urlsplit

import jwt
import requests
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("FeedFactory")

MIN_PASSWORD_LENGTH = 12
SESSION_COOKIE = "ff_session"
OIDC_COOKIE = "ff_oidc"
OIDC_CALLBACK = "/api/auth/oidc/callback"
OIDC_LOGIN_SECONDS = 600
# Only asymmetric signatures: with HS256 the client secret would double as the signing key.
OIDC_ALGORITHMS = {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}

# Reachable without signing in. Everything else is refused, including routes added later.
PUBLIC_ROUTES = {
    ("GET", "/api/health"),
    ("GET", "/api/auth/status"),
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/oidc/login"),
    ("GET", OIDC_CALLBACK),
    ("GET", "/manifest.json"),
    ("GET", "/sw.js"),
}
PUBLIC_PREFIXES = ("/static/",)


class ConfigError(RuntimeError):
    pass


# --- Configuration ---

def _split(value: str) -> frozenset:
    return frozenset(part.strip() for part in value.split(",") if part.strip())


def _flag(env, name: str, default: bool) -> bool:
    value = env.get(name, "").strip().lower()
    if value in ("", "true", "false"):
        return default if not value else value == "true"
    raise ConfigError(f"{name} must be true or false")


def _is_url(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


@dataclass(frozen=True)
class Config:
    enabled: bool = True
    public_url: str = ""
    session_days: int = 30
    password_login: bool = True
    demo_user: str = ""
    demo_password: str = field(default="", repr=False)
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = field(default="", repr=False)
    oidc_name: str = "single sign-on"
    oidc_scopes: str = "openid email profile"
    oidc_groups_claim: str = "groups"
    oidc_require_verified_email: bool = True
    allowed_subjects: frozenset = frozenset()
    allowed_emails: frozenset = frozenset()
    allowed_groups: frozenset = frozenset()

    @property
    def demo(self) -> bool:
        return bool(self.demo_user)

    @property
    def oidc(self) -> bool:
        return bool(self.oidc_issuer) and not self.demo

    def fingerprint(self, method: str) -> str:
        """Sessions are tied to the settings that allowed them, so a change signs people out."""
        if method == "oidc":
            parts = [self.oidc, self.oidc_issuer, self.oidc_client_id, self.oidc_groups_claim,
                     self.oidc_require_verified_email, sorted(self.allowed_subjects),
                     sorted(self.allowed_emails), sorted(self.allowed_groups)]
        elif method == "demo":
            parts = [self.demo_user, self.demo_password]
        else:
            parts = [self.password_login and not self.demo]
        return hashlib.sha256(json.dumps([method, *parts]).encode()).hexdigest()

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        def get(name, default=""):
            return env.get(name, "").strip() or default

        mode = get("AUTH_MODE", "login").lower()
        if mode not in ("login", "none"):
            raise ConfigError("AUTH_MODE must be 'login' or 'none'")
        try:
            session_days = int(get("SESSION_DAYS", "30"))
        except ValueError:
            session_days = 0
        if not 1 <= session_days <= 365:
            raise ConfigError("SESSION_DAYS must be a number from 1 to 365")

        demo = _flag(env, "DEMO_MODE", False)
        config = cls(
            enabled=mode == "login" or demo,
            public_url=get("PUBLIC_URL").rstrip("/"),
            session_days=session_days,
            password_login=_flag(env, "PASSWORD_LOGIN", True),
            demo_user=get("DEMO_USER", "demo") if demo else "",
            demo_password=get("DEMO_PASS", "demo") if demo else "",
            oidc_issuer=get("OIDC_ISSUER"),
            oidc_client_id=get("OIDC_CLIENT_ID"),
            oidc_client_secret=get("OIDC_CLIENT_SECRET"),
            oidc_name=get("OIDC_NAME", cls.oidc_name),
            oidc_scopes=get("OIDC_SCOPES", cls.oidc_scopes),
            oidc_groups_claim=get("OIDC_GROUPS_CLAIM", cls.oidc_groups_claim),
            oidc_require_verified_email=_flag(env, "OIDC_REQUIRE_VERIFIED_EMAIL", True),
            allowed_subjects=_split(get("OIDC_ALLOWED_SUBJECTS")),
            allowed_emails=frozenset(e.lower() for e in _split(get("OIDC_ALLOWED_EMAILS"))),
            allowed_groups=_split(get("OIDC_ALLOWED_GROUPS")),
        )
        config.check(env)
        return config

    def check(self, env) -> None:
        if self.public_url and (not _is_url(self.public_url) or urlsplit(self.public_url).path):
            raise ConfigError("PUBLIC_URL must look like https://feeds.example.com, without a path")
        if not self.oidc_issuer:
            if any(env.get(name, "").strip() for name in ("OIDC_CLIENT_ID", "OIDC_CLIENT_SECRET")):
                raise ConfigError("Single sign-on is only partly configured: OIDC_ISSUER is missing")
            if self.enabled and not self.password_login and not self.demo:
                raise ConfigError("PASSWORD_LOGIN=false needs single sign-on (OIDC_ISSUER) to be configured")
            return
        if not _is_url(self.oidc_issuer):
            raise ConfigError("OIDC_ISSUER must be a URL")
        if not self.oidc_client_id or not self.public_url:
            raise ConfigError("Single sign-on needs OIDC_CLIENT_ID and PUBLIC_URL")
        if "openid" not in self.oidc_scopes.split():
            raise ConfigError("OIDC_SCOPES must include openid")
        if not (self.allowed_subjects or self.allowed_emails or self.allowed_groups):
            # Without this, anyone with an account at a public provider could sign in.
            raise ConfigError("Single sign-on needs a list of who may sign in: set OIDC_ALLOWED_SUBJECTS, "
                              "OIDC_ALLOWED_EMAILS or OIDC_ALLOWED_GROUPS")

    def warnings(self) -> list:
        found = []
        if not self.enabled:
            found.append("AUTH_MODE=none: there is no login. Anyone who can reach this app has full control of it.")
        for name, value in (("OIDC_ISSUER", self.oidc_issuer), ("PUBLIC_URL", self.public_url)):
            if self.enabled and value.startswith("http://"):
                found.append(f"{name} uses plain HTTP: sign-ins can be read or changed on the network.")
        return found


# --- Storage ---

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path: str):
        self.path = path

    @contextmanager
    def _db(self):
        if not os.path.exists(self.path):
            os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def create(self) -> None:
        with self._db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS account "
                       "(id INTEGER PRIMARY KEY CHECK (id = 1), username TEXT NOT NULL, password_hash TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS session (token_hash TEXT PRIMARY KEY, method TEXT NOT NULL, "
                       "name TEXT NOT NULL, config TEXT NOT NULL, expires_at INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO setting VALUES ('feed_token', ?)", (secrets.token_urlsafe(24),))

    def account(self) -> Optional[tuple]:
        with self._db() as db:
            return db.execute("SELECT username, password_hash FROM account").fetchone()

    def create_account(self, username: str, password_hash: str) -> bool:
        """Returns False if there already is an account."""
        with self._db() as db:
            return db.execute("INSERT OR IGNORE INTO account VALUES (1, ?, ?)", (username, password_hash)).rowcount == 1

    def set_password(self, password_hash: str) -> None:
        with self._db() as db:
            db.execute("UPDATE account SET password_hash = ?", (password_hash,))

    def add_session(self, method: str, name: str, config: str, seconds: int) -> str:
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._db() as db:
            db.execute("DELETE FROM session WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO session VALUES (?, ?, ?, ?, ?)", (_hash(token), method, name, config, now + seconds))
        return token

    def session(self, token: str) -> Optional[tuple]:
        with self._db() as db:
            return db.execute("SELECT method, name, config FROM session WHERE token_hash = ? AND expires_at > ?",
                              (_hash(token), int(time.time()))).fetchone()

    def delete_session(self, token: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM session WHERE token_hash = ?", (_hash(token),))

    def delete_sessions(self, keep: str = "") -> None:
        with self._db() as db:
            db.execute("DELETE FROM session WHERE token_hash != ?", (_hash(keep),))

    def feed_token(self) -> str:
        with self._db() as db:
            return db.execute("SELECT value FROM setting WHERE key = 'feed_token'").fetchone()[0]

    def new_feed_token(self) -> str:
        token = secrets.token_urlsafe(24)
        with self._db() as db:
            db.execute("UPDATE setting SET value = ? WHERE key = 'feed_token'", (token,))
        return token


# --- OpenID Connect ---

class OidcError(Exception):
    """Sign-in could not be completed. The message goes to the log, not to the browser."""


class NotAllowed(Exception):
    pass


class OidcClient:
    CACHE_SECONDS = 3600
    KEY_REFRESH_SECONDS = 60

    def __init__(self, config: Config):
        self.config = config
        self.redirect_uri = config.public_url + OIDC_CALLBACK
        self._lock = threading.Lock()
        self._metadata, self._metadata_at = None, 0.0
        self._keys, self._keys_at = None, 0.0

    def _request(self, method: str, url: str, **kwargs) -> dict:
        try:
            response = requests.request(method, url, timeout=10, allow_redirects=False, **kwargs)
            data = response.json()
        except (requests.RequestException, ValueError) as error:
            raise OidcError(f"{url}: {error}")
        if response.status_code != 200 or not isinstance(data, dict):
            reason = {k: data.get(k) for k in ("error", "error_description")} if isinstance(data, dict) else ""
            raise OidcError(f"{url} returned {response.status_code} {reason}")
        return data

    def metadata(self) -> dict:
        with self._lock:
            if self._metadata is None or time.monotonic() - self._metadata_at > self.CACHE_SECONDS:
                url = self.config.oidc_issuer.rstrip("/") + "/.well-known/openid-configuration"
                data = self._request("GET", url)
                if str(data.get("issuer", "")).rstrip("/") != self.config.oidc_issuer.rstrip("/"):
                    raise OidcError(f"The provider calls itself {data.get('issuer')!r}. Set OIDC_ISSUER to that.")
                for name in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
                    if not _is_url(str(data.get(name, ""))):
                        raise OidcError(f"{url} has no valid {name}")
                self._metadata, self._metadata_at = data, time.monotonic()
            return self._metadata

    def _signing_key(self, id_token: str):
        header = jwt.get_unverified_header(id_token)
        if header.get("alg") not in OIDC_ALGORITHMS:
            raise OidcError(f"The ID token is signed with {header.get('alg')}. Configure the provider to sign with "
                            "a key pair such as RS256 (in authentik: select a signing key).")
        uri = self.metadata()["jwks_uri"]
        with self._lock:
            for _ in range(2):
                age = time.monotonic() - self._keys_at
                if self._keys is None or age > self.CACHE_SECONDS:
                    self._keys, self._keys_at = self._request("GET", uri).get("keys") or [], time.monotonic()
                    age = 0
                usable = [key for key in self._keys if key.get("use", "sig") == "sig"
                          and ("kid" not in header or key.get("kid") == header["kid"])]
                if len(usable) == 1:
                    return jwt.PyJWK(usable[0], algorithm=header["alg"]).key, header["alg"]
                if age < self.KEY_REFRESH_SECONDS:
                    break
                self._keys = None  # the provider may have changed its keys
        raise OidcError("The provider publishes no key matching the ID token")

    def start(self) -> tuple:
        """Returns the provider URL to send the browser to, and the values to check afterwards."""
        login = {name: secrets.token_urlsafe(32) for name in ("state", "nonce", "verifier")}
        challenge = base64.urlsafe_b64encode(hashlib.sha256(login["verifier"].encode()).digest()).rstrip(b"=").decode()
        endpoint = self.metadata()["authorization_endpoint"]
        query = urlencode({
            "response_type": "code", "client_id": self.config.oidc_client_id, "redirect_uri": self.redirect_uri,
            "scope": self.config.oidc_scopes, "state": login["state"], "nonce": login["nonce"],
            "code_challenge": challenge, "code_challenge_method": "S256",
        })
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}", login

    def finish(self, code: str, login: dict) -> str:
        """Exchange the code and return a display name, or raise OidcError or NotAllowed."""
        metadata, config = self.metadata(), self.config
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": self.redirect_uri,
                "code_verifier": login["verifier"]}
        headers = {"Accept": "application/json"}
        methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if config.oidc_client_secret and "client_secret_basic" in methods:
            pair = f"{quote_plus(config.oidc_client_id)}:{quote_plus(config.oidc_client_secret)}"
            headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
        else:
            form["client_id"] = config.oidc_client_id
            if config.oidc_client_secret:
                form["client_secret"] = config.oidc_client_secret
        tokens = self._request("POST", metadata["token_endpoint"], data=form, headers=headers)

        try:
            key, algorithm = self._signing_key(str(tokens.get("id_token", "")))
            claims = jwt.decode(
                tokens["id_token"], key, algorithms=[algorithm], audience=config.oidc_client_id,
                issuer=metadata["issuer"], leeway=60, options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as error:
            raise OidcError(f"The ID token is not valid: {error}")
        if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), login["nonce"].encode()):
            raise OidcError("The ID token belongs to another sign-in")
        if claims.get("azp", config.oidc_client_id) != config.oidc_client_id:
            raise OidcError("The ID token was issued to another application")

        # Some providers, such as Authelia, only return these from the userinfo endpoint.
        wanted = {"email": config.allowed_emails, "email_verified": config.oidc_require_verified_email and config.allowed_emails,
                  config.oidc_groups_claim: config.allowed_groups}
        if any(allowed and name not in claims for name, allowed in wanted.items()):
            endpoint, token = metadata.get("userinfo_endpoint"), tokens.get("access_token")
            if endpoint and token:
                info = self._request("GET", endpoint, headers={"Authorization": f"Bearer {token}"})
                if info.get("sub") != claims["sub"]:
                    raise OidcError("The userinfo response is about another user")
                claims = {**info, **claims}
        self._authorize(claims)
        return str(claims.get("name") or claims.get("preferred_username") or claims.get("email") or claims["sub"])[:200]

    def _authorize(self, claims: dict) -> None:
        config = self.config
        subject = claims["sub"]
        email = str(claims.get("email", "")).lower()
        verified = claims.get("email_verified") in (True, "true")
        groups = claims.get(config.oidc_groups_claim) or []
        groups = {groups} if isinstance(groups, str) else {g for g in groups if isinstance(g, str)}
        if subject in config.allowed_subjects or groups & config.allowed_groups:
            return
        if email in config.allowed_emails and (verified or not config.oidc_require_verified_email):
            return
        raise NotAllowed(f"subject={subject!r} email={email!r} email_verified={verified} groups={sorted(groups)}")


# --- Application ---

class Auth:
    # Shared by all clients: requests arrive through the frontend, so addresses cannot be trusted.
    # Existing sessions and single sign-on keep working while the limit is reached.
    MAX_FAILURES, FAILURE_SECONDS = 20, 300

    def __init__(self, config: Config, path: str):
        self.config = config
        self.store = Store(path)
        self.oidc = OidcClient(config) if config.oidc else None
        self.setup_code = ""
        self._hasher = PasswordHasher()
        self._hashing = threading.Semaphore(2)  # each hash needs 64 MB
        self._failures = []
        self._lock = threading.Lock()

    def start(self) -> None:
        self.store.create()
        for warning in self.config.warnings():
            logger.warning(f"[Auth] {warning}")
        if self.setup_required():
            self.setup_code = "-".join(secrets.token_hex(2) for _ in range(4))
            logger.warning(f"[Auth] No account yet. Open the app and enter this setup code: {self.setup_code}")

    def setup_required(self) -> bool:
        config = self.config
        return config.enabled and not config.demo and not config.oidc and self.store.account() is None

    # Cookies

    def is_secure(self, request: Request) -> bool:
        """Whether the browser is on HTTPS. Browsers drop Secure cookies on plain HTTP."""
        if self.config.public_url:
            return self.config.public_url.startswith("https://")
        forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
        return (forwarded or request.scope["scheme"]) == "https"

    def _cookie_name(self, request: Request, name: str) -> str:
        # The prefix makes browsers refuse a cookie planted by another subdomain.
        return f"__Host-{name}" if self.is_secure(request) else name

    def set_cookie(self, request: Request, response, name: str, value: str, seconds: int) -> None:
        response.set_cookie(self._cookie_name(request, name), value, max_age=seconds, path="/",
                            httponly=True, samesite="lax", secure=self.is_secure(request))

    def get_cookie(self, request: Request, name: str) -> str:
        return request.cookies.get(self._cookie_name(request, name), "")

    # Sessions

    def sign_in(self, request: Request, response, method: str, name: str):
        old = self.get_cookie(request, SESSION_COOKIE)
        if old:
            self.store.delete_session(old)
        seconds = self.config.session_days * 86400
        token = self.store.add_session(method, name, self.config.fingerprint(method), seconds)
        self.set_cookie(request, response, SESSION_COOKIE, token, seconds)
        return response

    def current(self, request: Request) -> Optional[dict]:
        token = self.get_cookie(request, SESSION_COOKIE)
        row = self.store.session(token) if token else None
        if row and row[2] == self.config.fingerprint(row[0]):
            return {"method": row[0], "name": row[1]}
        return None

    def allows(self, request: Request) -> bool:
        if not self.config.enabled:
            return True
        # Not request.url, which is built from the client's Host header.
        method, path = request.method, request.scope["path"]
        method = "GET" if method == "HEAD" else method
        if (method, path) in PUBLIC_ROUTES or (method == "GET" and path.startswith(PUBLIC_PREFIXES)):
            return True
        if method == "GET" and path.startswith("/feeds/"):  # feed readers cannot sign in
            token = request.query_params.get("token", "")
            if token and hmac.compare_digest(token.encode(), self.store.feed_token().encode()):
                return True
        return self.current(request) is not None

    # Passwords

    def limit_guesses(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._failures = [t for t in self._failures if now - t < self.FAILURE_SECONDS]
            if len(self._failures) >= self.MAX_FAILURES:
                raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
            # Counted now and withdrawn on success, so parallel guesses cannot slip past the limit.
            self._failures.append(now)

    def guess_was_right(self) -> None:
        with self._lock:
            if self._failures:
                self._failures.pop()

    def hash_password(self, password: str) -> str:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise HTTPException(400, f"The password needs at least {MIN_PASSWORD_LENGTH} characters")
        if len(password) > 1000:
            raise HTTPException(400, "The password is too long")
        with self._hashing:
            return self._hasher.hash(password)

    def check_password(self, username: Optional[str], password: str) -> bool:
        """Check a password, and the username unless it is None."""
        if self.config.demo:
            return (hmac.compare_digest((username or "").encode(), self.config.demo_user.encode())
                    & hmac.compare_digest(password.encode(), self.config.demo_password.encode()))
        account = self.store.account()
        if account is None or len(password) > 1000:
            return False
        with self._hashing:
            try:
                self._hasher.verify(account[1], password)
            except (VerificationError, InvalidHashError):
                return False
        return username is None or hmac.compare_digest(username.strip().lower().encode(), account[0].lower().encode())


class AuthMiddleware(BaseHTTPMiddleware):
    """Refuses every request that is neither signed in nor explicitly public."""

    def __init__(self, app, get_auth):
        super().__init__(app)
        self.get_auth = get_auth

    async def dispatch(self, request, call_next):
        if not await run_in_threadpool(self.get_auth().allows, request):
            return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        response = await call_next(request)
        if request.scope["path"].startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response


def _text(data: dict, name: str) -> str:
    value = data.get(name, "")
    if not isinstance(value, str):
        raise HTTPException(400, f"{name} must be text")
    return value


def create_router(get_auth) -> APIRouter:
    """The /api/auth routes. get_auth is a function so that tests can swap the configuration."""
    router = APIRouter(prefix="/api/auth")

    def require_password_login(auth: Auth) -> None:
        if not auth.config.enabled or not (auth.config.password_login or auth.config.demo):
            raise HTTPException(403, "Password sign-in is turned off")

    @router.get("/status")
    def status(request: Request):
        auth, config = get_auth(), get_auth().config
        user = auth.current(request) if config.enabled else None
        has_account = not config.demo and auth.store.account() is not None
        result = {
            "enabled": config.enabled,
            "authenticated": user is not None or not config.enabled,
            "user": user,
            "setup_required": auth.setup_required(),
            "password_login": config.demo or (config.password_login and has_account),
            "sso_name": config.oidc_name if config.oidc else None,
            "demo_mode": config.demo,
        }
        if config.demo:
            result.update(demo_user=config.demo_user, demo_pass=config.demo_password)
        return result

    @router.post("/setup")
    def setup(request: Request, data: dict = Body()):
        auth = get_auth()
        if not auth.setup_required():
            raise HTTPException(409, "This app is already set up")
        username, password = _text(data, "username").strip(), _text(data, "password")
        auth.limit_guesses()
        code = _text(data, "code").strip().lower()
        if not auth.setup_code or not hmac.compare_digest(code.encode(), auth.setup_code.encode()):
            raise HTTPException(403, "That is not the setup code from the server log")
        auth.guess_was_right()
        if not 1 <= len(username) <= 100:
            raise HTTPException(400, "Enter a username")
        if not auth.store.create_account(username, auth.hash_password(password)):
            raise HTTPException(409, "This app is already set up")
        auth.setup_code = ""
        logger.info("[Auth] Account created")
        return auth.sign_in(request, JSONResponse({"ok": True}), "password", username)

    @router.post("/login")
    def login(request: Request, data: dict = Body()):
        auth = get_auth()
        require_password_login(auth)
        username, password = _text(data, "username"), _text(data, "password")
        auth.limit_guesses()
        if not auth.check_password(username, password):
            logger.warning("[Auth] Failed password sign-in")
            raise HTTPException(403, "Wrong username or password")
        auth.guess_was_right()
        if auth.config.demo:
            return auth.sign_in(request, JSONResponse({"ok": True}), "demo", auth.config.demo_user)
        return auth.sign_in(request, JSONResponse({"ok": True}), "password", auth.store.account()[0])

    @router.post("/logout")
    def logout(request: Request):
        auth = get_auth()
        token = auth.get_cookie(request, SESSION_COOKIE)
        if token:
            auth.store.delete_session(token)
        response = JSONResponse({"ok": True})
        auth.set_cookie(request, response, SESSION_COOKIE, "", 0)
        return response

    @router.post("/logout-others")
    def logout_others(request: Request):
        auth = get_auth()
        if auth.config.demo:
            raise HTTPException(403, "Not available in demo mode")
        auth.store.delete_sessions(keep=auth.get_cookie(request, SESSION_COOKIE))
        return {"ok": True}

    @router.post("/password")
    def change_password(request: Request, data: dict = Body()):
        auth = get_auth()
        require_password_login(auth)
        if auth.config.demo or auth.store.account() is None:
            raise HTTPException(403, "There is no local account")
        auth.limit_guesses()
        if not auth.check_password(None, _text(data, "current_password")):
            raise HTTPException(403, "The current password is wrong")
        auth.guess_was_right()
        auth.store.set_password(auth.hash_password(_text(data, "new_password")))
        auth.store.delete_sessions(keep=auth.get_cookie(request, SESSION_COOKIE))
        logger.info("[Auth] Password changed; other sessions signed out")
        return {"ok": True}

    @router.get("/feed-token")
    def feed_token():
        auth = get_auth()
        # Without a login, feed addresses work without a token.
        return {"token": auth.store.feed_token() if auth.config.enabled else None,
                "public_url": auth.config.public_url or None}

    @router.post("/feed-token")
    def new_feed_token():
        auth = get_auth()
        if auth.config.demo:
            raise HTTPException(403, "Not available in demo mode")
        return {"token": auth.store.new_feed_token(), "public_url": auth.config.public_url or None}

    def back_to_login(error: str) -> RedirectResponse:
        return RedirectResponse(f"/login?error={error}", status_code=303)

    @router.get("/oidc/login")
    def oidc_login(request: Request):
        auth = get_auth()
        if auth.oidc is None:
            raise HTTPException(404)
        try:
            url, login = auth.oidc.start()
        except OidcError as error:
            logger.error(f"[Auth] Single sign-on failed: {error}")
            return back_to_login("sso_failed")
        response = RedirectResponse(url, status_code=303)
        value = ".".join(login[name] for name in ("state", "nonce", "verifier"))
        auth.set_cookie(request, response, OIDC_COOKIE, value, OIDC_LOGIN_SECONDS)
        return response

    @router.get("/oidc/callback")
    def oidc_callback(request: Request):
        auth, query = get_auth(), request.query_params
        if auth.oidc is None:
            raise HTTPException(404)
        try:
            values = auth.get_cookie(request, OIDC_COOKIE).split(".")
            if len(values) != 3 or not hmac.compare_digest(values[0].encode(), query.get("state", "").encode()):
                raise OidcError("The sign-in expired or was started in another browser")
            if query.get("error"):
                raise OidcError(f"The provider answered {query['error']!r}: {query.get('error_description', '')!r}")
            if query.get("iss") and query["iss"] != auth.oidc.metadata()["issuer"]:
                raise OidcError("The answer came from another provider")
            name = auth.oidc.finish(query.get("code", ""), dict(zip(("state", "nonce", "verifier"), values)))
            response = auth.sign_in(request, RedirectResponse("/", status_code=303), "oidc", name)
        except NotAllowed as error:
            logger.warning(f"[Auth] Refused a sign-in that is not on the allowed list: {error}")
            response = back_to_login("not_allowed")
        except OidcError as error:
            logger.error(f"[Auth] Single sign-on failed: {error}")
            response = back_to_login("sso_failed")
        auth.set_cookie(request, response, OIDC_COOKIE, "", 0)
        return response

    return router


# --- Command line ---

def reset_password(path: str) -> None:
    store = Store(path)
    store.create()
    account = store.account()
    username = account[0] if account else input("Username: ").strip()
    password = getpass.getpass(f"New password for {username}: ")
    if password != getpass.getpass("Repeat it: "):
        sys.exit("The passwords are not the same.")
    try:
        password_hash = Auth(Config(), path).hash_password(password)
    except HTTPException as error:
        sys.exit(error.detail)
    if account:
        store.set_password(password_hash)
    else:
        store.create_account(username, password_hash)
    store.delete_sessions()
    print("Password changed. All sessions are signed out.")


if __name__ == "__main__":
    if sys.argv[1:] != ["reset-password"]:
        sys.exit("Usage: python auth.py reset-password")
    reset_password(os.path.join(os.environ.get("DATA_DIR", "/app/data"), "auth.db"))
