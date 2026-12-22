# User Events Monitor

A read-only web UI for Cloudera AI's audit log: the workbench's internal Postgres table `public.user_events`, joined to `public.users`. You can filter events by date range, event name, user, IP and user agent. It shows a timeline chart, a per-event summary and a paged table, and the free-form JSON `description` of each event is shown as nested key/value tables.

It runs as a CAI Application and needs no CAI API key, only database access.

## Safety

- **Read-only.** Every connection is opened with `default_transaction_read_only=on` and set to read-only in the pool, so the app can't write even when its database account can. It only runs `SELECT`s.
- **Minimal columns.** From `users` it reads only `id`, `username` and `name`. That table also holds credentials and tokens, which the app never selects.
- **Parameterised SQL.** Queries are built from fixed fragments, and every value is passed as a parameter.
- **Personal data is masked by default.** Only users named in `UE_PII_USERS` (matched against the `Remote-User` header CAI sets) see usernames, names, IPs, user agents and description contents. Everyone else sees `user #<id>` and `•••`, and can't filter by user, IP or user agent.
- **Access.** Run it with `bypass_authentication: false` in a private project, so only that project's collaborators can open it.

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Network access to the workbench's internal Postgres (in practice, from inside the cluster)

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `PG_HOST` | (required) | Postgres host |
| `PG_DATABASE` | (required) | Database name |
| `PG_PASSWORD` | (required) | Database password; store it as a secret |
| `PG_PORT` | `5432` | Postgres port |
| `PG_USER` | `sense` | Database user |
| `PG_SSLMODE` | `prefer` | libpq `sslmode` |
| `UE_STATEMENT_TIMEOUT_MS` | `5000` | Per-query timeout |
| `UE_API_V2_OFFSET_HOURS` | `7` | Correction for events CAI's API v2 stores in local time (see below); `0` turns it off |
| `UE_PII_USERS` | (nobody) | Comma-separated usernames allowed to see personal data |
| `UE_LOG_LEVEL` | `INFO` | Log level |
| `CDSW_APP_PORT` / `UE_PORT` | `8100` | Listen port (`CDSW_APP_PORT` is set by CAI) |

## Releases

Each [release](https://github.com/ramottamado/cai-user-events-monitor/releases) has the app as a wheel (`user_events-<version>-py3-none-any.whl`). It is pure Python; its dependencies (psycopg 3 and psycopg-pool) are installed from PyPI.

### Install from a wheel

Install it as a uv tool, straight from the release:

```bash
uv tool install https://github.com/ramottamado/cai-user-events-monitor/releases/download/v0.1.0/user_events-0.1.0-py3-none-any.whl
```

Or download it first, check it against the sha256 shown on the release page, and install the file:

```bash
gh release download v0.1.0 -R ramottamado/cai-user-events-monitor -p '*.whl'
sha256sum user_events-0.1.0-py3-none-any.whl
uv tool install ./user_events-0.1.0-py3-none-any.whl
```

Then run it with the [configuration](#configuration) above:

```bash
PG_HOST=... PG_DATABASE=... PG_PASSWORD=... UE_PORT=8100 user-events
```

To move to another version, install that version's wheel with `uv tool install --force <wheel>`. To remove it, run `uv tool uninstall user-events`. `pip install <wheel>` into a virtual environment also works.

### Making a release

From a clean `main`, with the version set in `pyproject.toml`:

```bash
uv build --wheel                    # writes dist/user_events-<version>-py3-none-any.whl
git tag -s v<version> -m "User Events Monitor <version>" && git push origin v<version>
gh release create v<version> dist/user_events-<version>-py3-none-any.whl --verify-tag --title "User Events Monitor <version>"
```

The build is reproducible: a clean checkout of a tag gives a wheel identical, byte for byte, to the release's. The [deploy](#deployment) builds its own wheel from the working tree, so deploy from a clean checkout of the release tag to run exactly the released code.

## Development

```bash
uv sync                  # install dependencies and dev tools
uv run pytest -q         # tests (no database needed; they use a fake store)
uv run pyright           # type check; keep it at 0 errors and 0 warnings
```

Run locally against a database:

```bash
PG_HOST=... PG_DATABASE=... PG_PASSWORD=... env -u CDSW_APP_PORT UE_PORT=8101 uv run user-events
```

Then open `http://localhost:8101/`.

To run the same checks before every commit, enable the repository's hook once per clone:

```bash
git config core.hooksPath .githooks
```

The hook also runs [check_pii.py](scripts/check_pii.py) on the lines being committed. It blocks IPv4 addresses outside the loopback and documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`), email addresses outside `example.com`, `example.org` and `example.net`, and any term from `.git/info/pii-denylist`. That last file is a per-clone list of real usernames, names and hosts, one per line, which git never commits. Use fakes in tests and fixtures (`alice`, `192.0.2.10`, `bob@example.com`). If a flagged line is fine, add `pii-ok` to it.

## Deployment

The app is deployed as a CAI Application with the vendored [cai-apps](scripts/cai-apps/README.md) script, from a session in the project you deploy from. The manifest is [deploy/apps.json](deploy/apps.json).

```bash
uv run --script scripts/cai-apps/cai_apps.py deploy .                            # deploy or redeploy
uv run --script scripts/cai-apps/cai_apps.py deploy . --update-env PG_PASSWORD   # change a variable, then restart
uv run --script scripts/cai-apps/cai_apps.py deploy . --package-only <empty dir> # build the bundle only, no API calls
```

The script asks for the target project and the run-as user, and prompts for `PG_PASSWORD` and `UE_PII_USERS` without echoing them. It records the answers (never the secret values) in `deploy/apps.manual.json`, which is git-ignored. Deploy into a project of its own and run the app as an account that no other app uses, because every member of a project can read its apps' variables, including the database password.

## How it works

- **Server:** [server.py](src/user_events/server.py) is a standard-library `ThreadingHTTPServer` serving the page, a small JSON API (`api/events`, `api/summary`, `api/event-names`, `api/users`, `api/config`, `api/db-check`) and `/health`, a liveness check that never touches the database.
- **Database:** [db.py](src/user_events/db.py) parses filters and builds the queries. It uses a psycopg 3 connection pool.
- **Front end:** plain JavaScript in [static/](src/user_events/static/) with Bootstrap CSS and Chart.js vendored, no CDNs. Filters live in the URL, so a view can be bookmarked or shared.
- **Time zones:** times are shown in the browser's time zone, and the date range and chart buckets follow it.
- **Large tables:** `user_events.created_at` has no index, and the app adds none. Ranges are therefore limited (24 hours, 7, 30 or 365 days, or custom dates up to 366 days), date bounds are turned into a primary-key range with a binary search, and results stop counting at 10,000 rows.
- **API v2 time correction:** events written through CAI's API v2 (their `ipaddr` looks like `a.b.c.d:port`) are stored in UTC+7 rather than UTC. The app subtracts `UE_API_V2_OFFSET_HOURS` from those rows and marks the corrected times in the table.

The table definitions are in [db/](db/).
