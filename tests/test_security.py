import os
import pickle
import socket

import numpy as np
import pytest
from fastapi import HTTPException

from conftest import item, make_client

PNG = "data:image/png;base64,iVBORw0KGgo="


def fetch_status(app, url, **kwargs):
    """The status the guard refuses a URL with, or None if it was fetched."""
    try:
        app._fetch_guarded(url, timeout=5, **kwargs)
    except HTTPException as error:
        return error.status_code


# --- HTML sanitizing ---

@pytest.mark.parametrize("dirty", [
    "<script>alert(1)</script>",
    "<img src=x onerror=alert(1)>",
    "<a href='javascript:alert(1)'>x</a>",
    "<a href='data:text/html,x'>x</a>",
    "<a href=' da\tta:text/html,x'>x</a>",
    "<img src='data:image/svg+xml;base64,AAAA'>",
    "<p style='position:fixed'>x</p>",
    "<li style='position:fixed'>x</li>",
    "<iframe src='https://example.com'></iframe>",
])
def test_sanitizers_remove_active_content(app, dirty):
    for clean in (app.sanitize_feed_html, app.sanitize_styled_html):
        result = clean(dirty)
        for bad in ("script", "onerror", "data:", "position", "iframe"):
            assert bad not in result


def test_sanitizers_keep_wanted_content(app):
    assert PNG in app.sanitize_feed_html(f"<img src='{PNG}'>")
    assert 'src="/reader/image_proxy?url=x"' in app.sanitize_styled_html("<img src='/reader/image_proxy?url=x'>")
    assert "margin-bottom" in app.sanitize_styled_html("<li style='margin-bottom: 1rem'>x</li>")


def test_synced_articles_are_sanitized(app, feeds, subscribe, db):
    subscribe(feeds.feed("/f", [item("a", description="<p>hi<img src='x' onerror='alert(1)'></p>")]))
    app.sync_all_feeds()
    assert db("SELECT display_body FROM cachedarticle")[0][0] == '<p>hi<img src="x"></p>'


def test_summaries_are_sanitized(app, client, monkeypatch):
    monkeypatch.setattr(app, "call_llm", lambda *args: "<p>ok</p><img src=x onerror=alert(1)>")
    response = client.post("/api/articles/summarize", json={"text": "long enough text"})
    assert "onerror" not in response.json()["summary"]


# --- Server-side requests ---

@pytest.mark.parametrize("address, public", [
    ("8.8.8.8", True), ("2606:4700::1111", True),
    ("127.0.0.1", False), ("10.0.0.1", False), ("100.64.0.1", False), ("169.254.169.254", False),
    ("0.0.0.0", False), ("224.0.0.1", False), ("::1", False), ("fd00::1", False), ("::ffff:10.0.0.1", False),
])
def test_public_addresses(app, address, public):
    assert app._is_public_ip(address) is public


@pytest.mark.parametrize("url, status", [
    ("http://127.0.0.1/", 403), ("http://localhost/", 403), ("http://[::1]/", 403), ("http://2130706433/", 403),
    ("file:///etc/passwd", 400), ("http:///x", 400), ("http://[bad", 400),
])
def test_guard_refuses(app, url, status):
    assert fetch_status(app, url) == status


