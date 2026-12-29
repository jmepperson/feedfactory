"""Backup, restore and start-up, using the application's real start-up sequence."""
import os
import sqlite3

import pytest

from conftest import DATA_DIR, clear_data_dir, make_client


@pytest.fixture
def start(app, monkeypatch):
    """Start the application on whatever is in the data directory, like a container start."""
    monkeypatch.setattr(app, "sync_all_feeds", lambda: None)
    monkeypatch.setattr(app, "cleanup_old_articles", lambda: None)
    clear_data_dir()
    running = []

    def stop():
        while running:
            running.pop().__exit__(None, None, None)
        app.engine.dispose()

    def run():
        stop()
        with_startup = make_client(app, signed_in=False)
        with_startup.__enter__()
        running.append(with_startup)
        return make_client(app)

    yield run
    stop()


def category_names(client):
    return {category["name"] for category in client.get("/api/categories").json()["categories"]}


def upload(client, content):
    return client.post("/api/settings/restore", files={"file": ("backup.db", content)})


def edit(content, tmp_path, *statements):
    path = tmp_path / "edited.db"
    path.write_bytes(content)
    db = sqlite3.connect(path)
    for statement, *params in statements:
        db.execute(statement, params)
    db.commit()
    db.close()
    return path.read_bytes()


def test_starts_on_empty_and_existing_data(start):
    assert "AI Digest" in category_names(start())
    assert "AI Digest" in category_names(start())


def test_backup_and_restore(start, tmp_path):
    client = start()
    client.post("/api/settings/update", json={"api_key": "SECRET-KEY"})
    client.post("/api/categories", json={"name": "Before"})
    backup = client.get("/api/settings/backup").content
    assert b"SECRET-KEY" not in backup
    assert b"argon2" not in backup, "backups contain no login data"

    client.post("/api/categories", json={"name": "After"})
    assert upload(client, backup).status_code == 200
    assert "After" in category_names(client), "nothing changes until the restart"

    names = category_names(start())
    assert "Before" in names and "After" not in names

    db = sqlite3.connect(f"{DATA_DIR}/database.db")
    assert db.execute("SELECT api_key FROM globalsettings").fetchone() == ("SECRET-KEY",)
    db.close()
    [previous] = [f for f in os.listdir(DATA_DIR) if "pre-restore" in f and not f.endswith(("-wal", "-shm"))]
    db = sqlite3.connect(f"{DATA_DIR}/{previous}")
    assert db.execute("SELECT 1 FROM category WHERE name = 'After'").fetchone()
    db.close()


def test_restore_rejects_bad_files(start, tmp_path):
    client = start()
    backup = client.get("/api/settings/backup").content
    trigger = "CREATE TRIGGER t AFTER INSERT ON category BEGIN DELETE FROM category; END"
    for content in (
        b"not a database",
        backup[:8192] + b"\xff" * (len(backup) - 8192),
        edit(backup, tmp_path, (trigger,)),
        edit(backup, tmp_path, ("DROP TABLE cachedarticle",)),
    ):
        assert upload(client, content).status_code == 400
    assert not [f for f in os.listdir(DATA_DIR) if f.endswith((".upload", ".restore-pending"))]


def test_restored_content_is_sanitized(start, tmp_path):
    client = start()
    content = edit(
        client.get("/api/settings/backup").content, tmp_path,
        ("INSERT INTO cachedarticle (ui_id, feed_id, link, title, display_body, scraped_content, published, source_title,"
         " source_color, is_generated, added_at) VALUES ('1', 'sub_1', 'l', 't', '<p>a</p><script>1</script>',"
         " '<p>b<img src=x onerror=1></p>', 0, 's', '#fff', 0, '2026-01-01 00:00:00')",),
        ("UPDATE topictag SET model_data = ?, positive_count = 5", b"\x80\x04old pickle"),
        ("PRAGMA user_version = 99",),
    )
    assert upload(client, content).status_code == 200
    start()
    db = sqlite3.connect(f"{DATA_DIR}/database.db")
    assert db.execute("SELECT display_body, scraped_content FROM cachedarticle").fetchone() == (
        "<p>a</p>", '<p>b<img src="x"></p>')
    assert not db.execute("SELECT 1 FROM topictag WHERE model_data IS NOT NULL OR positive_count > 0").fetchone()
    db.close()
