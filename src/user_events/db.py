"""All database access. Read-only: SELECTs only, on connections forced read-only.

The app connects as a role that *could* write (the CAI internal DB owner), so read-only is
enforced twice: `default_transaction_read_only=on` for the session, and `conn.read_only = True`
so psycopg opens every transaction with BEGIN READ ONLY. Never add a write here.

From `users` only `username` and `name` are read; that table also holds password hashes,
API keys and OAuth tokens, which must never be selected.

Built for a large table (1M+ rows) that has no index on created_at, which this app may not add:
- a date range is at most MAX_RANGE_DAYS long (there is no "all time"),
- the range is turned into an id range by binary search on the primary key (`id` is a serial,
  so it mostly rises with created_at), widened by ID_SLACK; the exact created_at bounds are still
  applied. The result is exact as long as no row's created_at is more than ID_SLACK behind that
  of a row with a smaller id. Live data breaks plain order by up to 7 h (some writer stores local
  time, UTC+7, instead of UTC), so ID_SLACK covers the widest possible mix of UTC offsets,
- rows come newest first by id, so a page reads only its rows from the primary key,
- the total is counted only up to MAX_ROWS, and paging stops there.

Times written by CAI's API v2 path (ipaddr "a.b.c.d:port") are stored in UTC+7 wall time, not UTC
(found 2026-12-17). `event_time` shifts them back by the configured hours (0 turns it off), and that
corrected time is what is filtered, bucketed per day and shown; such rows say so in time_corrected.
"""

from __future__ import annotations

import datetime as dt
import threading
import time
from dataclasses import dataclass
from collections.abc import Callable
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from .config import Settings

PAGE_SIZES = (25, 50, 100, 200)
DEFAULT_PAGE_SIZE = 50
DEFAULT_DAYS = 7
MAX_DAILY_BUCKETS = 92  # longer ranges are charted per month
RANGE_DAYS = {"7d": 7, "30d": 30, "1y": 365}  # range=: the last N days in tz, ending today
RANGE_HOURS = {"24h": 24}  # range=: an exact window ending now, charted per hour
MAX_RANGE_DAYS = 366
MAX_ROWS = 10_000  # counted and pageable rows per query; every PAGE_SIZES value divides it
ID_SLACK = dt.timedelta(hours=26)  # how far behind earlier ids a created_at may be: UTC-12 vs UTC+14
TOP_N = 10
MAX_USERS = 50  # usernames one query may select
UTC = ZoneInfo("UTC")


class FilterError(ValueError):
    """A query-string filter is invalid (answered with 400)."""


@dataclass(frozen=True)
class Filters:
    date_from: dt.date
    date_to: dt.date  # inclusive
    event: str | None = None
    users: tuple[str, ...] = ()  # exact usernames, any of them; empty: all users
    ip: str | None = None
    ua: str | None = None  # user agent, "contains"
    tz: ZoneInfo = UTC  # the viewer's zone: dates, day buckets and shown times are in it
    # set by an hours range (range=24h): the exact [start, end) as naive UTC, overriding the whole days;
    # date_from/date_to then are the days it touches in tz
    start_utc: dt.datetime | None = None
    end_utc: dt.datetime | None = None


def _one(qs: dict[str, list[str]], key: str) -> str | None:
    v = (qs.get(key) or [""])[0].strip()
    return v or None


def _date(value: str | None, key: str) -> dt.date | None:
    if value is None:
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise FilterError(f"{key} must be a date (YYYY-MM-DD)") from None


def _zone(value: str | None) -> ZoneInfo:
    if value is None:
        return UTC
    try:
        return ZoneInfo(value)
    except (ValueError, KeyError, OSError):  # unknown name, or not a plain zone key
        raise FilterError("tz must be an IANA time zone, such as Europe/Berlin") from None


