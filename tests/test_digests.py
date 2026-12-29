import datetime
import threading
import time
import types
import xml.etree.ElementTree as ET

import numpy as np
import pytest

from conftest import DATA_DIR, item, known_bug


@pytest.fixture
def llm_calls(app, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "call_llm", lambda settings, message, prompt: calls.append(message) or "Text.")
    monkeypatch.setattr(app, "sync_all_feeds", lambda: None)  # started in a thread after each digest
    return calls


def test_digest_is_generated_and_imported(app, feeds, add_collection, db, monkeypatch):
    sync = app.sync_all_feeds
    monkeypatch.setattr(app, "sync_all_feeds", lambda: None)
    collection = add_collection(feeds.feed("/f", [
        item(f"volcano{i}", description=f"volcano eruption lava iceland {i}") for i in range(3)]))
    app.generate_digest_for_collection(collection)
    sync()
    [(title, body, category)] = db(
        "SELECT a.title, a.display_body, c.name FROM cachedarticle a JOIN category c ON c.id = a.category_id")
    assert title == "Generated text."
    assert "Sources:" in body and "http://example.com/volcano0" in body
    assert category == "AI Digest"
    assert db("SELECT last_run, is_generating FROM collection")[0][0] is not None


def test_digest_links_are_escaped(app, feeds, add_collection, llm_calls):
    link = "http://example.com/'onmouseover='alert(1)"
    app.generate_digest_for_collection(add_collection(feeds.feed("/f", [item("a", link=link)])))
    with open(f"{DATA_DIR}/feeds/news.xml") as f:
        assert "'onmouseover=" not in f.read()


@known_bug("FF-009")
def test_regenerating_works_when_feeds_are_unchanged(app, feeds, add_collection, llm_calls):
    from conftest import rss

    def feed(request):
        if request.headers.get("If-None-Match") == '"1"':
            return 304, {}, b""
        return 200, {"ETag": '"1"'}, rss([item("a")])

    feeds.routes["/f"] = feed
    collection = add_collection(feeds.url + "/f")
    app.generate_digest_for_collection(collection)
    first = len(llm_calls)
    assert first
    app.generate_digest_for_collection(collection)
    assert len(llm_calls) == 2 * first


@known_bug("FF-012")
def test_repeated_triggers_run_one_digest(app, client, feeds, add_collection, monkeypatch):
    collection = add_collection(feeds.feed("/f", [item("a")]))
    started, release = [], threading.Event()

    def slow(*args):
        started.append(1)
        release.wait(10)
        return None

    monkeypatch.setattr(app, "fetch_external_feed", slow)
    before = set(threading.enumerate())
    for _ in range(3):
        client.post(f"/api/collections/{collection}/trigger")
    deadline = time.time() + 2
    while len(started) < 3 and time.time() < deadline:
        time.sleep(0.02)
    release.set()
    for thread in set(threading.enumerate()) - before:
        thread.join(10) if thread is not threading.current_thread() else None
    assert len(started) == 1


@known_bug("FF-013")
def test_feed_is_valid_xml_when_the_name_has_an_ampersand(app, feeds, add_collection, llm_calls):
    app.generate_digest_for_collection(add_collection(feeds.feed("/f", [item("a")]), name="R&D"))
    try:
        title = ET.parse(f"{DATA_DIR}/feeds/news.xml").findtext("channel/title")
    except ET.ParseError:
        title = None
    assert title == "R&D Digest"


# --- Schedule ---

@pytest.fixture
def run_schedule(app, add_collection, monkeypatch, db):
    """Run the checker at the given times and return how often a digest started."""
    collection = add_collection()

    def run(schedule, ticks, last_run, succeed=True):
        started = []

        def generate(collection_id):
            started.append(collection_id)
            if succeed:
                db("UPDATE collection SET last_run = :now", now=str(Clock.current))

        class InlineThread:
            def __init__(self, target, args):
                self.start = lambda: target(*args)

        class Clock(datetime.datetime):
            current = None

            @classmethod
            def now(cls, tz=None):
                return cls.current

        db("UPDATE collection SET schedule_time = :time, last_run = :last_run WHERE id = :id",
           time=schedule, last_run=last_run, id=collection)
        with monkeypatch.context() as patch:
            patch.setattr(app, "generate_digest_for_collection", generate)
            patch.setattr(app, "datetime", types.SimpleNamespace(datetime=Clock, timedelta=datetime.timedelta))
            patch.setattr(threading, "Thread", InlineThread)
            for tick in ticks:
                Clock.current = Clock(*tick)
                app.scheduled_checker()
        return len(started)

    return run


