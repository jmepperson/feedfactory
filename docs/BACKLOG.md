# FeedFactory backlog

Full sweep of `main` at `5f3cf13` and the unmerged `security-hardening` branch, 2026-12-29.
Line numbers refer to that commit.

**Priority:** P0 = fix before the next build or deploy. P1 = data loss, broken core feature
or serious exposure. P2 = wrong behaviour with limited impact. P3 = cleanup.

**Evidence:** *Reproduced* = triggered by running the code. *Read* = found by reading only.
Reproduction used the dependency versions available on the last build date (2026-06-19) and a
stub in place of the MiniLM model. Docker, a real LLM and the Mercury parser were not run.

**Size:** S = under an hour or so, M = a focused session, L = several sessions.

## Suggested order

1. **Make it buildable and patched:** FF-001, FF-002, FF-003
2. **Safety net:** FF-040, FF-041, so the remaining fixes land with tests
3. **Login:** FF-038, with FF-022. Move it ahead of step 2 if the app turns out to be exposed
4. **Stop losing data:** FF-004 to FF-008
5. **Digests you can trust:** FF-009 to FF-014
6. **Responsiveness:** FF-015 to FF-017
7. **Reader bugs:** FF-018 to FF-023
8. **Offline mode:** FF-024, after login (it stores private data in the browser) and FF-020
9. Everything else, then the structural work (FF-044)

## Summary

| ID | Pri | Size | Item |
|---|---|---|---|
| FF-001 | P0 | S | Any fresh backend build crashes at startup |
| FF-002 | P0 | M | Next.js 15.2.4 has critical published vulnerabilities |
| FF-003 | P0 | M | Finish and merge `security-hardening` |
| FF-004 | P1 | S | Backup fails, and restore silently does nothing |
| FF-005 | P1 | M | Deletes leave orphans that attach to new articles and collections |
| FF-006 | P1 | S | Re-embedding wipes digest history and duplicates entities |
| FF-007 | P1 | S | Changing the theme erases other saved settings |
| FF-008 | P1 | S | Retention of 0 deletes every article |
| FF-009 | P1 | S | Regenerating a digest finds no articles |
| FF-010 | P1 | M | Failed digests retry every 15 minutes, invisibly |
| FF-011 | P1 | S | Late-evening schedules never run |
| FF-012 | P1 | S | Repeated triggers run the same digest in parallel |
| FF-013 | P1 | S | Digest RSS is invalid when a name contains `&` |
| FF-014 | P1 | M | Historical context retrieves the wrong articles |
| FF-015 | P1 | M | One LLM call freezes the whole API |
| FF-016 | P1 | M | Feed sync locks the database while waiting on the network |
| FF-017 | P1 | S | LLM requests over 30 seconds fail in the browser |
| FF-018 | P1 | S | Article times are off by the timezone offset |
| FF-019 | P1 | M | Retention does not stick: old articles return |
| FF-020 | P1 | M | Articles are marked read after 3 seconds |
| FF-021 | P1 | S | Topic tags learn to match everything |
| FF-022 | P1 | S | Every change fails over plain HTTP on a LAN |
| FF-023 | P2 | S | Favorites view is broken |
| FF-024 | P2 | L | Rebuild offline mode |
| FF-025 | P2 | S | One bad feed entry drops the rest of the feed |
| FF-026 | P2 | M | Upgraded databases get NULL settings |
| FF-027 | P2 | S | Vector eviction uses the strictest collection's limit for all |
| FF-028 | P2 | M | Embeddings are built from raw HTML and omit the title |
| FF-029 | P2 | S | Entity filter hides matching articles; `&` entities vanish |
| FF-030 | P2 | M | Digest quality limits |
| FF-031 | P2 | M | Listing categories and feeds loads every article |
| FF-032 | P2 | S | Invalid input returns 500 |
| FF-033 | P2 | S | Smaller UI bugs |
| FF-034 | P2 | S | Smaller backend bugs |
| FF-035 | P2 | S | Collection category is saved, then wiped |
| FF-036 | P2 | S | Environment variables override the Settings page |
| FF-037 | P2 | M | Container image and compose hardening |
| FF-038 | P1 | L | Built-in login and single sign-on |
| FF-039 | P2 | S | LLM request compatibility |
| FF-040 | P1 | M | No tests and no working linter |
| FF-041 | P1 | S | CI publishes without checking anything |
| FF-042 | P2 | S | README and pipeline docs are wrong in places |
| FF-043 | P3 | S | Repository hygiene and dead code |
| FF-044 | P3 | L | Split up `main.py` |