def parse_filters(qs: dict[str, list[str]], today: dt.date | None = None, now: dt.datetime | None = None) -> Filters:
    """Filters from a parsed query string.

    tz (an IANA zone, default UTC) is the zone from/to are dates in. range (24h, 7d, 30d, 1y) replaces
    from/to: 24h is the exact window ending now, the others the last days in tz ending today. The range
    defaults to the last DEFAULT_DAYS days in tz and may be at most MAX_RANGE_DAYS long. (The old all=1 is
    ignored.) now (aware) and today are for tests."""
    tz = _zone(_one(qs, "tz"))
    now = (now or dt.datetime.now(dt.UTC)).astimezone(tz)
    today = today or now.date()
    start_utc = end_utc = None
    named = _one(qs, "range")
    if named in RANGE_HOURS:
        start = now - dt.timedelta(hours=RANGE_HOURS[named])
        start_utc, end_utc = (t.astimezone(dt.UTC).replace(tzinfo=None) for t in (start, now))
        date_from, date_to = start.date(), now.date()
    elif named in RANGE_DAYS:
        date_to = today
        date_from = today - dt.timedelta(days=RANGE_DAYS[named] - 1)
    elif named:
        raise FilterError(f"range must be one of {', '.join([*RANGE_HOURS, *RANGE_DAYS])}")
    else:
        date_to = _date(_one(qs, "to"), "to") or today
        date_from = _date(_one(qs, "from"), "from") or date_to - dt.timedelta(days=DEFAULT_DAYS - 1)
    if date_from > date_to:
        raise FilterError("from must not be after to")
    if (date_to - date_from).days + 1 > MAX_RANGE_DAYS:
        raise FilterError(f"the date range may be at most {MAX_RANGE_DAYS} days")
    users = tuple(dict.fromkeys(v.strip() for v in qs.get("user", []) if v.strip()))  # repeated user=, deduplicated
    if len(users) > MAX_USERS:
        raise FilterError(f"select at most {MAX_USERS} users")
    return Filters(date_from=date_from, date_to=date_to, event=_one(qs, "event"), users=users,
                   ip=_one(qs, "ip"), ua=_one(qs, "ua"), tz=tz, start_utc=start_utc, end_utc=end_utc)


def parse_paging(qs: dict[str, list[str]]) -> tuple[int, int]:
    """(page, size): page counts from 1; size must be one of PAGE_SIZES; no row past MAX_ROWS."""
    try:
        page = int(_one(qs, "page") or 1)
        size = int(_one(qs, "size") or DEFAULT_PAGE_SIZE)
    except ValueError:
        raise FilterError("page and size must be numbers") from None
    if page < 1:
        raise FilterError("page must be 1 or more")
    if size not in PAGE_SIZES:
        raise FilterError(f"size must be one of {', '.join(map(str, PAGE_SIZES))}")
    if page * size > MAX_ROWS:
        raise FilterError(f"only the newest {MAX_ROWS:,} matching events can be paged through; narrow the filters")
    return page, size