def test_schedule_runs_once_a_day(run_schedule):
    ticks = [(2026, 1, day, hour, 0) for day in (5, 6) for hour in range(24)]
    assert run_schedule("06:00", ticks, "2026-01-04 06:00:00.000000") == 2


@known_bug("FF-011")
def test_late_evening_schedule_runs(run_schedule):
    ticks = [(2026, 1, 5, 23, 47), (2026, 1, 6, 0, 2)]
    assert run_schedule("23:50", ticks, "2026-01-04 23:55:00.000000") == 1


@known_bug("FF-010")
def test_failing_digest_is_not_retried_at_every_check(run_schedule):
    ticks = [(2026, 1, 5, 6 + quarter // 4, 15 * (quarter % 4)) for quarter in range(9)]
    assert run_schedule("06:00", ticks, "2026-01-04 06:05:00.000000", succeed=False) <= 3


# --- Historical context and vectors ---

@known_bug("FF-014")
def test_feed_mode_context_finds_the_matching_article(app, add_article, add_collection, db):
    collection = add_collection()
    stories = {"Volcano": "volcano lava eruption iceland", "Football": "football goal striker league",
               "Cooking": "recipe butter flour oven"}
    skipped = add_article("http://example.com/skipped")  # shifts article ids away from embedding ids
    assert skipped == 1
    for title, body in stories.items():
        add_article(f"http://example.com/{title}", title=title, display_body=body, process=True,
                    added_at=datetime.datetime(2020, 1, 1))
    query = app.embed_texts([stories["Volcano"]])[0]
    found = app.retrieve_historical_context(query, collection, 1, 0.0, search_space="feed")
    assert [result["title"] for result in found] == ["Volcano"]


@known_bug("FF-027")
def test_pruning_respects_each_collections_limit(app, add_collection, count, db):
    long = add_collection()
    add_collection(name="B", slug="b")
    db("UPDATE collection SET rag_eviction_days = CASE id WHEN :id THEN 150 ELSE 30 END", id=long)
    with app.Session(app.engine) as session:
        session.add(app.ArticleVector(
            collection_id=long, title="t", content="", url="u", embedding=b"",
            last_retrieved_at=datetime.datetime.now() - datetime.timedelta(days=60)))
        session.commit()
    app.run_nightly_prune()
    assert count("articlevector") == 1


@known_bug("FF-006")
def test_reembedding_keeps_history_and_entities(app, add_article, add_collection, count):
    collection = add_collection()
    add_article(display_body="Barack Obama visited Microsoft in Paris", process=True)
    app._store_article_vectors(
        [{"title": "h", "text": "x", "link": "h", "timestamp": datetime.datetime.now()}],
        np.array(app.embed_texts(["history"])), collection)
    before = [count(table) for table in ("articleentity", "vec_articles")]
    assert all(before)
    app._reembed_all_articles_task()
    assert [count(table) for table in ("articleentity", "vec_articles")] == before


@known_bug("FF-005")
def test_deleting_a_collection_removes_everything_it_owned(app, client, feeds, add_collection, count, monkeypatch):
    sync = app.sync_all_feeds
    monkeypatch.setattr(app, "sync_all_feeds", lambda: None)
    collection = add_collection(feeds.feed("/f", [item("a")]))
    app.generate_digest_for_collection(collection)
    sync()
    client.delete(f"/api/collections/{collection}")
    assert [count(table) for table in ("cachedarticle", "articlevector", "vec_articles")] == [0, 0, 0]
