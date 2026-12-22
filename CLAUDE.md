# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project purpose

User Events Monitor: a read-only web UI over Cloudera AI's internal Postgres table `public.user_events` (joined to `public.users`). It runs as a CAI Application (subdomain `events-monitor`; it was `user-events` until 2026-12-16 and `event-monitor` until 2026-12-18). DDL is in `db/user_events.sql` and `db/users.sql`, and an example row is in `db/user_event_example.tsv`. `description` is free-form JSON (`varchar(1000)`, no fixed schema) and the UI renders it as nested key/value tables.

**Scope:** this repo is the events page only, at `/`, and needs no CAI API key. Don't add CAI API code (workloads, sessions) here.

## Commands

```bash
uv sync                      # deps + dev tools (pytest, pyright)
uv run pytest -q             # all tests (no database needed: tests use a fake EventStore)
uv run pytest tests/test_db.py::test_paging -q   # one test
uv run pyright               # keep at 0 errors, 0 warnings
PG_HOST=... PG_DATABASE=... PG_PASSWORD=... env -u CDSW_APP_PORT UE_PORT=8101 uv run user-events   # local run
```

Env: `PG_HOST`, `PG_DATABASE`, `PG_PASSWORD` (required; the password is a masked secret on the CAI app), `PG_PORT` (5432), `PG_USER` (`sense`), `PG_SSLMODE` (`prefer`), `UE_STATEMENT_TIMEOUT_MS` (5000), `UE_API_V2_OFFSET_HOURS` (7; 0 turns the correction below off), `UE_PII_USERS` (comma-separated usernames that see personal data; unset means nobody, see below), `UE_LOG_LEVEL` (INFO). The port comes from `CDSW_APP_PORT`, else `UE_PORT`, else 8100.

## Database access: read-only (important)

