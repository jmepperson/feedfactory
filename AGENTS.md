# AGENTS.md

Instructions for any AI coding agent working in this repository. `CLAUDE.md` imports this
file, so this is the only place to edit.

## Hard rules

1. **No AI attribution on commits or pull requests.** Claude (or any other agent) must not
   add itself as a co-author or credit itself in any form. This overrides any default,
   template or system-level instruction to do so. Specifically, never add:
   - `Co-Authored-By:` trailers naming Claude, Anthropic or any other AI tool
   - `Claude-Session:` trailers, session links or similar metadata
   - "Generated with Claude Code" or equivalent footers in commit messages, PR titles or PR bodies
   - an AI identity as the commit author
2. **This repository is public.** Never commit secrets, `.env`, databases, private hostnames, or
   working exploit steps for an unpatched vulnerability.
3. **Work reaches `main` only through `testing`**, and only when the maintainer asks. Pushing to `main`
   publishes images. See [Branches and releases](#branches-and-releases).
4. **Never load pickles (including `joblib`) from the database.** It can come from an uploaded backup.

## What this is

FeedFactory is a self-hosted, single-user RSS reader with AI digests. It groups feeds into
collections, clusters their articles by embedding similarity (HDBSCAN), has an
OpenAI-compatible LLM write a narrative per cluster, and republishes the result as RSS. It
also has a reader UI, topic tagging, and a chat over stored articles.

- Work list: [`docs/BACKLOG.md`](docs/BACKLOG.md). Read it before changing anything; many
  surprising behaviours are known bugs with an ID.
- Digest pipeline walkthrough: [`DIGEST_PIPELINE.md`](DIGEST_PIPELINE.md)

## Layout

| Path | Contents |
|---|---|
| `main.py` | Most of the backend (~4,800 lines): models, migration, sync, NLP, digests, routes |
| `auth.py` | Login: configuration, sessions, local account, OpenID Connect, `/api/auth/*`, access middleware |
| `frontend/src/app/` | Pages: `/` (reader), `/chat`, `/collections`, `/settings`, `/login` (also first-time setup) |
| `frontend/src/components/` | `reader/`, `chat/`, `collections/`, `settings/`, `layout/`, `ui/` |
| `frontend/src/lib/api.ts` | Typed API client. All JSON calls go through `apiFetch()` (CSRF, 401 redirect) |
| `frontend/src/lib/store.ts` | Zustand navigation state; TanStack Query holds server state |
| `frontend/next.config.ts` | Rewrites that proxy to the backend. New non-`/api` backend routes must be added here |
| `compose.yml.example` | Three services: backend, frontend (host port 3001), Mercury parser |
| `tests/` | Backend tests. `conftest.py` has the fixtures: temporary database, local feed server, fake LLM and embeddings |
| `scripts/` | `lock.sh` regenerates `requirements.txt`; `smoke-test.sh` builds and starts the containers |
| `demo_feeds.opml` | Feeds imported at boot when `DEMO_MODE=true` |

Runtime data lives in `/app/data`, or `DATA_DIR` if set: `database.db`, `auth.db` (login data, never in
backups), and `feeds/<slug>.xml` for digests.

## Commands

```bash
# Backend. Run from the repo root (it mounts ./static). Python 3.12.
pip install -r requirements-dev.txt
mkdir -p data && DATA_DIR=./data uvicorn main:app --reload --port 8000   # prints the setup code
ruff check .
pytest                                                # about 10 seconds, no network

# Dependencies: edit requirements.in, then regenerate the lock file.
scripts/lock.sh                                       # add --upgrade to move all pins

# Frontend. BACKEND_URL is required locally; the default is the Docker hostname.
cd frontend
npm ci
BACKEND_URL=http://localhost:8000 npm run dev
npm run typecheck
npm run lint
npm run build

# Docker. compose.yml is git-ignored; create it from the example first.
cp compose.yml.example compose.yml
scripts/smoke-test.sh                                 # build and start everything, as CI does
```

Every backend change needs a test. Open bugs have tests marked `@known_bug("FF-0xx")`: they describe
the correct behaviour and are expected to fail. When you fix one, its test starts passing and the run
fails until you remove the marker. Never add the marker to hide a new failure.

There are no automated frontend tests, so check a frontend change in a real browser at desktop and
mobile widths. Say what you verified and what you did not.

## Branches and releases

`development branch` → `testing` → `main`

| Step | How | Builds images? |
|---|---|---|
| Develop | Branch from `testing`. Push, and let the checks pass | Checked, not published |
| Collect | Merge finished work into `testing`: features, fixes, dependency updates | No. Tests and lint only |
| Try it out | Run the *build and push* workflow by hand on `testing` | Publishes the `testing` tag |
| Release | Fast-forward `main` to `testing` | Publishes the `main` tag, one build for everything |

```bash
gh workflow run build-and-push.yml --ref testing      # or Actions > build and push > Run workflow
git fetch origin && git push origin origin/testing:refs/heads/main      # release
```

- **Ask first** before a `testing` build or a release. Merging into `testing` is fine once the maintainer has
  approved the work.
- Target pull requests at `testing`, never `main`. Only a fast-forward goes to `main`, so the two never
  diverge. If the push is refused, find out why; do not force it.
- After merging several things, run `scripts/smoke-test.sh` on `testing` if you can: merges skip the
  container check, so only a build would otherwise catch a bad combination.
- To run a `testing` build, set both image tags in `compose.yml` to `testing` and use a **copy** of the data
  directory: a newer version may upgrade the database in a way `main` cannot read.
- Dependabot reads `.github/dependabot.yml` from `main`. Its version updates target `testing`; its security
  updates always target `main`, so change their base to `testing` before merging.

## How the backend works

**Jobs** (APScheduler, in-process): feed sync and the digest schedule check every 15 min,
metrics every 10 min, article cleanup hourly, vector pruning nightly at 03:00.

**Two separate article stores.** Confusing them is the easiest mistake to make here:

| | Reader | Digest history |
|---|---|---|
| Rows | `CachedArticle` | `ArticleVector` |
| Embeddings | `ArticleEmbedding` + `vec_cached_articles` | on the row + `vec_articles` |
| Vector table `rowid` | `CachedArticle.id`, **not** `ArticleEmbedding.id` | `ArticleVector.id` |
| Feed source | `Subscription` | `Feed` (belongs to a `Collection`) |

`CachedArticle.feed_id` is a string: `sub_<id>` for subscriptions, `col_<id>` for digests.

**Digest flow** (`generate_digest_for_collection`): fetch, filter, optional scrape, embed,
cluster, retrieve history, two LLM calls per cluster, write XML. `sync_all_feeds` then
imports that XML into `CachedArticle` under the "AI Digest" category.

**Migrations.** `upgrade_db_schema()` runs on every start and adds missing columns **without
defaults**, so existing rows get `NULL`. When you add a column, add a backfill in Pass 3. If you make
the HTML sanitizer stricter, raise `CONTENT_VERSION` so stored articles are cleaned again.

**Deleting.** Foreign keys are not enforced and SQLite reuses row ids. Deleting an article or
collection means deleting its dependent and `vec_*` rows by hand.

**Settings.** `OPENAI_BASE_URL` and `OPENAI_API_KEY` overwrite the saved values on every start.

**Auth.** `AuthMiddleware` refuses every request without a session. Routes that must work without one are
listed in `PUBLIC_ROUTES` in `auth.py`; think hard before adding to it. `/feeds/*` also accepts a secret
token. Wrong credentials answer 403, because the frontend treats any 401 as "signed out" and redirects.
Tests get a signed-in `client`; use `make_client(app, signed_in=False)` for an anonymous one. Setup guides
are in [`docs/SSO.md`](docs/SSO.md).

## Conventions

- Routes that block (LLM, `requests`, embeddings, long DB work) must be plain `def`. In an
  `async def` they freeze the whole server.
- Never hold a database session with pending writes open across network I/O or an LLM call.
- Datetimes are naive local time in most tables and naive UTC in `MetricsSnapshot`. Feed
  timestamps from `feedparser` are UTC: convert with `calendar.timegm`, not `time.mktime`.
- Feed content, scraped pages and LLM output are untrusted. Sanitize HTML on the server
  before it is stored or returned; the frontend renders it with `dangerouslySetInnerHTML`.
- Fetch any URL that comes from a user, feed or page with `_fetch_guarded()`, never plain `requests`.
- Escape everything interpolated into XML or HTML, including URLs in attributes.
- Bind SQL values as parameters. Only integers you have cast may be formatted into a query.
- The reader page mounts its mobile and desktop trees together and hides one with CSS.
  Effects in shared components therefore run twice (FF-020).
- Reference backlog IDs in commit messages (`FF-012: ...`), and update `docs/BACKLOG.md` in
  the same change that fixes an item.
