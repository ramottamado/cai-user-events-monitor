import datetime as dt
import re

import pytest

from user_events.config import ConfigError, Settings
from zoneinfo import ZoneInfo

from user_events.db import (EVENT_NAMES_SQL, MAX_ROWS, UTC, FilterError, Filters, _iso, build_where, events_sql,
                            first_id_at, parse_filters, parse_paging, timeline)

SQL_WRITE = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|grant)\b", re.I)

TODAY = dt.date(2026, 12, 16)


def test_default_range_is_last_seven_days():
    f = parse_filters({}, today=TODAY)
    assert (f.date_from, f.date_to) == (dt.date(2026, 12, 10), TODAY)
    assert f.event is f.ip is None and f.users == ()


def test_explicit_filters():
    f = parse_filters({"from": ["2026-12-01"], "to": ["2026-12-02"], "event": ["application updated"],
                       "user": [" dana ", "alice", "", "dana"], "ip": [""]}, today=TODAY)
    assert f == Filters(dt.date(2026, 12, 1), dt.date(2026, 12, 2), "application updated", ("dana", "alice"), None)


def test_at_most_50_users():
    names = [f"u{i}" for i in range(51)]
    assert len(parse_filters({"user": names[:50]}, today=TODAY).users) == 50
    with pytest.raises(FilterError, match="50 users"):
        parse_filters({"user": names}, today=TODAY)


@pytest.mark.parametrize("qs", [{"from": ["12/01/2026"]}, {"from": ["2026-12-05"], "to": ["2026-12-01"]}])
def test_bad_dates(qs):
    with pytest.raises(FilterError):
        parse_filters(qs, today=TODAY)


def test_paging():
    assert parse_paging({}) == (1, 50)
    assert parse_paging({"page": ["3"], "size": ["200"]}) == (3, 200)
    assert parse_paging({"page": ["50"], "size": ["200"]}) == (50, 200)  # rows 9,801-10,000: the last allowed
    assert parse_paging({"page": ["400"], "size": ["25"]}) == (400, 25)
    for qs in ({"page": ["0"]}, {"size": ["1000"]}, {"page": ["x"]}, {"page": ["51"], "size": ["200"]},
               {"page": ["401"], "size": ["25"]}):
        with pytest.raises(FilterError):
            parse_paging(qs)


def test_where_is_parameterised_and_escapes_like():
    f = Filters(dt.date(2026, 12, 1), dt.date(2026, 12, 2), event="x'; DROP TABLE users;--", users=("a_b%", "o'neil"),
                ip="192.0.2")
    where, params = build_where(f)
    assert "DROP" not in where and "'" not in where and "u.username = ANY(%s)" in where
    # usernames match exactly (no LIKE), as one array parameter
    assert params == [dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 3), "x'; DROP TABLE users;--", ["a_b%", "o'neil"],
                      "%192.0.2%"]
    assert where.count("%s") == len(params)


def test_events_sql_is_select_only_and_never_reads_secret_user_columns():
    rows_sql, rows_params, count_sql, count_params = events_sql(Filters(TODAY, TODAY, users=("x",)), page=3, size=25)
    for sql in (rows_sql, count_sql):
        assert sql.startswith("SELECT ")
        assert not SQL_WRITE.search(sql)
        assert not re.search(r"\bu\.(?!id\b|username\b|name\b)\w+", sql), "only u.id/username/name allowed"
        assert "u.*" not in sql
    assert "ORDER BY e.id DESC LIMIT %s OFFSET %s" in rows_sql
    assert rows_params[-2:] == [25, 50]
    assert "LIMIT %s) AS capped" in count_sql and count_params[-1] == MAX_ROWS + 1
    assert rows_sql.count("%s") == len(rows_params) and count_sql.count("%s") == len(count_params)


def test_user_agent_filter():
    f = parse_filters({"ua": [" Chrome/120 "]}, today=TODAY)
    assert f.ua == "Chrome/120"
    where, params = build_where(Filters(TODAY, TODAY, ua="100%_Firefox"))
    assert where.endswith(" AND e.user_agent ILIKE %s") and params[-1] == "%100\\%\\_Firefox%"


def test_range_is_at_most_366_days():
    f = parse_filters({"from": ["2025-01-01"], "to": ["2026-01-01"]}, today=TODAY)  # 366 days
    assert (f.date_from, f.date_to) == (dt.date(2025, 1, 1), dt.date(2026, 1, 1))
    with pytest.raises(FilterError, match="366"):
        parse_filters({"from": ["2024-12-31"], "to": ["2026-01-01"]}, today=TODAY)