def _like_contains(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def utc_start(day: dt.date, tz: ZoneInfo) -> dt.datetime:
    """Midnight starting `day` in tz, as a naive UTC timestamp (created_at is naive UTC)."""
    return dt.datetime.combine(day, dt.time(), tz).astimezone(dt.UTC).replace(tzinfo=None)


def utc_bounds(f: Filters) -> tuple[dt.datetime, dt.datetime]:
    """[start, end) of the range as naive UTC timestamps: the exact window of an hours range, else whole days."""
    if f.start_utc and f.end_utc:
        return f.start_utc, f.end_utc
    return utc_start(f.date_from, f.tz), utc_start(f.date_to + dt.timedelta(days=1), f.tz)


IdRange = tuple[int, int]  # [first, end) ids that can hold the date range

API_V2_IP = r"^[0-9.]+:[0-9]+$"  # "a.b.c.d:port": rows written by CAI's API v2 path
MAX_OFFSET_HOURS = 14


def api_v2_row_sql() -> str:
    return f"(e.ipaddr ~ '{API_V2_IP}')"


def event_time(offset_hours: int) -> str:
    """SQL for a row's created_at as naive UTC: API v2 rows moved back offset_hours (stored in local time).
    The int is checked and written as a literal, so the fragment stays fixed SQL."""
    hours = int(offset_hours)
    if abs(hours) > MAX_OFFSET_HOURS:
        raise ValueError(f"offset_hours must be within ±{MAX_OFFSET_HOURS}")
    if hours == 0:
        return "e.created_at"
    return (f"(e.created_at - CASE WHEN {api_v2_row_sql()} THEN interval '{hours} hours' "
            "ELSE interval '0' END)")


def first_id_at(created_at_from: Callable[[int], dt.datetime | None], first: int, last: int, t: dt.datetime) -> int:
    """An id x in [first, last + 1] that splits the rows at t: with rows at most D out of order
    (none more than D behind a smaller id), every row with id >= x has created_at >= t - D and every
    row with id < x has created_at < t + D. With D = 0 it is the smallest such x. created_at_from(x) is created_at of the first row with id >= x
    (None past the end). Binary search: about log2(last - first) lookups on the primary key."""
    if (v := created_at_from(first)) is None or v >= t:
        return first
    if (v := created_at_from(last)) is not None and v < t:
        return last + 1
    lo, hi = first + 1, last  # created_at_from(first) < t <= created_at_from(last)
    while lo < hi:
        mid = (lo + hi) // 2
        v = created_at_from(mid)
        if v is None or v >= t:
            hi = mid
        else:
            lo = mid + 1
    return lo


def build_where(f: Filters, ids: IdRange | None = None, offset_hours: int = 0) -> tuple[str, list[Any]]:
    """WHERE clause (fixed SQL fragments) and its parameters. Expects aliases e (user_events), u (users).
    ids, when known, narrows the scan to the primary-key range that holds the dates. The dates apply to
    the corrected time (see event_time); ID_SLACK covers the correction, which is under 26 h."""
    clauses: list[str] = []
    params: list[Any] = []
    if ids is not None:
        clauses += ["e.id >= %s", "e.id < %s"]
        params += list(ids)
    start, end = utc_bounds(f)
    t = event_time(offset_hours)
    clauses += [f"{t} >= %s", f"{t} < %s"]
    params += [start, end]
    if f.event:
        clauses.append("e.event_name = %s")
        params.append(f.event)
    if f.users:
        clauses.append("u.username = ANY(%s)")
        params.append(list(f.users))
    if f.ip:
        clauses.append("e.ipaddr ILIKE %s")
        params.append(_like_contains(f.ip))
    if f.ua:
        clauses.append("e.user_agent ILIKE %s")
        params.append(_like_contains(f.ua))
    return " AND ".join(clauses), params


FROM = "FROM public.user_events e LEFT JOIN public.users u ON u.id = e.user_id"


def events_sql(f: Filters, page: int, size: int, ids: IdRange | None = None,
               offset_hours: int = 0) -> tuple[str, list[Any], str, list[Any]]:
    """Rows of one page, newest id first, and a count of matching rows capped at MAX_ROWS + 1."""
    where, params = build_where(f, ids, offset_hours)
    corrected = f"coalesce({api_v2_row_sql()}, false)" if offset_hours else "false"  # no ipaddr: NULL ~ ... is NULL
    rows_sql = (
        f"SELECT e.id, {event_time(offset_hours)}, {corrected}, e.created_at, e.event_name, e.user_id, "
        "u.username, u.name, e.ipaddr, e.user_agent, e.description "
        f"{FROM} WHERE {where} ORDER BY e.id DESC LIMIT %s OFFSET %s"
    )
    count_sql = f"SELECT count(*) FROM (SELECT 1 {FROM} WHERE {where} LIMIT %s) AS capped"
    return rows_sql, [*params, size, (page - 1) * size], count_sql, [*params, MAX_ROWS + 1]


# the user picker's list: only these two columns, never the secrets in public.users
USERS_SQL = "SELECT u.username, u.name FROM public.users u ORDER BY u.username"

# distinct event names by walking the event_name index, one lookup per name, instead of a full scan
EVENT_NAMES_SQL = (
    "WITH RECURSIVE n AS ("
    " SELECT min(event_name) AS name FROM public.user_events"
    " UNION ALL"
    " SELECT (SELECT min(event_name) FROM public.user_events WHERE event_name > n.name) FROM n WHERE n.name IS NOT NULL"
    ") SELECT name FROM n WHERE name IS NOT NULL"
)


def timeline(f: Filters, counts: dict[dt.date, int]) -> dict[str, Any]:
    """Zero-filled event counts over the range, per day, or per month when the range is longer
    than MAX_DAILY_BUCKETS days."""
    start, end = f.date_from, f.date_to
    if (end - start).days + 1 <= MAX_DAILY_BUCKETS:
        points = [{"period": (start + dt.timedelta(days=i)).isoformat(),
                   "count": counts.get(start + dt.timedelta(days=i), 0)}
                  for i in range((end - start).days + 1)]
        bucket = "day"
    else:
        months: dict[str, int] = {}
        y, m = start.year, start.month
        while (y, m) <= (end.year, end.month):
            months[f"{y:04d}-{m:02d}"] = 0
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        for d, c in counts.items():
            key = f"{d.year:04d}-{d.month:02d}"
            if key in months:
                months[key] += c
        points = [{"period": k, "count": v} for k, v in months.items()]
        bucket = "month"
    return {"from": start.isoformat(), "to": end.isoformat(), "bucket": bucket, "points": points}


def hourly_timeline(f: Filters, counts: dict[dt.datetime, int]) -> dict[str, Any]:
    """Zero-filled event counts per hour over an hours range; counts are keyed by the naive local hour (tz).
    Hours are stepped in UTC and labelled in tz, so a DST change shows as a skipped or repeated label."""
    assert f.start_utc and f.end_utc
    hour = f.start_utc.replace(minute=0, second=0, microsecond=0)
    points = []
    while hour < f.end_utc:
        local = hour.replace(tzinfo=dt.UTC).astimezone(f.tz).replace(tzinfo=None)
        points.append({"period": local.isoformat(timespec="minutes"), "count": counts.get(local, 0)})
        hour += dt.timedelta(hours=1)
    local_iso = lambda t: t.replace(tzinfo=dt.UTC).astimezone(f.tz).isoformat(timespec="minutes")  # noqa: E731
    return {"from": local_iso(f.start_utc), "to": local_iso(f.end_utc), "bucket": "hour", "points": points}


def _iso(v: Any, tz: ZoneInfo) -> Any:
    """A naive UTC timestamp as ISO text in tz, with its offset; other values unchanged."""
    return v.replace(tzinfo=dt.UTC).astimezone(tz).isoformat(sep=" ") if isinstance(v, dt.datetime) else v


class EventStore(Protocol):
    def events(self, f: Filters, page: int, size: int) -> dict[str, Any]: ...
    def summary(self, f: Filters) -> dict[str, Any]: ...
    def event_names(self) -> list[str]: ...
    def users(self) -> list[dict[str, Any]]: ...
    def check(self) -> dict[str, Any]: ...


class PgEventStore:
    """EventStore on PostgreSQL through a small read-only connection pool."""

    NAMES_TTL = 60.0

    def __init__(self, settings: Settings) -> None:
        self._offset_hours = settings.api_v2_offset_hours
        event_time(self._offset_hours)  # fail at start on a bad setting
        from psycopg_pool import ConnectionPool  # imported here so tests need no driver

        def configure(conn: Any) -> None:
            conn.read_only = True

        self._pool = ConnectionPool(
            kwargs={
                "host": settings.pg_host,
                "port": settings.pg_port,
                "dbname": settings.pg_database,
                "user": settings.pg_user,
                "password": settings.pg_password,
                "sslmode": settings.pg_sslmode,
                "application_name": "user-events-monitor",
                "connect_timeout": 10,
                "options": f"-c default_transaction_read_only=on -c statement_timeout={settings.statement_timeout_ms}",
            },
            min_size=1, max_size=4, configure=configure, open=False, name="user-events",
        )
        self._names: tuple[float, list[str]] | None = None
        self._users: tuple[float, list[dict[str, Any]]] | None = None
        self._lock = threading.Lock()

    def open(self) -> None:
        self._pool.open(wait=False)

    def close(self) -> None:
        self._pool.close()

    def _fetch(self, sql: str, params: list[Any] | None = None) -> list[tuple[Any, ...]]:
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute(sql, params)  # type: ignore[arg-type]  # SQL is built only from fixed fragments
            return cur.fetchall()

    def _id_range(self, f: Filters) -> IdRange | None:
        """The ids that can hold f's dates (ID_SLACK wider), found on the primary key; None if the table is empty."""
        start, end = utc_bounds(f)
        with self._pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT min(id), max(id) FROM public.user_events")
            first, last = cur.fetchone() or (None, None)
            if first is None or last is None:
                return None

            def created_at_from(x: int) -> dt.datetime | None:
                cur.execute("SELECT created_at FROM public.user_events WHERE id >= %s ORDER BY id LIMIT 1", [x])
                row = cur.fetchone()
                return row[0] if row else None

            return (first_id_at(created_at_from, first, last, start - ID_SLACK),
                    first_id_at(created_at_from, first, last, end + ID_SLACK))

    def events(self, f: Filters, page: int, size: int) -> dict[str, Any]:
        ids = self._id_range(f)
        rows_sql, rows_params, count_sql, count_params = events_sql(f, page, size, ids, self._offset_hours)
        counted = self._fetch(count_sql, count_params)[0][0]
        cols = ("id", "created_at", "time_corrected", "stored_at", "event_name", "user_id", "username", "name",
                "ipaddr", "user_agent", "description")
        rows = [{k: (v.isoformat(sep=" ") if k == "stored_at" else _iso(v, f.tz)) for k, v in zip(cols, r)}
                for r in self._fetch(rows_sql, rows_params)]
        return {"total": min(counted, MAX_ROWS), "more": counted > MAX_ROWS, "page": page, "size": size,
                "tz": f.tz.key, "api_v2_offset_hours": self._offset_hours, "rows": rows}

    def summary(self, f: Filters) -> dict[str, Any]:
        where, params = build_where(f, self._id_range(f), self._offset_hours)
        local = f"({event_time(self._offset_hours)} AT TIME ZONE 'UTC' AT TIME ZONE %s::text)"
        if f.start_utc:  # an hours range: per local hour
            per_hour = self._fetch(f"SELECT date_trunc('hour', {local}) AS hour, count(*) {FROM} WHERE {where} GROUP BY 1",
                                   [f.tz.key, *params])
            chart = hourly_timeline(f, {h: c for h, c in per_hour})
        else:
            per_day = self._fetch(f"SELECT {local}::date AS day, count(*) {FROM} WHERE {where} GROUP BY 1", [f.tz.key, *params])
            chart = timeline(f, {d: c for d, c in per_day})
        top_events = self._fetch(
            f"SELECT e.event_name, count(*) {FROM} WHERE {where} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {TOP_N}", params)
        top_users = self._fetch(
            f"SELECT e.user_id, u.username, count(*) {FROM} WHERE {where} GROUP BY 1, 2 ORDER BY 3 DESC, 2 LIMIT {TOP_N}",
            params)
        return {
            "tz": f.tz.key,
            "timeline": chart,
            "top_events": [{"event_name": n, "count": c} for n, c in top_events],
            "top_users": [{"user_id": i, "username": n, "count": c} for i, n, c in top_users],
        }

    def event_names(self) -> list[str]:
        with self._lock:
            if self._names and time.monotonic() - self._names[0] < self.NAMES_TTL:
                return self._names[1]
        names = [r[0] for r in self._fetch(EVENT_NAMES_SQL)]
        with self._lock:
            self._names = (time.monotonic(), names)
        return names

    def users(self) -> list[dict[str, Any]]:
        with self._lock:
            if self._users and time.monotonic() - self._users[0] < self.NAMES_TTL:
                return self._users[1]
        users = [{"username": n, "name": m} for n, m in self._fetch(USERS_SQL)]
        with self._lock:
            self._users = (time.monotonic(), users)
        return users

    def check(self) -> dict[str, Any]:
        row = self._fetch("SELECT current_user, current_setting('transaction_read_only'), version()")[0]
        return {"ok": True, "user": row[0], "transaction_read_only": row[1], "server": row[2]}
