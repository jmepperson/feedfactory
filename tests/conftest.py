"""Shared fixtures.

Every test gets an empty database in a temporary directory. Nothing reaches the internet: feeds
come from a local HTTP server, and the embedding model and the LLM are replaced with stand-ins.
"""
import hashlib
import http.server
import logging
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import types
from email.utils import formatdate
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np
import pytest

DATA_DIR = tempfile.mkdtemp(prefix="feedfactory-tests-")
os.environ["DATA_DIR"] = DATA_DIR
for _name in [n for n in os.environ if n.startswith("OIDC_")] + [
    "AUTH_MODE", "PASSWORD_LOGIN", "PUBLIC_URL", "SESSION_DAYS", "DEMO_MODE",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "PRIVATE_FEED_HOSTS",
]:
    os.environ.pop(_name, None)
# The SSRF tests need direct connections, not a proxy that resolves names itself.
for _name in ("http_proxy", "https_proxy", "all_proxy"):
    os.environ.pop(_name, None)
    os.environ.pop(_name.upper(), None)

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # main.py mounts ./static
sys.path.insert(0, str(ROOT))


class FakeSentenceTransformer:
    """Deterministic embeddings: texts that share words are similar, others are not."""

    def __init__(self, *args, **kwargs):
        pass

    def encode(self, texts, **kwargs):
        rows = []
        for text in texts:
            vector = np.zeros(384, dtype=np.float32)
            for word in re.findall(r"[a-z0-9]+", text.lower()):
                digest = int(hashlib.md5(word.encode()).hexdigest(), 16)
                vector[digest % 384] += 1 if (digest >> 20) & 1 else -1
            norm = np.linalg.norm(vector)
            rows.append(vector / norm if norm else vector)
        return np.array(rows)


# Replaced before main is imported, so the tests need neither torch nor a model download.
_stub = types.ModuleType("sentence_transformers")
_stub.SentenceTransformer = FakeSentenceTransformer
sys.modules["sentence_transformers"] = _stub

import auth as auth_module  # noqa: E402
import main as app_module  # noqa: E402

logging.getLogger("FeedFactory").setLevel(logging.CRITICAL)


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(DATA_DIR, ignore_errors=True)


def known_bug(backlog_id: str):
    """Mark a test for an open backlog item.

    The test describes the correct behaviour and is expected to fail. Once the bug is fixed it
    passes, which strict mode reports as a failure: remove the marker in the same change.
    """
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=f"{backlog_id}: see docs/BACKLOG.md")


def clear_data_dir():
    app_module.engine.dispose()
    for entry in os.scandir(DATA_DIR):
        shutil.rmtree(entry.path) if entry.is_dir() else os.remove(entry.path)


def clear_caches():
    for cache in (
        app_module._feed_backoff, app_module._scrape_last_fetched, app_module._tag_embedding_cache,
        app_module._topic_clf_cache, app_module._rate_limit_buckets, app_module._active_batch_scrapes,
        app_module._IMAGE_CACHE, app_module._IMAGE_CACHE_ORDER,
    ):
        cache.clear()


@pytest.fixture
def app(monkeypatch, use_auth):
    """The main module with an empty, initialized database. Background jobs do not run."""
    clear_data_dir()
    clear_caches()
    use_auth()
    monkeypatch.setattr(app_module, "PRIVATE_FEED_HOSTS", frozenset({"127.0.0.1"}))
    monkeypatch.setattr(app_module, "call_llm", lambda settings, message, prompt: "Generated text.")
    app_module.SQLModel.metadata.create_all(app_module.engine)
    app_module.upgrade_db_schema(app_module.engine)
    with app_module.Session(app_module.engine) as session:
        app_module._recreate_vec_tables(session, 384)
        app_module.get_settings(session)
        session.add(app_module.Category(name="AI Digest"))
        session.commit()
    return app_module


PASSWORD = "correct horse battery"


@pytest.fixture
def use_auth(monkeypatch):
    """Switch to a login configuration given as environment variables."""
    def use(**env):
        auth = auth_module.Auth(auth_module.Config.from_env(env), f"{DATA_DIR}/auth.db")
        auth.start()
        monkeypatch.setattr(app_module, "AUTH", auth)
        return auth
    return use


def make_client(app, base_url="https://testserver", signed_in=True):
    from fastapi.testclient import TestClient

    client = TestClient(app.app, base_url=base_url, raise_server_exceptions=False)
    client.get("/api/auth/status")
    client.headers["X-CSRF-Token"] = client.cookies.get("csrf_token") or ""
    if signed_in:
        login = {"username": "owner", "password": PASSWORD}
        if app.AUTH.setup_required():
            response = client.post("/api/auth/setup", json={**login, "code": app.AUTH.setup_code})
        else:
            response = client.post("/api/auth/login", json=login)
        assert response.status_code == 200, response.text
    return client


@pytest.fixture
def client(app):
    return make_client(app)


@pytest.fixture
def db(app):
    """Run one SQL statement and return its rows."""
    def run(sql, **params):
        with app.Session(app.engine) as session:
            result = session.execute(app.text(sql), params)
            rows = result.fetchall() if result.returns_rows else []
            session.commit()
            return rows
    return run


@pytest.fixture
def count(db):
    return lambda table: db(f"SELECT COUNT(*) FROM {table}")[0][0]


class FeedServer:
    """A local web server. Assign a function, or RSS items, to a path."""

    def __init__(self):
        routes = self.routes = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                status, headers, body = routes[self.path.split("?")[0]](self)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def feed(self, path, items):
        self.routes[path] = lambda request: (200, {}, rss(items))
        return self.url + path


def rss(items) -> bytes:
    body = "".join(
        "<item>" + "".join(f"<{tag}>{escape(value)}</{tag}>" for tag, value in item.items()) + "</item>"
        for item in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>{body}</channel></rss>'.encode()


def item(name, age_seconds=3600, description=None, **overrides):
    return {
        "title": f"Title {name}",
        "link": f"http://example.com/{name}",
        "description": description or f"body words number {name}",
        "pubDate": formatdate(time.time() - age_seconds),
        **overrides,
    }


@pytest.fixture
def feeds():
    server = FeedServer()
    yield server
    server.server.shutdown()
    server.server.server_close()


@pytest.fixture
def subscribe(app):
    """Add a subscription directly, without the background sync the API starts."""
    def add(url, **fields):
        with app.Session(app.engine) as session:
            subscription = app.Subscription(url=url, title="Feed", **fields)
            session.add(subscription)
            session.commit()
            return subscription.id
    return add


@pytest.fixture
def add_article(app):
    def add(link="http://example.com/a", process=False, **fields):
        values = {
            "ui_id": link, "feed_id": "sub_1", "title": "Title", "display_body": "body", "published": time.time(),
            "source_title": "Feed", "source_color": "#ffffff", "is_generated": False, **fields,
        }
        with app.Session(app.engine) as session:
            article = app.CachedArticle(link=link, **values)
            session.add(article)
            session.commit()
            if process:
                app.process_article_nlp_batch([article], session)
            return article.id
    return add


@pytest.fixture
def add_collection(client):
    def add(url=None, name="News", slug="news"):
        collection_id = client.post("/api/collections", json={"name": name, "slug": slug}).json()["id"]
        if url:
            client.post(f"/api/collections/{collection_id}/feeds", json={"url": url})
        return collection_id
    return add
