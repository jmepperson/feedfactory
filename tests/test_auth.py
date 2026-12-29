import base64
import hashlib
import json
import os
import stat
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import auth as auth_module
from conftest import DATA_DIR, PASSWORD, make_client

LOGIN = {"username": "owner", "password": PASSWORD}


@pytest.fixture
def anonymous(app):
    return make_client(app, signed_in=False)


def signed_in(client):
    return client.get("/api/categories").status_code == 200


# --- Access ---

def all_routes(router):
    for route in router.routes:
        if hasattr(route, "original_router"):  # how FastAPI keeps an included router
            yield from all_routes(route.original_router)
        else:
            yield route


def test_every_route_needs_a_login_unless_listed(app, anonymous):
    """Walks all routes, so one added later cannot be left open by accident."""
    checked = 0
    for route in all_routes(app.app):
        path = route.path.replace("{slug}", "news").replace("{", "").replace("}", "")
        for method in (getattr(route, "methods", None) or {"GET"}) - {"HEAD", "OPTIONS"}:
            if (method, route.path) in auth_module.PUBLIC_ROUTES or route.path == "/static":
                continue
            assert anonymous.request(method, path).status_code == 401, f"{method} {route.path} is open"
            checked += 1
    assert checked > 70
    assert anonymous.get("/no-such-page").status_code == 401


def test_public_routes_reveal_nothing_private(anonymous):
    assert anonymous.get("/api/health").json() == {"ok": True}
    status = anonymous.get("/api/auth/status").json()
    assert status["authenticated"] is False and status["user"] is None
    assert "demo_pass" not in status


def test_login_can_be_turned_off(app, use_auth):
    use_auth(AUTH_MODE="none")
    client = make_client(app, signed_in=False)
    assert client.get("/api/auth/status").json()["authenticated"] is True
    assert signed_in(client)


# --- Setup ---

def test_setup_needs_the_code_from_the_log(app, anonymous):
    assert anonymous.get("/api/auth/status").json()["setup_required"] is True
    assert anonymous.post("/api/auth/setup", json={**LOGIN, "code": "0000-0000-0000-0000"}).status_code == 403
    code = app.AUTH.setup_code
    assert anonymous.post("/api/auth/setup", json={**LOGIN, "password": "short", "code": code}).status_code == 400
    assert not signed_in(anonymous)
    assert anonymous.post("/api/auth/setup", json={**LOGIN, "code": code}).status_code == 200
    assert signed_in(anonymous)
    assert anonymous.post("/api/auth/setup", json={**LOGIN, "code": code}).status_code == 409
    assert anonymous.get("/api/auth/status").json()["setup_required"] is False


def test_login_data_is_private_on_disk(client):
    assert stat.S_IMODE(os.stat(f"{DATA_DIR}/auth.db").st_mode) == 0o600
    with open(f"{DATA_DIR}/auth.db", "rb") as f:
        content = f.read()
    assert PASSWORD.encode() not in content
    assert client.cookies["__Host-ff_session"].encode() not in content


# --- Password sign-in and sessions ---

def test_sign_in_and_out(app, client):
    other = make_client(app, signed_in=False)
    for wrong in ({**LOGIN, "password": "wrong"}, {**LOGIN, "username": "someone"}):
        assert other.post("/api/auth/login", json=wrong).status_code == 403
    assert not signed_in(other)
    assert other.post("/api/auth/login", json=LOGIN).status_code == 200
    assert signed_in(other)

    copied = other.cookies["__Host-ff_session"]
    other.post("/api/auth/logout")
    assert not signed_in(other)
    other.cookies.set("__Host-ff_session", copied)
    assert not signed_in(other), "signing out ends the session on the server"
    assert signed_in(client)


def test_sessions_expire(client, monkeypatch):
    now = time.time()
    monkeypatch.setattr(auth_module.time, "time", lambda: now + 31 * 86400)
    assert not signed_in(client)


def test_changing_the_password_signs_out_other_sessions(app, client):
    other = make_client(app)
    new = "another long password"
    body = {"current_password": "wrong", "new_password": new}
    assert client.post("/api/auth/password", json=body).status_code == 403
    assert client.post("/api/auth/password", json={**body, "current_password": PASSWORD}).status_code == 200
    assert signed_in(client) and not signed_in(other)
    assert other.post("/api/auth/login", json=LOGIN).status_code == 403
    assert other.post("/api/auth/login", json={**LOGIN, "password": new}).status_code == 200