def test_all_time_is_gone():
    f = parse_filters({"all": ["1"], "from": ["2026-12-01"], "event": ["login"]}, today=TODAY)
    assert (f.date_from, f.date_to, f.event) == (dt.date(2026, 12, 1), TODAY, "login")


def test_id_range_narrows_the_scan_but_dates_still_apply():
    f = Filters(dt.date(2026, 12, 1), dt.date(2026, 12, 2))
    where, params = build_where(f, (100, 250))
    assert where == "e.id >= %s AND e.id < %s AND e.created_at >= %s AND e.created_at < %s"
    assert params == [100, 250, dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 3)]
    rows_sql, rows_params, count_sql, count_params = events_sql(f, 2, 25, (100, 250))
    assert rows_params == [*params, 25, 25] and count_params == [*params, MAX_ROWS + 1]
    assert rows_sql.count("%s") == len(rows_params) and count_sql.count("%s") == len(count_params)


def _lookup(table: dict[int, dt.datetime]):
    """created_at of the first row with id >= x, like the primary-key lookup, counting calls."""
    calls = []

    def at(x: int) -> dt.datetime | None:
        calls.append(x)
        return next((table[i] for i in sorted(table) if i >= x), None)
    return at, calls


def test_first_id_at_binary_search_with_gaps():
    base = dt.datetime(2026, 1, 1)
    # ids with gaps (rolled back inserts), one row an hour
    table = {i: base + dt.timedelta(hours=n) for n, i in enumerate(range(10, 2000, 3))}
    at, calls = _lookup(table)
    first, last = min(table), max(table)
    for n in (1, 7, 300, 659):
        t = base + dt.timedelta(hours=n)
        x = first_id_at(at, first, last, t)
        assert {i for i in table if i >= x} == {i for i, c in table.items() if c >= t}
    t = base + dt.timedelta(hours=100, minutes=30)  # between rows
    x = first_id_at(at, first, last, t)
    assert {i for i in table if i >= x} == {i for i, c in table.items() if c >= t}
    calls.clear()
    first_id_at(at, first, last, base + dt.timedelta(hours=400))
    assert len(calls) <= 14  # log2(2000) + the two end checks


def test_id_range_is_exact_on_rows_out_of_order_within_the_slack():
    """Like the live data: some rows stored in local time (UTC+7) among UTC ones, so a later id can be 7 h
    behind. Widened by ID_SLACK, the id range plus the exact created_at bounds still finds every row."""
    import random
    from user_events.db import ID_SLACK
    rng = random.Random(7)
    base = dt.datetime(2026, 8, 1)
    table = {}
    for i in range(1, 3001):
        t = base + dt.timedelta(minutes=17 * i)
        table[i] = t + dt.timedelta(hours=7) if rng.random() < 0.3 else t
    at, _ = _lookup(table)
    for _ in range(200):
        start = base + dt.timedelta(minutes=rng.randrange(0, 17 * 3200))
        end = start + dt.timedelta(hours=rng.choice([1, 5, 24, 24 * 7]))
        lo = first_id_at(at, 1, 3000, start - ID_SLACK)
        hi = first_id_at(at, 1, 3000, end + ID_SLACK)
        assert {i for i, c in table.items() if lo <= i < hi and start <= c < end} == \
               {i for i, c in table.items() if start <= c < end}


def test_first_id_at_outside_the_data():
    base = dt.datetime(2026, 1, 1)
    table = {1: base, 2: base + dt.timedelta(days=1)}
    at, calls = _lookup(table)
    assert first_id_at(at, 1, 2, base - dt.timedelta(days=9)) == 1
    assert first_id_at(at, 1, 2, base + dt.timedelta(days=9)) == 3
    assert len(calls) == 3  # both answered by the end checks, no search


def test_event_names_sql_walks_the_index_read_only():
    assert EVENT_NAMES_SQL.startswith("WITH RECURSIVE ") and not SQL_WRITE.search(EVENT_NAMES_SQL)
    assert "min(event_name)" in EVENT_NAMES_SQL and "GROUP BY" not in EVENT_NAMES_SQL


