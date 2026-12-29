from conftest import known_bug

UNRELATED = ["football goal", "butter oven", "election senate", "quantum physics", "stock market crash",
             "movie star", "rain today", "tax law", "python code", "dog show"]


def test_entities_are_deduplicated(app):
    pairs = [("John Doe", "PERSON"), ("Doe", "PERSON"), ("john doe", "PERSON"), ("Paris", "GPE")]
    assert sorted(app.deduplicate_entities(pairs)) == [("John Doe", "PERSON"), ("Paris", "GPE")]


@known_bug("FF-021")
def test_a_few_yes_votes_do_not_tag_everything(app, client, add_article, db):
    article = add_article(display_body="volcano lava eruption iceland", process=True)
    for _ in range(3):
        client.post("/api/personal-tags/train", json={"article_id": article, "tag_name": "Volcanoes", "label": 1})
    tag = db("SELECT id FROM topictag WHERE name = 'Volcanoes'")[0][0]
    with app.Session(app.engine) as session:
        classifier = app._load_topic_clf(tag, session)
    assert sum(classifier.predict(vector) for vector in app.embed_texts(UNRELATED)) <= 2


@known_bug("FF-028")
def test_articles_without_a_body_are_embedded_by_title(add_article, count):
    add_article(title="Volcano erupts in Iceland", display_body="", process=True)
    assert count("articleembedding") == 1


@known_bug("FF-029")
def test_entity_filter_returns_the_matching_entity(client, add_article, db):
    article = add_article()
    for i in range(9):
        db("INSERT INTO articleentity (article_id, entity_text, entity_label) VALUES (:a, :t, 'ORG')",
           a=article, t=f"Company {i}")
    [found] = client.get("/api/articles", params={"entity_text": "Company 8"}).json()
    assert "Company 8" in [entity["text"] for entity in found["entities"]]


@known_bug("FF-029")
def test_entities_with_an_ampersand_survive_a_restart(app, add_article, db):
    article = add_article()
    db("INSERT INTO articleentity (article_id, entity_text, entity_label) VALUES (:a, 'AT&T', 'ORG')", a=article)
    app.upgrade_db_schema(app.engine)
    assert db("SELECT entity_text FROM articleentity")