def test_signing_out_other_sessions(app, client):
    other = make_client(app)
    client.post("/api/auth/logout-others")
    assert signed_in(client) and not signed_in(other)


def test_guessing_is_limited(app, client):
    other = make_client(app, signed_in=False)
    other_codes = [other.post("/api/auth/login", json={**LOGIN, "password": "x"},
                              headers={"X-Forwarded-For": f"192.0.2.{i}"}).status_code for i in range(21)]
    assert other_codes == [403] * 20 + [429]
    assert signed_in(client), "existing sessions keep working"


def test_resetting_the_password_from_the_command_line(app, client, monkeypatch):
    monkeypatch.setattr(auth_module.getpass, "getpass", lambda prompt: "a brand new password")
    auth_module.reset_password(f"{DATA_DIR}/auth.db")
    assert not signed_in(client)
    assert client.post("/api/auth/login", json={**LOGIN, "password": "a brand new password"}).status_code == 200


# --- Cookies ---

@pytest.mark.parametrize("env, base_url, headers, secure", [
    ({}, "https://testserver", {}, True),
    ({}, "http://nas:3001", {}, False),
    ({}, "http://backend", {"X-Forwarded-Proto": "https"}, True),
    ({"PUBLIC_URL": "https://feeds.example.com"}, "http://backend", {}, True),
])
def test_cookies_are_secure_on_https_and_work_on_http(app, use_auth, env, base_url, headers, secure):
    """Browsers drop Secure cookies on plain HTTP, which used to break every change there (FF-022)."""
    use_auth(**env)
    client = make_client(app, base_url, signed_in=False)
    csrf = client.get("/api/auth/status", headers={**headers, "Cookie": ""}).headers["set-cookie"]
    token = csrf.split("=")[1].split(";")[0]
    session = client.post("/api/auth/setup", json={**LOGIN, "code": app.AUTH.setup_code}, headers={
        **headers, "Cookie": f"csrf_token={token}", "X-CSRF-Token": token}).headers["set-cookie"]
    assert ("secure" in csrf.lower()) is secure
    assert ("secure" in session.lower()) is secure
    assert session.startswith("__Host-") is secure
    assert "httponly" in session.lower() and "samesite=lax" in session.lower()


# --- Digest feeds ---

def test_digest_feeds_accept_a_token(app, client, anonymous):
    os.makedirs(f"{DATA_DIR}/feeds")
    with open(f"{DATA_DIR}/feeds/news.xml", "w") as f:
        f.write("<rss/>")
    assert client.get("/feeds/news.xml").status_code == 200
    token = client.get("/api/auth/feed-token").json()["token"]
    assert anonymous.get(f"/feeds/news.xml?token={token}").text == "<rss/>"
    assert anonymous.get("/feeds/news.xml?token=wrong").status_code == 401
    assert anonymous.get(f"/api/categories?token={token}").status_code == 401

    new = client.post("/api/auth/feed-token").json()["token"]
    assert anonymous.get(f"/feeds/news.xml?token={token}").status_code == 401
    assert anonymous.get(f"/feeds/news.xml?token={new}").status_code == 200


# --- Configuration ---

SSO = {"PUBLIC_URL": "https://testserver", "OIDC_ISSUER": "https://id.example", "OIDC_CLIENT_ID": "feedfactory",
       "OIDC_CLIENT_SECRET": "s3cret/+", "OIDC_ALLOWED_SUBJECTS": "user-1"}


@pytest.mark.parametrize("env", [
    {"AUTH_MODE": "off"},
    {"SESSION_DAYS": "0"},
    {"PASSWORD_LOGIN": "false"},
    {"PASSWORD_LOGIN": "no"},
    {"PUBLIC_URL": "feeds.example.com"},
    {**SSO, "OIDC_ISSUER": ""},
    {**SSO, "OIDC_CLIENT_ID": ""},
    {**SSO, "PUBLIC_URL": ""},
    {**SSO, "OIDC_ALLOWED_SUBJECTS": " , "},
    {**SSO, "OIDC_SCOPES": "email"},
])
def test_unsafe_or_incomplete_configuration_is_refused(env):
    with pytest.raises(auth_module.ConfigError):
        auth_module.Config.from_env(env)


# --- Single sign-on, against a small local provider ---