def test_timeline_per_day_zero_fills():
    t = timeline(Filters(dt.date(2026, 12, 1), dt.date(2026, 12, 3)), {dt.date(2026, 12, 2): 5})
    assert t == {"from": "2026-12-01", "to": "2026-12-03", "bucket": "day", "points": [
        {"period": "2026-12-01", "count": 0}, {"period": "2026-12-02", "count": 5}, {"period": "2026-12-03", "count": 0}]}


def test_timeline_long_range_goes_monthly():
    counts = {dt.date(2025, 11, 2): 2, dt.date(2025, 12, 1): 3, dt.date(2026, 2, 14): 4, dt.date(2026, 3, 1): 1}
    t = timeline(Filters(dt.date(2025, 11, 2), dt.date(2026, 3, 1)), counts)
    assert (t["from"], t["to"], t["bucket"]) == ("2025-11-02", "2026-03-01", "month")
    assert t["points"] == [{"period": "2025-11", "count": 2}, {"period": "2025-12", "count": 3},
                           {"period": "2026-01", "count": 0}, {"period": "2026-02", "count": 4},
                           {"period": "2026-03", "count": 1}]
    assert sum(p["count"] for p in t["points"]) == sum(counts.values())




def test_time_zone_moves_the_utc_bounds():
    f = parse_filters({"from": ["2026-12-01"], "to": ["2026-12-02"], "tz": ["Asia/Kolkata"]}, today=TODAY)
    assert f.tz == ZoneInfo("Asia/Kolkata")
    # local midnights at +05:30, as naive UTC
    assert build_where(f)[1] == [dt.datetime(2026, 11, 30, 18, 30), dt.datetime(2026, 12, 2, 18, 30)]
    # across a DST change the day is 23 hours long
    f = Filters(dt.date(2026, 3, 29), dt.date(2026, 3, 29), tz=ZoneInfo("Europe/Berlin"))
    assert build_where(f)[1] == [dt.datetime(2026, 3, 28, 23), dt.datetime(2026, 3, 29, 22)]
    assert parse_filters({}, today=TODAY).tz == UTC


@pytest.mark.parametrize("tz", ["Mars/Olympus", "/etc/passwd", "../../etc/passwd", "America", ""])
def test_bad_time_zone(tz):
    if not tz:  # empty means the default
        assert parse_filters({"tz": [tz]}, today=TODAY).tz == UTC
        return
    with pytest.raises(FilterError, match="tz"):
        parse_filters({"tz": [tz]}, today=TODAY)


def test_times_are_shown_in_the_zone():
    t = dt.datetime(2026, 12, 16, 22, 58, 15, 406300)
    assert _iso(t, ZoneInfo("Asia/Jakarta")) == "2026-12-17 05:58:15.406300+07:00"
    assert _iso(t, UTC) == "2026-12-16 22:58:15.406300+00:00"
    assert _iso("x", UTC) == "x"


def test_settings():
    with pytest.raises(ConfigError, match="PG_HOST"):
        Settings.from_env({"PG_DATABASE": "d", "PG_PASSWORD": "p"})
    s = Settings.from_env({"PG_HOST": "h", "PG_DATABASE": "d", "PG_PASSWORD": "p", "CDSW_APP_PORT": "8100"})
    assert (s.pg_user, s.pg_port, s.pg_sslmode, s.port) == ("sense", 5432, "prefer", 8100)


def test_event_time_corrects_only_api_v2_rows():
    from user_events.db import event_time
    assert event_time(0) == "e.created_at"
    sql = event_time(7)
    assert sql == ("(e.created_at - CASE WHEN (e.ipaddr ~ '^[0-9.]+:[0-9]+$') THEN interval '7 hours' "
                   "ELSE interval '0' END)")
    assert "%" not in sql  # no stray placeholders for psycopg
    for bad in (15, -15):
        with pytest.raises(ValueError):
            event_time(bad)


def test_dates_filter_the_corrected_time():
    f = Filters(dt.date(2026, 12, 1), dt.date(2026, 12, 1))
    where, params = build_where(f, (1, 9), offset_hours=7)
    assert where.count("interval '7 hours'") == 2 and params == [1, 9, dt.datetime(2026, 12, 1), dt.datetime(2026, 12, 2)]
    rows_sql, rows_params, count_sql, count_params = events_sql(f, 1, 25, (1, 9), offset_hours=7)
    assert rows_sql.startswith("SELECT e.id, (e.created_at - CASE WHEN (e.ipaddr ~ '^[0-9.]+:[0-9]+$')")
    assert "coalesce((e.ipaddr ~ '^[0-9.]+:[0-9]+$'), false), e.created_at," in rows_sql  # never null
    assert not SQL_WRITE.search(rows_sql) and not SQL_WRITE.search(count_sql)
    assert rows_sql.count("%s") == len(rows_params) and count_sql.count("%s") == len(count_params)
    plain, _, _, _ = events_sql(f, 1, 25)
    assert plain.startswith("SELECT e.id, e.created_at, false, e.created_at,")


