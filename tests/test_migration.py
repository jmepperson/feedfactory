from conftest import known_bug


def test_old_content_is_sanitized_once(app, add_article, db):
    add_article(display_body="<p>a</p><script>1</script>", scraped_content="<b onclick=x>b</b>")
    add_article("http://example.com/digest", is_generated=True,
                display_body="<li style='margin-bottom: 1rem'><a href='javascript:x'>c</a></li>")
    db("UPDATE topictag SET model_data = x'789c', positive_count = 5")
    db("PRAGMA user_version = 0")
    app.upgrade_db_schema(app.engine)
    [(body, scraped), (digest, _)] = db("SELECT display_body, scraped_content FROM cachedarticle ORDER BY id")
    assert (body, scraped) == ("<p>a</p>", "<b>b</b>")
    assert "margin-bottom" in digest and "javascript" not in digest
    assert db("PRAGMA user_version")[0][0] == app.CONTENT_VERSION

    # Content written since is already clean, so later starts leave it alone.
    db("UPDATE cachedarticle SET display_body = '<x>marker</x>' WHERE id = 1")
    app.upgrade_db_schema(app.engine)
    assert db("SELECT display_body FROM cachedarticle WHERE id = 1")[0][0] == "<x>marker</x>"


@known_bug("FF-026")
def test_added_columns_get_their_defaults(app, add_collection, db):
    add_collection()
    db("ALTER TABLE collection DROP COLUMN is_active")
    app.upgrade_db_schema(app.engine)
    assert db("SELECT is_active FROM collection")[0][0] == 1