class Provider:
    def __init__(self, server):
        self.server, self.issuer = server, server.url
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid, self.codes, self.requests = "k1", {}, []
        self.claims, self.userinfo = {"sub": "user-1", "name": "Sam"}, None
        self.sign = lambda claims: jwt.encode(claims, self.key, algorithm="RS256", headers={"kid": self.kid})
        base = server.url
        self.metadata = {
            "issuer": base, "authorization_endpoint": base + "/authorize", "token_endpoint": base + "/token",
            "jwks_uri": base + "/keys", "userinfo_endpoint": base + "/userinfo"}
        server.routes["/.well-known/openid-configuration"] = lambda request: self.answer(self.metadata)
        server.routes["/keys"] = lambda request: self.answer({"keys": [self.public_key()]})
        server.routes["/token"] = self.token
        server.routes["/userinfo"] = lambda request: self.answer(self.userinfo or {"sub": self.claims["sub"]})

    @staticmethod
    def answer(data, status=200):
        return status, {"Content-Type": "application/json"}, json.dumps(data).encode()

    def public_key(self):
        key = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        return {**key, "kid": self.kid, "use": "sig"}

    def authorize(self, location):
        """What the provider does when the user approves: returns the callback path."""
        query = {name: values[0] for name, values in parse_qs(urlsplit(location).query).items()}
        assert query["redirect_uri"] == "https://testserver/api/auth/oidc/callback"
        self.codes["code-1"] = query
        return f"/api/auth/oidc/callback?code=code-1&state={query['state']}"

    def token(self, request):
        form = parse_qs(request.rfile.read(int(request.headers["Content-Length"])).decode())
        self.requests.append((request.headers.get("Authorization"), form))
        login = self.codes.pop(form["code"][0], None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"][0].encode()).digest())
        if login is None or challenge.rstrip(b"=").decode() != login["code_challenge"]:
            return self.answer({"error": "invalid_grant"}, 400)
        now = int(time.time())
        claims = {"iss": self.issuer, "aud": "feedfactory", "iat": now, "exp": now + 300, "nonce": login["nonce"]}
        return self.answer({"access_token": "at", "id_token": self.sign({**claims, **self.claims})})


@pytest.fixture
def provider(feeds):
    return Provider(feeds)


@pytest.fixture
def sso(app, use_auth, provider):
    """Sign in through the provider and return the client and where it was sent."""
    def run(change_callback=lambda path: path, **env):
        use_auth(**{**SSO, "OIDC_ISSUER": provider.issuer, **env})
        client = make_client(app, signed_in=False)
        started = client.get("/api/auth/oidc/login", follow_redirects=False)
        callback = change_callback(provider.authorize(started.headers["location"]))
        response = client.get(callback, follow_redirects=False)
        assert response.status_code == 303
        return client, response.headers["location"]
    return run


def test_single_sign_on(sso, provider):
    client, location = sso()
    assert location == "/"
    assert client.get("/api/auth/status").json()["user"] == {"method": "oidc", "name": "Sam"}
    assert client.get("/api/auth/status").json()["setup_required"] is False
    [(authorization, form)] = provider.requests
    assert base64.b64decode(authorization.split()[1]) == b"feedfactory:s3cret%2F%2B"
    assert "client_secret" not in form


def test_client_secret_is_posted_when_the_provider_wants_that(sso, provider):
    provider.metadata["token_endpoint_auth_methods_supported"] = ["client_secret_post"]
    assert sso()[1] == "/"
    assert provider.requests[0][1]["client_secret"] == ["s3cret/+"]


@pytest.mark.parametrize("env, claims, allowed", [
    ({}, {"sub": "user-2"}, False),
    ({}, {"sub": "user-2", "email": "user-1"}, False),
    ({"OIDC_ALLOWED_EMAILS": "Sam@Example.com"}, {"sub": "x", "email": "sam@example.com", "email_verified": True}, True),
    ({"OIDC_ALLOWED_EMAILS": "sam@example.com"}, {"sub": "x", "email": "sam@example.com"}, False),
    ({"OIDC_ALLOWED_EMAILS": "sam@example.com", "OIDC_REQUIRE_VERIFIED_EMAIL": "false"},
     {"sub": "x", "email": "sam@example.com"}, True),
    ({"OIDC_ALLOWED_GROUPS": "readers"}, {"sub": "x", "groups": ["staff", "readers"]}, True),
    ({"OIDC_ALLOWED_GROUPS": "readers"}, {"sub": "x", "groups": ["read"]}, False),
    ({"OIDC_ALLOWED_GROUPS": "readers", "OIDC_GROUPS_CLAIM": "roles"}, {"sub": "x", "roles": "readers"}, True),
])
def test_only_listed_users_may_enter(sso, provider, env, claims, allowed):
    provider.claims = claims
    client, location = sso(**env)
    assert location == ("/" if allowed else "/login?error=not_allowed")
    assert signed_in(client) is allowed


def test_missing_claims_are_read_from_userinfo(sso, provider):
    provider.claims = {"sub": "x"}
    provider.userinfo = {"sub": "x", "groups": ["readers"]}
    assert sso(OIDC_ALLOWED_GROUPS="readers")[1] == "/"
    provider.claims = {"sub": "x", "email": "sam@example.com"}
    provider.userinfo = {**provider.claims, "email_verified": True}
    assert sso(OIDC_ALLOWED_EMAILS="sam@example.com")[1] == "/"
    provider.claims = {"sub": "x"}
    provider.userinfo = {"sub": "someone-else", "groups": ["readers"]}
    assert sso(OIDC_ALLOWED_GROUPS="readers")[1] == "/login?error=sso_failed"


@pytest.mark.parametrize("claims", [
    {"iss": "https://other.example"}, {"aud": "another-app"}, {"exp": 1}, {"nonce": "other"}, {"azp": "another-app"},
])
def test_wrong_id_tokens_are_refused(sso, provider, claims):
    provider.claims = {**provider.claims, **claims}
    client, location = sso()
    assert location == "/login?error=sso_failed" and not signed_in(client)


def test_forged_signatures_are_refused(sso, provider):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    forgeries = [
        lambda claims: jwt.encode(claims, other, algorithm="RS256", headers={"kid": "k1"}),
        lambda claims: jwt.encode(claims, "s3cret/+" * 8, algorithm="HS256", headers={"kid": "k1"}),
        lambda claims: jwt.encode(claims, None, algorithm="none"),
        lambda claims: "not a token",
    ]
    for provider.sign in forgeries:
        client, location = sso()
        assert location == "/login?error=sso_failed" and not signed_in(client)


@pytest.mark.parametrize("change", [
    lambda path: path + "x",
    lambda path: path.split("&state")[0],
    lambda path: path.replace("code-1", "stolen"),
    lambda path: path + "&iss=https://other.example",
    lambda path: path.replace("code=code-1", "error=access_denied"),
])
def test_tampered_callbacks_are_refused(sso, change):
    client, location = sso(change_callback=change)
    assert location == "/login?error=sso_failed" and not signed_in(client)


def test_callback_must_return_to_the_same_browser(app, sso, provider):
    sso()
    victim = make_client(app, signed_in=False)
    location = make_client(app, signed_in=False).get("/api/auth/oidc/login", follow_redirects=False).headers["location"]
    assert victim.get(provider.authorize(location), follow_redirects=False).headers["location"].endswith("sso_failed")
    assert not signed_in(victim)


def test_changed_signing_keys_are_picked_up(app, sso, provider):
    client, _ = sso()
    oidc = app.AUTH.oidc
    provider.key, provider.kid = rsa.generate_private_key(public_exponent=65537, key_size=2048), "k2"
    oidc._keys_at -= oidc.KEY_REFRESH_SECONDS + 1
    fresh = make_client(app, signed_in=False)
    location = fresh.get("/api/auth/oidc/login", follow_redirects=False).headers["location"]
    assert fresh.get(provider.authorize(location), follow_redirects=False).headers["location"] == "/"


def test_removing_someone_from_the_list_signs_them_out(sso, use_auth, provider):
    client, _ = sso()
    use_auth(**{**SSO, "OIDC_ISSUER": provider.issuer})
    assert signed_in(client), "a restart with the same settings keeps sessions"
    use_auth(**{**SSO, "OIDC_ISSUER": provider.issuer, "OIDC_ALLOWED_SUBJECTS": "user-9"})
    assert not signed_in(client)


def test_provider_being_down_is_reported(app, use_auth):
    use_auth(**{**SSO, "OIDC_ISSUER": "http://127.0.0.1:9"})
    client = make_client(app, signed_in=False)
    response = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert response.headers["location"] == "/login?error=sso_failed"


def test_password_login_can_be_turned_off_once_sso_works(app, client, use_auth, provider):
    use_auth(**{**SSO, "OIDC_ISSUER": provider.issuer, "PASSWORD_LOGIN": "false"})
    assert not signed_in(client), "password sessions end"
    assert client.get("/api/auth/status").json()["password_login"] is False
    assert client.post("/api/auth/login", json=LOGIN).status_code == 403