def test_id_range_still_exact_when_filtering_corrected_times():
    """API v2 rows stored 7 h ahead; the filter is on stored - 7 h for them, the id search on stored."""
    import random
    from user_events.db import ID_SLACK
    rng = random.Random(11)
    base = dt.datetime(2026, 8, 1)
    stored, corrected = {}, {}
    for i in range(1, 3001):
        t = base + dt.timedelta(minutes=17 * i)
        api_v2 = rng.random() < 0.3
        stored[i] = t + dt.timedelta(hours=7) if api_v2 else t
        corrected[i] = stored[i] - dt.timedelta(hours=7) if api_v2 else stored[i]
    at, _ = _lookup(stored)
    for _ in range(200):
        start = base + dt.timedelta(minutes=rng.randrange(0, 17 * 3200))
        end = start + dt.timedelta(hours=rng.choice([1, 5, 24, 24 * 7]))
        lo = first_id_at(at, 1, 3000, start - ID_SLACK)
        hi = first_id_at(at, 1, 3000, end + ID_SLACK)
        assert {i for i, c in corrected.items() if lo <= i < hi and start <= c < end} == \
               {i for i, c in corrected.items() if start <= c < end}


def test_api_v2_offset_setting():
    env = {"PG_HOST": "h", "PG_DATABASE": "d", "PG_PASSWORD": "p"}
    assert Settings.from_env(env).api_v2_offset_hours == 7
    assert Settings.from_env({**env, "UE_API_V2_OFFSET_HOURS": "0"}).api_v2_offset_hours == 0
    for bad in ("15", "x"):
        with pytest.raises(ConfigError):
            Settings.from_env({**env, "UE_API_V2_OFFSET_HOURS": bad})


def test_users_sql_reads_only_username_and_name():
    from user_events.db import USERS_SQL
    assert USERS_SQL.startswith("SELECT ") and not SQL_WRITE.search(USERS_SQL)
    assert re.findall(r"\bu\.(\w+)", USERS_SQL) == ["username", "name", "username"]
    assert "*" not in USERS_SQL


NOW = dt.datetime(2026, 12, 18, 10, 30, tzinfo=dt.UTC)


def test_range_24h_is_the_exact_window_charted_per_hour():
    from user_events.db import hourly_timeline, utc_bounds
    f = parse_filters({"range": ["24h"], "tz": ["Asia/Jakarta"], "from": ["2020-01-01"]}, now=NOW)  # range wins over from
    assert (f.start_utc, f.end_utc) == (dt.datetime(2026, 12, 17, 10, 30), dt.datetime(2026, 12, 18, 10, 30))
    assert utc_bounds(f) == (f.start_utc, f.end_utc)
    assert (f.date_from, f.date_to) == (dt.date(2026, 12, 17), dt.date(2026, 12, 18))  # Jakarta days it touches
    t = hourly_timeline(f, {dt.datetime(2026, 12, 18, 17, 0): 4})  # 10:00 UTC is 17:00 in Jakarta
    assert t["bucket"] == "hour" and len(t["points"]) == 25 and t["points"][0]["period"] == "2026-12-17T17:00"
    assert t["points"][-1] == {"period": "2026-12-18T17:00", "count": 4}
    assert t["from"] == "2026-12-17T17:30+07:00" and t["to"] == "2026-12-18T17:30+07:00"


def test_day_ranges_end_today_and_bad_ranges_are_refused():
    assert (parse_filters({"range": ["7d"]}, now=NOW).date_from, parse_filters({"range": ["1y"]}, now=NOW).date_from) == (
        dt.date(2026, 12, 12), dt.date(2025, 12, 19))
    assert parse_filters({"range": ["30d"]}, now=NOW).start_utc is None
    with pytest.raises(FilterError, match="range must be one of"):
        parse_filters({"range": ["all"]}, now=NOW)