---

## P0: before the next build or deploy

### FF-001: Any fresh backend build crashes at startup
*Reproduced.* `requirements.txt` has no version pins (only `starlette<1.0.0`). `sqlmodel` 0.0.45
(2026-09-21) began rejecting naive datetimes, which every model here uses. On a new database
startup aborts while creating the default topic tags; on an existing one, writes containing
datetimes fail. 0.0.44 works. The image published in June is unaffected **until rebuilt**, and
any push to `main` outside the ignored paths rebuilds it.

**Fix:** cap `sqlmodel<0.0.45` now. Then pin everything with a lock file (`uv pip compile` or
`pip-tools`), and separately decide whether to move to timezone-aware datetimes.
**Done when:** two builds a month apart install identical versions and the container starts on
both an empty and an existing database.

### FF-002: Next.js 15.2.4 has critical published vulnerabilities
*Confirmed with `npm audit`:* 18 production findings, 1 critical package (`next`), 13 high. They
include remote code execution in React Server Components
([GHSA-9qr9-h5gf-34mp](https://github.com/advisories/GHSA-9qr9-h5gf-34mp)) and in image
optimization ([GHSA-2464-fhr4-w9xw](https://github.com/advisories/GHSA-2464-fhr4-w9xw)).
Applicability to this app was not tested individually, but it uses the App Router and
`next/image`.

**Fix:** upgrade to the release `npm audit` recommends (15.5.31 at time of writing). Remove
`next-pwa`, which is unused and brings in several of the high findings. Use `npm ci` in
`frontend/Dockerfile`; it currently runs `npm install` with errors hidden.
**Done when:** `npm audit --omit=dev` shows no critical or high findings and all five pages work.

### FF-003: Finish and merge `security-hardening`
The branch (3 commits, 2026-07-02) was never merged. It adds server-side HTML sanitization,
SSRF guards, API-key leak protection, rate limiting, a working backup and validated restore. It
merges cleanly into `main` at `5f3cf13`; expect a small conflict in `CLAUDE.md` with this sweep.
`main` has none of these protections today.

Gaps to close as part of the merge:

- [ ] Stored classifier models are loaded with `joblib`, which must never read untrusted data,
      yet restore accepts them from an uploaded database. Discard `topictag.model_data` on
      restore, or store plain numeric weights. *Reproduced on the branch.*
- [ ] Rows stored before the upgrade are not sanitized. Add a one-time pass over
      `display_body` and `scraped_content`.
- [ ] Source links in generated digests are not escaped (`main.py:938`, `948`). *Reproduced.*
- [ ] The image proxy serves SVG from the app's own origin. Reject SVG or send a restrictive
      `Content-Security-Policy`, and add `X-Content-Type-Options: nosniff`. *Reproduced.*
- [ ] The rate limiter trusts client-supplied IP headers. Honour them only from a configured
      proxy. *Reproduced.*
- [ ] The SSRF check resolves DNS separately from the request, and feed URLs are not checked at
      all. Decide whether internal feeds are allowed.
- [ ] Inline `data:` images are now stripped, although the scraper deliberately keeps them.
- [ ] Restore replaces the file under a live connection; see FF-004.

The branch also carries two optional follow-up plans in `docs/followups/` (CSRF redesign,
Cloudflare Access JWT verification). FF-022 and FF-038 overlap with them.

---

## P1: data safety

### FF-004: Backup fails, and restore silently does nothing
*Reproduced.*
- `GET /api/settings/backup` calls `backup_database()`, which does not exist (`main.py:4255`), so
  it returns 500. Fixed on `security-hardening`.
- Restore overwrites the database file but leaves the old write-ahead log. SQLite replays it, so
  the UI reports success and the old data remains.

**Fix:** take the branch's backup. For restore, stage the upload and swap it in at the next
startup, before the engine opens. The backup contains API keys in plain text; say so in the UI.
**Done when:** a test backs up, changes data, restores, restarts, and sees the original data.

### FF-005: Deletes leave orphans that attach to new articles and collections
*Reproduced.* Deleting a subscription removes its articles but not their embeddings, vectors,
entities or tags. SQLite then reuses the ids: a new article inherited the deleted article's
entities and was skipped by the NLP pipeline as already processed. Deleting a collection leaves
its digests and vectors, so the next collection created showed the deleted one's articles.
Affects `api_delete_subscription`, `api_delete_collection` and `demo_restore_snapshot`.

**Fix:** one shared delete helper per entity, a startup purge of existing orphans, and
`AUTOINCREMENT` ids or enforced foreign keys. Deleting a subscription also deletes its favorited
articles; decide whether that is wanted.

### FF-006: Re-embedding wipes digest history and duplicates entities
*Reproduced.* `_reembed_all_articles_task` recreates both vector tables but refills only the
reader one, so digest history retrieval is empty from then on. Every run also inserts all entities
again (3 rows became 9 after two runs). By reading: existing embeddings are deleted up front, so
a failure partway loses them, and trained tag classifiers break if the dimension changes. The
startup dimension check drops both tables in the same way.

**Fix:** rebuild `vec_articles` from `ArticleVector`, clear entities per article before NER,
reset classifiers on a dimension change, and swap tables only after success.

### FF-007: Changing the theme erases other saved settings
*Reproduced.* `POST /api/settings/update` treats missing `ui_custom_colors` and
`embed_same_as_generative` as "clear". The theme, accent and glass controls and the re-embed button
all send partial updates, so one click wipes custom colors or turns off key mirroring.

**Fix:** update only the fields present in the request.

### FF-008: Retention of 0 deletes every article
*Accepting 0 reproduced; deletion by reading.* Clearing the retention box sends `0`, and the next
hourly cleanup removes every non-favorited article. **Fix:** validate on the server (minimum 1).

---

## P1: digests

### FF-009: Regenerating a digest finds no articles
*Reproduced.* If feeds answer "304 Not Modified", the code logs "using cached entries" but has none
(`main.py:735`), so a second run produces nothing. This affects "Summarize Now" after a scheduled
run, and `all`-age collections on every run.
**Fix:** do not send conditional headers for digests, or cache each feed's parsed entries.

### FF-010: Failed digests retry every 15 minutes, invisibly
*Reproduced.* `last_run` is set only on success, so a failing digest is retried at every check until
midnight (9 attempts between 06:00 and 08:00), and the LLM may be billed each time. A quiet day
with no articles behaves the same way. One failed cluster discards the whole digest, and the UI
only shows "Pending".
**Fix:** record last attempt, status and error; back off; keep clusters that succeeded; show the
error on the collection card.

### FF-011: Late-evening schedules never run
*Reproduced.* The check runs every 15 minutes and only considers today. A 23:50 schedule checked at
23:47 and 00:02 never fires. Weekly and monthly digests are also skipped if the app is down on
their day. **Fix:** compare the last run with the most recent *due* time, or give each collection
its own cron job. Malformed times are swallowed by `except: pass`; validate them on save.

### FF-012: Repeated triggers run the same digest in parallel
*Reproduced.* Three quick clicks ran three digests and made three times the LLM calls.
**Fix:** claim `is_generating` atomically and return 409 if it is already set.

### FF-013: Digest RSS is invalid when a name contains `&`
*Reproduced* with a collection named "R&D". `save_rss_file` does not escape the collection name
and would also break on `]]>` in a body. By reading: `pubDate` is local time labelled GMT, and
item links point to `http://localhost/digest/...`, which nothing serves.
**Fix:** build the XML with a library, use real UTC, and add a public base URL setting. Fix
`pubDate` together with FF-018, because the two errors currently cancel out for digests.

### FF-014: Historical context retrieves the wrong articles
*Reproduced*, except as noted.
- In "feed" mode the query joins vectors on `ArticleEmbedding.id`, but they are keyed by article id
  (`main.py:1242`, `1256`). A search for a volcano story returned a football story.
- Similarity is computed as `1 - distance/2`, so *unrelated* articles score 0.5. The chat
  threshold of 0.40 filters almost nothing, and 0.60 is only 0.2 true cosine similarity.
- The age cutoff compares differently formatted date strings, so it can be wrong by up to a day.

**Fix:** join on `article_id`, use `1 - distance`, bind real datetimes. Existing per-collection
thresholds need converting (`new = 2 * old - 1`) to keep their behaviour.

---

## P1: responsiveness

### FF-015: One LLM call freezes the whole API
*Reproduced.* During a 6-second LLM call, an unrelated request waited 5.5 seconds. Chat, summarize,
fetch content, add feed and the connection tests are `async def` but make blocking calls, with
an LLM timeout of 180 seconds.
**Fix:** use plain `def`, or async clients. This can expose the double fetch in FF-020 as 429
errors, so fix that one first or together.

### FF-016: Feed sync locks the database while waiting on the network
*Reproduced.* `sync_all_feeds` starts a write and then waits for every feed. With one feed taking 34
seconds, marking an article read failed with a 500 after 30 seconds. Sync can also be started
from six places with no guard against overlap.
**Fix:** fetch everything first, then write in short per-feed transactions, behind a single lock.

### FF-017: LLM requests over 30 seconds fail in the browser
*Reproduced.* The Next.js rewrite proxy cuts off at 30 seconds and returns 500 while the backend
carries on (and is billed). **Fix:** raise `experimental.proxyTimeout`, and preferably stream chat
and summaries.

---

## P1: reader

### FF-018: Article times are off by the timezone offset
*Reproduced.* UTC feed times are parsed with `time.mktime`, which assumes local time. With the
example compose timezone (New York) a 10-minute-old article is dated almost 5 hours in the future.
This skews sorting, retention and the 24-hour digest window.
**Fix:** `calendar.timegm` in `parse_date` and in the digest filter, plus a one-time correction of
stored values.

### FF-019: Retention does not stick: old articles return
*Reproduced.* Cleanup deletes an old article; the next sync re-adds it if the feed still lists it,
then re-embeds and possibly re-scrapes it, indefinitely.
**Fix:** skip entries older than the retention window on insert, or keep a table of seen links.

### FF-020: Articles are marked read after 3 seconds
*Reproduced in Chromium.* The page mounts both mobile and desktop article panels. The hidden one has
zero height, so the "fits on screen" rule marks the article read after 3 seconds without
scrolling. It also fetches scraped content twice.
**Fix:** mount only the layout in use.

### FF-021: Topic tags learn to match everything
*Reproduced.* After three "yes" votes and no "no" votes, the classifier tagged 10 of 10 unrelated
texts. The "personalized" threshold counts positives only.
**Fix:** require negatives too (or sample untagged articles as negatives), and ignore repeat votes
on the same article. Also, voting on an article without an embedding reports success but does nothing.

### FF-022: Every change fails over plain HTTP on a LAN
*Reproduced in Chromium.* The CSRF cookie is always `Secure`, so at `http://<host>:3001` the browser
drops it and every write returns 403. `localhost` and HTTPS work. The `DEV_MODE` escape hatch is
undocumented. By reading: the cookie expires after 24 hours, so a tab left open can hit the same
error until its next read.
**Fix:** set `Secure` from the forwarded protocol, or adopt the origin check planned on
`security-hardening`.

---

## P2

### FF-023: Favorites view is broken
*Reproduced.* The feed list and "Mark All Read" return 500 because `favorites` is parsed as a number,
and the list defaults to unread only, so favorites you have read look missing.

### FF-024: Rebuild offline mode
*Reproduced:* offline mode has never worked in this frontend. `/sw.js` is not proxied and returns 404,
so the service worker never registers, and the failure is swallowed. **Decided 2026-12-29:** rebuild it.

Proxying the old worker is not enough. It pre-caches `/reader/categories`, which no longer exists, so
it would fail to install. It would also store every GET response without limit, including settings and
error pages, and serve stale data whenever the server takes over 3.5 seconds.

**Scope**
- [ ] Serve a new worker from the frontend (`frontend/public/sw.js` or a maintained library such as
      Serwist), delete the one in `main.py`, and remove caches left by older versions
- [ ] Cache the app shell and hashed build assets, so the app opens with no network
- [ ] Save the newest unread articles and all favorites, with their text, in IndexedDB. Use the
      "offline limit" setting for this; it currently caps every online article list at 200
      (`main.py:3343`), which must stop
- [ ] Cache images for saved articles, with a size limit
- [ ] Queue read and favorite changes made offline and replay them on reconnect. Needs endpoints that
      set a state rather than toggle it, so replays are safe
- [ ] Show offline status, last sync time and storage used. Disable what needs the server (chat,
      summaries, settings)
- [ ] Never cache settings, login or API error responses. Clear saved data on logout
- [ ] Offer a reload when a new version is deployed
- [ ] Installable app: PNG icons (the manifest icon `/static/logo.svg` returns 404 through the frontend)

**Constraint:** browsers allow service workers only over HTTPS or on `localhost`. Offline mode cannot
work at `http://<lan-ip>:3001`; say so in the README and the UI.
**Depends on:** FF-020, FF-038 (session expiry must not look like being offline).
**Done when:** a Playwright test loads the app, goes offline, reopens it, reads an article, marks it
read, reconnects, and finds the change on the server.

### FF-025: One bad feed entry drops the rest of the feed
*Reproduced.* An entry without a link stopped the feed there (1 of 3 good entries stored). A missing
title should do the same. **Fix:** handle errors per entry and fall back to `id`.

### FF-026: Upgraded databases get NULL settings
*Reproduced* by removing columns and restarting. New columns are added without defaults and only some
are backfilled. A NULL `is_active` stops scheduling; a NULL `pwa_offline_limit` makes the article
list return 500. **Fix:** derive defaults from the models, or adopt Alembic.

### FF-027: Vector eviction uses the strictest collection's limit for all
*Reproduced.* `prune_stale_vectors` ignores which collection it was called for.

### FF-028: Embeddings are built from raw HTML and omit the title
*Read.* Reader articles are embedded, entity-tagged and scored on raw HTML, wasting the model's short
input on markup. Articles with an empty body are never embedded (*reproduced*). Articles whose
embedding fails are not retried until a manual re-embed.
**Fix:** use plain text of `title + body`, and backfill missing embeddings.

### FF-029: Entity filter hides matching articles; `&` entities vanish
*Reproduced.* The API returns only six entities per article, and the browser filters on those, so
matches beyond the sixth disappear. Separately, startup deletes every entity containing `&`, such as
"AT&T", although new ones are allowed.

### FF-030: Digest quality limits
*Read.* The same story from two feeds is not deduplicated. Articles beyond the per-topic limit are
dropped by date, not relevance. Outliers are discarded without notice. The default gives the LLM only
200 characters per article, which is thin for a multi-paragraph narrative.

### FF-031: Listing categories and feeds loads every article
*Read.* Each poll loads all articles with full bodies, plus all read history, to compute counts.
Read history is never pruned. **Fix:** SQL aggregates and an index.

### FF-032: Invalid input returns 500
*Reproduced* for duplicate category or tag names and a non-numeric category id. Most routes parse raw
JSON by hand. **Fix:** Pydantic request models and uniqueness checks.

### FF-033: Smaller UI bugs
- [ ] Mobile tag browsing shows the article list twice (*reproduced*)
- [ ] Switching from Custom to Light keeps the custom background until reload (*reproduced*)
- [ ] A failed chat message disappears with no error shown (*read*)
- [ ] Leaving Settings during a re-embed loses the progress display (*read*)
- [ ] Many actions have no error handling, so a failure looks like nothing happened (*read*)

### FF-034: Smaller backend bugs
- [ ] "Total Data Dir" counts the database twice (*reproduced*)
- [ ] `Retry-After` given as a date is ignored (*read*)
- [ ] The image cache holds up to 200 images of 10 MB in memory and is not thread-safe (*read*)
- [ ] "AI Digest" can be renamed, and a second one is created on restart (*read*)
- [ ] Chat shows retrieved favorites as not favorited, and does not keep relevance order (*read*)

### FF-035: Collection category is saved, then wiped
*Read.* The create form asks for a category, but every startup clears it (`main.py:1091`). Remove the
field or stop clearing it. Renaming a collection has an API but no UI.

### FF-036: Environment variables override the Settings page
*Read.* `OPENAI_BASE_URL` and `OPENAI_API_KEY` replace saved values at each start, silently reverting
UI edits. Use them only when nothing is saved, or show the fields as locked.

### FF-037: Container image and compose hardening
*Read*, except as noted.
- [ ] Python 3.10 reached end of life in October 2026
- [ ] No root `.dockerignore`: a local build copies `.env`, `data/` and `.git` into the image
- [ ] The backend runs as root
- [ ] No health checks, and `depends_on` does not wait for readiness
- [ ] The embedding model is downloaded on first use and lost when the container is recreated
- [ ] The parser image is unpinned (`latest`)
- [ ] `BACKEND_URL` is fixed when the frontend is built; the runtime value is ignored (*reproduced*)

### FF-038: Built-in login and single sign-on (P1)
*Read.* Outside demo mode there is no login, so anyone who can reach the port has full control.
**Decided 2026-12-29:** add a login, with SSO for self-hosted (authentik, Authelia) and commercial
identity providers. The app must be safe without a proxy in front of it.

**Proposed design**
- **SSO through OpenID Connect**, authorization code flow with PKCE, configured from the issuer's
  discovery URL. One implementation covers authentik, Authelia, Keycloak, Entra ID, Okta, Auth0 and
  Google. Use a maintained library (e.g. Authlib). SAML is out of scope.
- **Local account** for installs without an identity provider: one user, Argon2 password hash, login
  rate limiting, and a command-line password reset. Can be disabled once SSO works.
- **Still single-user.** SSO decides who may enter; everyone allowed in shares the same data. Separate
  per-user data would be a much larger project.
- **Explicit allowlist** of subjects, verified emails or groups. Refuse to start SSO without one:
  otherwise, with a public provider such as Google, anyone with an account could sign in.
- **Server-side sessions:** random ID in an `HttpOnly`, `SameSite=Lax` cookie, stored hashed, with
  expiry and logout. `Secure` follows the public URL (see FF-022).
- **Deny by default.** Every backend route needs a session except a short list: login, callback,
  health check and the manifest.
- **Digest RSS** (`/feeds/*.xml`) is fetched by feed readers that cannot log in. Use a secret,
  revocable token in the URL. Existing subscribers must update their URLs; mention it in release notes.
- **Configuration by environment variable:** issuer, client ID, client secret, allowlist and
  `PUBLIC_URL` (needed for the callback, also used by FF-013). The secret stays out of the database
  because backups include it.
- **Upgrade path:** an install with no login configured shows a setup page that requires a one-time
  code from the server log, so a stranger cannot claim it first. `AUTH_MODE=none` is an explicit
  opt-out for deployments behind a proxy, and logs a warning at startup.
- Rebuild the demo login on the same sessions; its cookie is currently a fixed value derived from the
  demo credentials.

**Order:** (1) sessions, local account, deny by default, feed tokens; (2) OIDC; (3) setup guides.
Trusting identity headers from a proxy is left out: it is easy to misconfigure, and OIDC covers
the same providers. The Cloudflare Access check planned on `security-hardening` stays optional.
**Done when:** a test walks every registered route and confirms it rejects anonymous requests unless
listed as public; login is tested end to end against real authentik and Authelia containers and
one commercial provider; a user outside the allowlist is refused; restore does not revive old sessions.

### FF-039: LLM request compatibility
*Read.* Requests always send `max_tokens` and `temperature`, which some newer models reject, and an
empty response crashes the caller. Chat sends its history as one block of text instead of separate
messages.

### FF-042: README and pipeline docs are wrong in places
- [ ] Images: docs and `compose.yml.example` use `ghcr.io/jme-sds/...`, which could not be pulled
      anonymously. CI publishes to `ghcr.io/jmepperson/...`, and only as `:main`, not `:latest`
- [ ] Quick start omits copying `compose.yml.example`, so `docker compose up` fails
- [ ] `DEMO_MODE`, `DEMO_USER`, `DEMO_PASS` and `HF_TOKEN` are documented but not passed by the
      example compose file
- [ ] Say that there is no login yet and the app must not be exposed directly (until FF-038)
- [ ] Offline reading is advertised but does not work (until FF-024)
- [ ] `HF_TOKEN` is the fallback LLM key, not a model download token
- [ ] The demo account is described as read-only; it is not
- [ ] K-means is gone; clustering is HDBSCAN only
- [ ] Focus keywords exclude non-matching articles; they do not "bias" clustering
- [ ] Local development needs `/app/data` and `BACKEND_URL` (see `AGENTS.md`)
- [ ] `DIGEST_PIPELINE.md` line references have drifted; refer to function names instead

---

## Engineering foundations

### FF-040: No tests and no working linter (P1)
There are no tests. `npm run lint` opens a setup prompt because ESLint was never configured
(*reproduced*). **Fix:** make the data directory configurable (it is hard-coded to `/app/data`), add
`pytest` with a temporary database, local HTTP feeds and stubbed LLM and embeddings, then turn the
reproductions above into regression tests. Add ESLint and `ruff`.

### FF-041: CI publishes without checking anything (P1)
Pushes to `main` build and publish directly. **Fix:** on pull requests run tests, `tsc`, lint, the
frontend build and a container start check; publish only after they pass. Add version tags so there is
something to roll back to, and Dependabot or Renovate.

### FF-043: Repository hygiene and dead code (P3)
- [ ] `__pycache__/*.pyc` and `frontend/next-env.d.ts` are tracked
- [ ] `.gitignore` anchors `/.next/` to the root, so `frontend/.next/` shows as untracked
- [ ] Unused Python packages: `gradio_client`, `Jinja2`. Imported but undeclared: `numpy`, `joblib`
- [ ] Unused npm packages: `next-pwa`, `clsx`, `tailwind-merge`, `class-variance-authority`
- [ ] Dead code: `PersonalTag` and `ArticlePersonalTag` tables, `heuristic_tag`, HTMX leftovers,
      the `/status.json` client (no such route), a duplicate `getCsrfToken` in `store.ts`

### FF-044: Split up `main.py` (P3)
Models, migration, sync, NLP, digests, chat and roughly 80 routes share one file. Split it by area
once tests exist, not before.

---

## Decisions needed

1. **Internal feeds (FF-003):** should feeds on private addresses be allowed?
2. **Collection categories (FF-035):** keep or drop?
3. **Favorites (FF-005):** keep favorited articles when their feed is deleted?

**Decided 2026-12-29:** rebuild offline mode (FF-024); add a built-in login with SSO (FF-038).