- The app connects as `sense`, the DB owner, which *can* write (the user's choice). So read-only is enforced in `db.py` twice: `default_transaction_read_only=on` in the connection options, and `conn.read_only = True` in the pool's `configure`. Only add SELECTs. Never add writes, DDL or migrations.
- From `users` select only `id`, `username` and `name`. That table holds password hashes, API keys, OAuth and Stripe tokens. `tests/test_db.py` asserts this for the events SQL.
- SQL is built only from fixed fragments in `build_where`, and every value is a `%s` parameter. LIKE input is escaped.

## Architecture

- `src/user_events/db.py`: filter and paging parsing (`parse_filters`, `parse_paging` → `FilterError` → HTTP 400), SQL builders (`build_where`, `events_sql`), the `EventStore` protocol and `PgEventStore` (psycopg 3 pool, 1–4 connections). Times are in the viewer's zone: the UI sends the browser's IANA zone as `tz` (default UTC, invalid → 400) with every API call, not in the page URL. `from`/`to` are dates in that zone (`utc_start` turns them into naive UTC bounds), per-day buckets use `AT TIME ZONE`, and `created_at` comes back converted, with its offset. The date range defaults to the last 7 days in that zone. `timeline()` zero-fills the chart per day, or per month when the range is longer than 92 days (`MAX_DAILY_BUCKETS`).
- **Large-table safeguards (2026-12-17, for prod with 1M+ events).** `user_events` has no index on `created_at`, and the app may not add one (no DDL). So: there is no "All time" any more (an old `all=1` is ignored). Since 2026-12-18 a Range dropdown (`range=` `24h`, `7d` (the default), `30d`, `1y`) replaces from/to and fills the date pickers; picking a date sets it to "Custom dates". `24h` is the exact window ending now (`Filters.start_utc`/`end_utc`), charted per hour in the viewer's zone (`hourly_timeline`), and a range is at most 366 days (`MAX_RANGE_DAYS`, otherwise 400). `PgEventStore._id_range` turns the date range into a primary-key range with `first_id_at`, a binary search of about 20 `id >= x ORDER BY id LIMIT 1` lookups. The exact `created_at` bounds are still applied. This is exact as long as no row is more than `ID_SLACK` (26 h) behind a smaller id. The live data is **not** in plain order: on 2026-12-17, 1,601 of 5,064 rows were up to 7 h behind, because some writer stores UTC+7 local time instead of UTC, so some `created_at` values are 7 h off. With the first 1 h slack, one day (2026-08-30) was short by one row. 26 h covers any mix of UTC offsets.
- **API v2 time correction (2026-12-17).** The UTC+7 rows are exactly the ones CAI's API v2 path writes, recognised by an `ipaddr` of `a.b.c.d:port`. This was confirmed with our own `cai_apps.py` restarts: done at 11:37 UTC, stored as 18:37. Rows from the web UI (plain or `::ffff:` IPv4), `Go-http-client` rows and the system key rotations (no IP) are UTC. `event_time()` in `db.py` subtracts `UE_API_V2_OFFSET_HOURS` from those rows in SQL, and that corrected time is what gets filtered, bucketed per day and shown. `api/events` rows carry `time_corrected` and the raw `stored_at`, and the UI underlines corrected times and explains them in the cell's tooltip. The id search still runs on the raw `created_at`, and `ID_SLACK` covers the shift. If CAI fixes the bug, set the offset to 0. Rows are ordered by `e.id DESC`. The count stops at `MAX_ROWS + 1` (10,001): the API returns `total` capped at 10,000 plus `more`, and `parse_paging` refuses pages past row 10,000. Event names come from a recursive-CTE loose index scan on `event_name_idx` (`EVENT_NAMES_SQL`). `created_at` is stored as a naive timestamp, treated as UTC. Event names are cached for 60 s.
- `src/user_events/server.py`: stdlib `ThreadingHTTPServer`. Routes: `/` + `static/*`, `api/events`, `api/summary`, `api/event-names`, `api/users` (the user picker's list: `username, name` only, `USERS_SQL`, cached 60 s), `api/config` (DB host/name/user and the `Remote-User` header), `api/db-check` (shows `transaction_read_only`), and `/health`. `/health` is liveness only: it never touches the DB and isn't logged. DB errors return 502 with only the exception type; the traceback goes to the log.
- `src/user_events/static/`: vanilla JS with Bootstrap 5.3.9 CSS and Chart.js 4.6.3 vendored in `static/vendor/`. No CDNs and no Bootstrap JS. Chart.js was checked against npm's sha512 and its source-map line removed. Use relative URLs only (`api/...`). Every DB value is written with `textContent`, never `innerHTML`. Filters live in the URL query string. Users are picked in a `<details>` dropdown with search and checkboxes, sent as repeated `user=` (exact usernames, `u.username = ANY(%s)`, at most 50, `MAX_USERS`; added 2026-12-17, replacing the old "username contains" box). The list shows at most 200 unselected users, so search narrows it. The applied filters (`state.filters`) are separate from the form, so paging doesn't pick up unapplied edits. Charts each have a single series, so there's no legend; the colour `#257de0` comes from the dataviz skill's palette.
- Access control: CAI lets only project collaborators reach the app (`bypass_authentication: false` on a private project). Since 2026-12-17, personal data is shown only to `Remote-User`s listed in `UE_PII_USERS` (who is on that list isn't recorded in this repo). Everyone else, including requests without `Remote-User` (and Claude sessions, which reach the app with an API key), gets it masked on the server, in `src/user_events/privacy.py`: username becomes `user #<id>`, name is removed, IP and user agent become `•••`, and every string in the description becomes `•••`. They also get 403 on user, IP or user-agent filters and on `api/users`, because counts would reveal what's masked. `api/config` returns `pii`, and the page hides those filters and shows a notice. This hides data from people, not the database password (an app variable, readable by every member of the app's project).

## Deploy (manual, into a separate project)

- **Since 2026-12-18 the app lives in its own private CAI project ("Events Monitor"), and the user deploys it** from their own session with the cai-apps skill's `cai_apps.py deploy`, vendored unmodified in `scripts/cai-apps/` (skill v0.8.0; to update, copy the skill's `scripts/` folder again, and don't edit it here). It runs as a dedicated machine user (named in the local `deploy/apps.manual.json`): any member of a project can read its apps' variables, so the run-as account must not be one that apps in the shared source project run as, since contributors there (Claude sessions included) can edit those apps' code. Claude sessions aren't members of the new project. They can't see the app, its variables or its logs, and `cai_apps.py` (current project only) doesn't manage it. **Don't deploy for the user; give them the command.**
- `deploy/apps.json` (the manifest) is tracked. `deploy/apps.manual.json` (the deploy record) is git-ignored since 2026-12-22: it stays in the user's clone only, since it names the target project and run-as user. A fresh clone deploys from `apps.json` and asks for those again.
- Commands (the user runs them; `uv run --script`, standard library only; `SOURCE` (`.`) comes before the options):
  - `uv run --script scripts/cai-apps/cai_apps.py deploy .`: deploy or redeploy. It reads `deploy/apps.manual.json`, else `deploy/apps.json`. It shows the settings it read and asks to confirm them (`n` edits each one). Enter accepts the last deploy's answers. On a redeploy it lists how the confirmed settings differ from the app's (name, description, cpu, memory, runtime, `bypass_authentication`, run-as, the manifest's variables, merged so typed secrets stay) and, once you agree and before uploading, applies them with one `PATCH`, reads the app back and warns about anything a `PATCH` ignored. Then it uploads and restarts; the launcher reinstalls the app only if the wheels changed. `uv tool install --force` does replace a wheel of the same version. A subdomain changed at the confirmation is a new app: the script asks whether to keep the old app or delete it (typed confirmation; deleted only once the new one runs, then dropped from the record) and offers to copy its variables, secrets included, into the new one.
  - `uv run --script scripts/cai-apps/cai_apps.py deploy . --update-env PG_PASSWORD`: set variables (hidden, merged into the others), then restart.
  - `uv run --script scripts/cai-apps/cai_apps.py deploy . --package-only <empty dir>`: build the bundle and launcher locally, no API.
- What a deploy does:
  - it builds the wheel plus every dependency wheel (hash-pinned, for the runtime's Python) and uploads them, with a generated `launcher.py`, to `apps/events-monitor/` in the target project
  - the launcher installs uv from PyPI if it's missing (uv isn't in the runtime image), then the app as a uv tool, offline, from those wheels
  - `deploy/apps.manual.json` records the deploy: the cai-apps manifest's shape plus a `manual_deploy` block (project, run-as user, answers, and the *names* of the typed variables, never values).
  - the variables come from `deploy/apps.json` (non-secret, `${PG_*:-default}`) plus the typed `PG_PASSWORD` and `UE_PII_USERS`. Secret-looking names (`*_PASSWORD`, `*_KEY`, `*_TOKEN`, `*_SECRET`) are asked twice. On 2026-12-18 a one-time typo broke the database login.
- `PG_PASSWORD` is the workbench's internal Postgres password. Where it comes from isn't recorded in this repo; the user knows.
- CAI API facts (workbench 26.06.13; the details are in the cai-apps skill's issue tracker):
  - creating a project with `template: "local"` fails at once; use `"blank"`
  - an upload's form-field *name* is the destination path, and an upload never overwrites (it saves `name(1).ext`), so delete first
  - `cmlapi`'s `upload_file` sends only the base name, so it can't place files in folders, which is why the script uses the standard library
  - `run_as` needs the machine user as a collaborator with `operator`, plus its id from `…/machineusers`
  - creating an app starts it
  - a failed app must be stopped before a restart (404 "job run … is not running")
  - `/etc/pip.conf` in the runtime sets `install.user = true`, which breaks pip inside a venv
- Tests: the deploy code's tests live with the skill now (this repo's `tests/test_manual_deploy.py` went with `deploy/manual_deploy.py`). `scripts/` isn't type-checked by pyright here. The real API was checked step by step in a throwaway project on 2026-12-17, with scripts since removed.
- History: until 2026-12-18 the app ran from source inside a shared project (`deploy/app_launcher.py`, managed with `cai_apps.py`, run as a personal service account). It was deleted on 2026-12-18, and later that day the app moved from `event-monitor` to `events-monitor` with the script's keep-or-delete step (old app deleted, its variables copied); its settings are backed up outside the repo (a mode 600 file under `~/.app-backups/`). That launcher, `deploy/app_launcher.py`, was removed on 2026-12-18. Also on 2026-12-18, `deploy/manual_deploy.py` (this repo's own deploy script) was replaced by the skill's `cai_apps.py deploy`, which grew out of it: `--package-only` gave byte-identical wheels and `requirements.txt` and the same record, and the launcher differed only in formatting, so the first redeploy with it doesn't reinstall the app. Two other attempts failed:
  - putting the password in the run-as account's user-level variables: CAI applies those only to starts from the UI, not API v2
  - the v1 restart URL: with a legacy key it restarts the app but answers 400 and records no user event
- The app's own CAI API actions (create, restart, update) are recorded as user events.

## Releases

- Releases are GitHub releases on the **public** repo, each with only the wheel attached (no sdist). `v0.1.0` was released on 2026-12-22 (wheel sha256 `1e0f7df1df4406a876742fa3cb5b4234a58b2677c1a5f2ca3e973b5d83259ba7`). Tags are SSH-signed (`git tag -s`), like the commits.
- Steps (the README's "Making a release" has them too). From a clean `main`, with the version bumped in `pyproject.toml`:
  - `uv build --wheel` (`dist/` is git-ignored)
  - before publishing, scan the extracted wheel with `scripts/check_pii.py`'s `check_line` and the denylist, because the repo is public
  - `git tag -s v<version> -m "User Events Monitor <version>"`, then push the tag
  - `gh release create v<version> <wheel> --verify-tag`
  - update the `v0.1.0` URLs and file names in the README's "Install from a wheel", which name a version
- Chain the steps (`&&`) so that a failed scan stops the tag. On 2026-12-22 a crashed scan script didn't stop the tag push. The scan was rerun and came back clean before the release.
- The build is reproducible: hatchling fixes the timestamps, and `cai_apps.py deploy . --package-only` from a clean tree gave a wheel byte-identical to the release's. The deploy always rebuilds from the working tree, though: it can't take the release wheel and doesn't record which version it deployed (cai-apps issue `ramottamado/skills#9`). Deploy from a clean checkout of the tag. The launcher installing uv from PyPI unpinned is `ramottamado/skills#10`. Only x86_64 is supported, so the skill's x86_64-only wheel platforms aren't an issue.

## Git

- Repo on `main`, pushed to the GitHub remote `origin` (`ramottamado/cai-user-events-monitor`, set up 2026-12-22). The history was restarted on 2026-12-22 with one commit, to drop personal data and deployment details from old commits; the earlier history is gone, so don't look for old commits. Author and committer come from the session's `GIT_AUTHOR_*` / `GIT_COMMITTER_*` env vars.
- Every commit is SSH-signed, with a repo-local setup: `gpg.format ssh`, `commit.gpgsign true`, an ed25519 `user.signingkey` from the SSH agent, and `gpg.ssh.allowedSignersFile` = `~/.config/git/allowed_signers`.
- The pre-commit hook `.githooks/pre-commit` runs `scripts/check_pii.py`, `uv lock --check`, `uv run pyright` and `uv run pytest -q`, and blocks the commit if any fails. The last three check the working tree, not only what is staged.
- `scripts/check_pii.py` (added 2026-12-22) checks only the staged diff's added lines. It flags IPv4 addresses outside loopback and the documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), email addresses outside `example.com/.org/.net`, and whole-word, case-ignored terms from `.git/info/pii-denylist`. That denylist is per clone and never committed, because a tracked list of real names would leak them. A line containing `pii-ok` is skipped. It skips `uv.lock` and `static/vendor/`, and it never prints the matched text. Tests: `tests/test_check_pii.py`. Enable it per clone with `git config core.hooksPath .githooks` (already set in this clone).
