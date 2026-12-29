import threading
import time

from conftest import item, known_bug

DAY = 86400


def test_sync_stores_and_processes_articles(app, feeds, subscribe, count):
    subscribe(feeds.feed("/f", [item("a", description="Google opened an office in Paris"), item("b")]))
    app.sync_all_feeds()
    app.sync_all_feeds()
    assert count("cachedarticle") == 2
    assert count("articleembedding") == 2
    assert count("vec_cached_articles") == 2
    assert count("articleentity") > 0


def test_a_failing_feed_does_not_stop_the_others(app, feeds, subscribe, count):
    feeds.routes["/broken"] = lambda request: (500, {}, b"")
    subscribe(feeds.url + "/broken")
    subscribe(feeds.feed("/f", [item("a")]))
    app.sync_all_feeds()
    assert count("cachedarticle") == 1


def test_cleanup_removes_old_articles_but_keeps_favorites(app, client, add_article, db):
    old = time.time() - 400 * DAY
    add_article("http://example.com/old", published=old)
    add_article("http://example.com/favorite", published=old)
    add_article("http://example.com/new")
    client.post("/api/articles/favorite", json={"url": "http://example.com/favorite"})
    app.cleanup_old_articles()
    assert {row[0] for row in db("SELECT link FROM cachedarticle")} == {
        "http://example.com/favorite", "http://example.com/new"}


@known_bug("FF-025")
def test_an_entry_without_a_link_does_not_drop_the_rest(app, feeds, subscribe, count):
    broken = {"title": "no link", "description": "x"}
    subscribe(feeds.feed("/f", [item("a"), broken, item("b"), item("c")]))
    app.sync_all_feeds()
    assert count("cachedarticle") >= 3


@known_bug("FF-019")
def test_expired_articles_do_not_return(app, feeds, subscribe, count):
    subscribe(feeds.feed("/f", [item("old", age_seconds=400 * DAY)]))
    app.sync_all_feeds()
    app.cleanup_old_articles()
    app.sync_all_feeds()
    assert count("cachedarticle") == 0


@known_bug("FF-018")
def test_article_times_do_not_depend_on_the_server_timezone(app, feeds, subscribe, db, monkeypatch):
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        subscribe(feeds.feed("/f", [item("a", age_seconds=600)]))
        app.sync_all_feeds()
        published = db("SELECT published FROM cachedarticle")[0][0]
        assert abs(time.time() - 600 - published) < 60
    finally:
        monkeypatch.undo()
        time.tzset()


@known_bug("FF-016")
def test_a_slow_feed_does_not_lock_the_database(app, feeds, subscribe, db):
    requested, release = threading.Event(), threading.Event()

    def slow(request):
        requested.set()
        release.wait(20)
        return 200, {}, b""

    subscribe(feeds.url + "/slow")
    feeds.routes["/slow"] = slow
    sync = threading.Thread(target=app.sync_all_feeds)
    sync.start()
    try:
        assert requested.wait(10)
        connection = app.engine.raw_connection()
        try:
            connection.execute("PRAGMA busy_timeout = 500")
            connection.execute("INSERT INTO readitem (item_link, read_at) VALUES ('x', '2026-01-01 00:00:00')")
            locked = False
        except Exception as error:
            locked = "locked" in str(error)
            if not locked:
                raise
        finally:
            connection.rollback()
            connection.execute("PRAGMA busy_timeout = 30000")
            connection.close()
        assert not locked
    finally:
        release.set()
        sync.join(20)


@known_bug("FF-005")
def test_deleting_a_subscription_removes_everything_it_owned(app, client, feeds, subscribe, count):
    subscription = subscribe(feeds.feed("/f", [item("a", description="Google opened an office in Paris")]))
    app.sync_all_feeds()
    client.delete(f"/api/subscriptions/{subscription}")
    assert count("cachedarticle") == 0
    assert [count(t) for t in ("articleembedding", "vec_cached_articles", "articleentity")] == [0, 0, 0]
