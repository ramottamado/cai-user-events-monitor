import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from typing import Any

import pytest

from user_events.db import Filters
from user_events.server import make_handler

ROW = {"id": 1234, "created_at": "2026-12-16 03:58:15.406300", "event_name": "application updated", "user_id": 7,
       "username": "dana", "name": "Dana", "ipaddr": "::ffff:192.0.2.10", "user_agent": "Mozilla/5.0",
       "description": '{"eventData":{"applicationId":12,"projectId":34},"eventUserType":"admin","eventUser":"dana"}'}


class FakeStore:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.fail = False

    def events(self, f: Filters, page: int, size: int) -> dict[str, Any]:
        if self.fail:
            raise RuntimeError("connection refused")
        self.calls.append(("events", f, page, size))
        return {"total": 1, "more": False, "page": page, "size": size, "rows": [ROW]}

    def summary(self, f: Filters) -> dict[str, Any]:
        self.calls.append(("summary", f))
        return {"timeline": {"from": None, "to": None, "bucket": "day", "points": []}, "top_events": [],
                "top_users": [{"user_id": 7, "username": "dana", "count": 5}]}

    def event_names(self) -> list[str]:
        return ["application updated", "login"]

    def users(self) -> list[dict[str, Any]]:
        return [{"username": "alice", "name": "Alice"}, {"username": "dana", "name": None}]

    def check(self) -> dict[str, Any]:
        return {"ok": True, "transaction_read_only": "on"}


@pytest.fixture
def server():
    store = FakeStore()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(store, {"db_host": "h", "db_name": "d", "db_user": "sense"},
                                                                frozenset({"ana"})))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", store
    httpd.shutdown()
    httpd.server_close()


def get(url: str, headers: dict[str, str] | None = None) -> tuple[int, bytes]:
    """GET as the allowlisted viewer "ana" unless headers say otherwise ({} for no Remote-User)."""
    req = urllib.request.Request(url, headers={"Remote-User": "ana"} if headers is None else headers)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_health_and_static(server):
    base, _ = server
    assert get(base + "/health") == (200, b"ok")
    status, body = get(base + "/")
    assert status == 200 and b"User Events Monitor" in body
    for path in ("/static/app.js", "/static/app.css", "/static/vendor/bootstrap.min.css", "/static/vendor/chart.umd.min.js"):
        assert get(base + path)[0] == 200, path
    assert get(base + "/static/../server.py")[0] == 404


def test_events_route_passes_filters(server):
    base, store = server
    status, body = get(base + "/api/events?event=login&user=dana&user=alice&ua=Firefox&from=2026-12-01&to=2026-12-02&tz=Asia/Jakarta&page=2&size=25")
    assert status == 200
    data = json.loads(body)
    assert data["rows"][0]["description"] == ROW["description"]
    _, f, page, size = store.calls[-1]
    assert (f.event, f.users, f.ua, f.date_from.isoformat(), page, size) == \
        ("login", ("dana", "alice"), "Firefox", "2026-12-01", 2, 25)
    assert f.tz.key == "Asia/Jakarta"


def test_bad_filter_is_400(server):
    base, _ = server
    status, body = get(base + "/api/events?size=7")
    assert status == 400 and "size" in json.loads(body)["error"]
    status, body = get(base + "/api/summary?tz=Nowhere/Land")
    assert status == 400 and "tz" in json.loads(body)["error"]


def test_db_failure_is_502_without_details(server):
    base, store = server
    store.fail = True
    status, body = get(base + "/api/events")
    assert status == 502 and json.loads(body) == {"error": "database error: RuntimeError"}


def test_config_reports_signed_in_user(server):
    base, _ = server
    data = json.loads(get(base + "/api/config", {"Remote-User": "ana"})[1])
    assert data == {"db_host": "h", "db_name": "d", "db_user": "sense", "user": "ana", "pii": True}
    assert json.loads(get(base + "/api/config", {"Remote-User": "eve"})[1])["pii"] is False
    assert json.loads(get(base + "/api/config", {})[1]) == {"db_host": "h", "db_name": "d", "db_user": "sense",
                                                           "user": None, "pii": False}
    assert "password" not in json.dumps(data).lower()


def test_other_routes(server):
    base, _ = server
    assert json.loads(get(base + "/api/event-names")[1]) == ["application updated", "login"]
    assert get(base + "/api/summary")[0] == 200
    status, body = get(base + "/api/summary?from=2020-01-01&to=2026-01-01")
    assert status == 400 and "366" in json.loads(body)["error"]
    status, body = get(base + "/api/events?page=201")
    assert status == 400 and "narrow" in json.loads(body)["error"]
    assert json.loads(get(base + "/api/users")[1])[0] == {"username": "alice", "name": "Alice"}
    status, body = get(base + "/api/events?" + "&".join(f"user=u{i}" for i in range(51)))
    assert status == 400 and "50 users" in json.loads(body)["error"]
    assert get(base + "/api/nope")[0] == 404


@pytest.mark.parametrize("headers", [{"Remote-User": "eve"}, {}], ids=["not allowlisted", "no Remote-User"])
def test_viewer_off_the_allowlist_gets_masked_data(server, headers):
    base, _ = server
    status, body = get(base + "/api/events", headers)
    assert status == 200
    data = json.loads(body)
    row = data["rows"][0]
    assert data["pii"] is False
    assert (row["username"], row["name"], row["ipaddr"], row["user_agent"]) == ("user #7", None, "•••", "•••")
    assert json.loads(row["description"]) == {"eventData": {"applicationId": 12, "projectId": 34},
                                              "eventUserType": "•••", "eventUser": "•••"}
    assert (row["id"], row["event_name"], row["created_at"]) == (ROW["id"], ROW["event_name"], ROW["created_at"])
    summary = json.loads(get(base + "/api/summary", headers)[1])
    assert summary["top_users"] == [{"user_id": 7, "username": "user #7", "count": 5}]
    for text in (body.decode(), json.dumps(summary)):
        assert not any(v in text for v in ("dana", "Dana", "192.0.2.10", "Mozilla", "admin"))


@pytest.mark.parametrize("query", ["/api/events?user=dana", "/api/events?ip=192.0.2", "/api/summary?ua=Firefox",
                                   "/api/users"])
def test_masked_viewer_cannot_filter_or_list_by_personal_data(server, query):
    base, store = server
    status, body = get(base + query, {"Remote-User": "eve"})
    assert status == 403 and "personal data" in json.loads(body)["error"]
    assert store.calls == []  # refused before the database
    assert get(base + query)[0] == 200  # the allowlisted viewer may


def test_masked_viewer_may_still_filter_by_event_and_date(server):
    base, store = server
    assert get(base + "/api/events?event=login&from=2026-12-01&to=2026-12-02&ip=&user=", {"Remote-User": "eve"})[0] == 200
    assert store.calls[-1][1].event == "login"


def test_allowlisted_viewer_gets_everything(server):
    base, _ = server
    data = json.loads(get(base + "/api/events")[1])
    assert data["pii"] is True and data["rows"][0] == ROW