def test_guard_checks_redirects_and_pins_the_address(app, feeds, monkeypatch):
    """A public name reaches the server it resolved to; redirects and DNS changes do not get past."""
    feeds.routes["/ok"] = lambda request: (200, {}, request.headers["Host"].encode())
    feeds.routes["/internal"] = lambda request: (302, {"Location": "http://internal.test/"}, b"")
    lookups = {"public.test": ["127.0.0.1"], "internal.test": ["10.0.0.1"], "rebind.test": ["127.0.0.1", "10.0.0.1"]}

    def resolve(host, port, *args, **kwargs):
        answers = lookups.get(host, [host])
        address = answers.pop(0) if len(answers) > 1 else answers[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(app, "_is_public_ip", lambda address: address == "127.0.0.1")

    base = f"public.test:{feeds.port}"
    assert app._fetch_guarded(f"http://{base}/ok", timeout=5).text == base
    assert fetch_status(app, f"http://{base}/internal") == 403
    assert fetch_status(app, f"http://rebind.test:{feeds.port}/ok") == 403


def test_private_feeds_need_the_allowlist(app, client, feeds, monkeypatch):
    url = feeds.feed("/f", [item("a")])
    assert app.fetch_external_feed(url).entries
    monkeypatch.setattr(app, "PRIVATE_FEED_HOSTS", frozenset())
    assert app.fetch_external_feed(url) is None
    response = client.post("/api/subscriptions", json={"url": url})
    assert response.status_code == 400
    assert "PRIVATE_FEED_HOSTS" in response.json()["detail"]


def test_proxied_images_are_sandboxed(app, client, feeds, monkeypatch):
    monkeypatch.setattr(app, "_is_public_ip", lambda address: True)
    feeds.routes["/x.svg"] = lambda request: (200, {"Content-Type": "image/svg+xml"}, b"<svg/>")
    feeds.routes["/x.html"] = lambda request: (200, {"Content-Type": "text/html"}, b"<p>")
    for _ in range(2):  # fetched, then cached
        response = client.get("/reader/image_proxy", params={"url": feeds.url + "/x.svg"})
        assert response.status_code == 200
        assert "sandbox" in response.headers["content-security-policy"]
        assert response.headers["x-content-type-options"] == "nosniff"
    assert client.get("/reader/image_proxy", params={"url": feeds.url + "/x.html"}).status_code == 415


def test_connection_test_does_not_send_the_saved_key_elsewhere(app, client, monkeypatch):
    client.post("/api/settings/update", json={"api_endpoint": "https://saved.example/v1", "api_key": "saved-key"})
    used = []
    monkeypatch.setattr(app, "call_llm", lambda settings, *args: used.append(settings.api_key) or "ok")
    client.post("/api/settings/test_llm", json={"api_endpoint": "https://other.example/v1"})
    client.post("/api/settings/test_llm", json={})
    assert used == [None, "saved-key"]


# --- Request protection ---

def test_changes_need_a_csrf_token(client):
    assert client.post("/api/categories", json={"name": "A"}).status_code == 200
    assert client.post("/api/categories", json={"name": "B"}, headers={"X-CSRF-Token": "wrong"}).status_code == 403


def test_rate_limit_cannot_be_avoided_with_forged_headers(client):
    codes = [
        client.post("/api/settings/test_llm", json={}, headers={"X-Forwarded-For": f"192.0.2.{i}"}).status_code
        for i in range(13)
    ]
    assert codes == [200] * 12 + [429]


def test_demo_mode_blocks_sensitive_routes(app, use_auth, monkeypatch):
    use_auth(DEMO_MODE="true", DEMO_PASS="shown")
    monkeypatch.setattr(app, "DEMO_MODE", True)
    client = make_client(app, signed_in=False)
    assert client.get("/api/settings").status_code == 401
    assert client.post("/api/auth/login", json={"username": "demo", "password": "wrong"}).status_code == 403
    assert client.post("/api/auth/login", json={"username": "demo", "password": "shown"}).status_code == 200
    assert client.get("/api/settings").status_code == 200
    assert client.get("/api/settings/backup").status_code == 403
    assert client.post("/api/settings/restore", files={"file": ("x.db", b"x")}).status_code == 403
    assert client.post("/api/auth/feed-token").status_code == 403


# --- Classifier storage ---

def test_classifier_continues_identically_after_reload(app):
    rng = np.random.default_rng(0)
    vectors = rng.normal(size=(20, 384)).astype(np.float32)
    labels = [int(vector[0] > 0) for vector in vectors]
    original = app.TopicTagClassifier()
    for vector, label in zip(vectors[:10], labels[:10]):
        original.train(vector, label)
    reloaded = app.TopicTagClassifier.deserialize(original.serialize())
    for vector, label in zip(vectors[10:], labels[10:]):
        original.train(vector, label)
        reloaded.train(vector, label)
    np.testing.assert_allclose(original.clf.coef_, reloaded.clf.coef_)
    assert (original.positive_count, original.negative_count) == (reloaded.positive_count, reloaded.negative_count)


def test_classifier_never_runs_pickled_code(app, tmp_path):
    marker = tmp_path / "ran"

    class Payload:
        def __reduce__(self):
            return os.mkdir, (str(marker),)

    assert app.TopicTagClassifier.deserialize(pickle.dumps(Payload())).positive_count == 0
    assert not marker.exists()
