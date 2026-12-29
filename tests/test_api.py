import asyncio
import os
import time

import httpx2
import pytest

from conftest import DATA_DIR, known_bug, make_client


@pytest.mark.parametrize("path", [
    "/api/auth/status", "/api/categories", "/api/subscriptions", "/api/subscriptions/export.opml",
    "/api/articles", "/api/entities/popular", "/api/collections", "/api/settings", "/api/settings/topic-tags",
    "/api/settings/embedding-stats", "/api/settings/system-stats", "/api/chat/conversations", "/manifest.json",
])
def test_pages_load_their_data(client, add_article, path):
    add_article(process=True)
    assert client.get(path).status_code == 200


def test_reading_and_favoriting(client, add_article):
    add_article("http://example.com/a")

    def state_after(action):
        assert client.post(f"/api/articles/{action}", json={"url": "http://example.com/a"}).is_success
        [article] = client.get("/api/articles").json()
        return article["is_read"], article["is_favorited"]

    assert state_after("mark_read") == (True, False)
    assert state_after("favorite") == (False, True)  # favoriting deliberately marks as unread
    assert state_after("mark_read") == (True, True)
    assert state_after("unfavorite")[1] is False


@known_bug("FF-023")
def test_favorites_feed_list(client, add_article, db):
    add_article("http://example.com/a")
    client.post("/api/articles/favorite", json={"url": "http://example.com/a"})
    assert client.get("/api/categories/favorites/feeds").status_code == 200


@known_bug("FF-007")
def test_partial_settings_update_keeps_the_rest(client):
    colors = '{"fg":"#ffffff"}'
    client.post("/api/settings/update", json={"ui_custom_colors": colors})
    client.post("/api/settings/update", json={"ui_theme": "light"})
    assert client.get("/api/settings").json()["ui_custom_colors"] == colors


@known_bug("FF-008")
def test_retention_must_be_at_least_a_day(client):
    client.post("/api/settings/update", json={"retention_unread_days": 0})
    assert client.get("/api/settings").json()["retention_unread_days"] >= 1


@known_bug("FF-032")
def test_duplicate_category_name_is_a_client_error(client):
    first = client.post("/api/categories", json={"name": "A"}).json()["id"]
    client.post("/api/categories", json={"name": "B"})
    assert 400 <= client.patch(f"/api/categories/{first}", json={"name": "B"}).status_code < 500


@known_bug("FF-032")
def test_invalid_category_id_is_a_client_error(client):
    assert 400 <= client.get("/api/articles?category_id=abc").status_code < 500


@known_bug("FF-034")
def test_storage_total_counts_each_file_once(client):
    storage = client.get("/api/settings/system-stats").json()["storage"]
    actual = sum(os.path.getsize(os.path.join(folder, name))
                 for folder, _, names in os.walk(DATA_DIR) for name in names)
    assert storage["data_dir_bytes"] <= actual * 1.5


@known_bug("FF-022")
def test_changes_work_over_plain_http(app):
    """Browsers drop Secure cookies on plain HTTP, so the token must not be marked Secure there."""
    cookie = make_client(app, "http://nas:3001").get("/api/auth/status", headers={"Cookie": ""}).headers["set-cookie"]
    assert "secure" not in cookie.lower()


@known_bug("FF-015")
def test_llm_calls_do_not_block_other_requests(app, client, monkeypatch):
    monkeypatch.setattr(app, "call_llm", lambda *args: time.sleep(1) or "Text.")
    headers = {"X-CSRF-Token": client.headers["X-CSRF-Token"],
               "Cookie": f"csrf_token={client.headers['X-CSRF-Token']}"}

    async def run():
        transport = httpx2.ASGITransport(app=app.app)
        async with httpx2.AsyncClient(transport=transport, base_url="https://testserver", headers=headers) as http:
            summary = asyncio.create_task(http.post("/api/articles/summarize", json={"text": "long enough text"}))
            started = time.monotonic()  # includes the pause: a blocked server delays that too
            await asyncio.sleep(0.05)
            await http.get("/api/auth/status")
            waited = time.monotonic() - started
            return waited, (await summary).status_code

    waited, status = asyncio.run(run())
    if status != 200:
        raise RuntimeError(f"summarize returned {status}")
    assert waited < 0.5
