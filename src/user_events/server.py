"""HTTP server: the UI plus read-only JSON routes over public.user_events.

Access control is CAI's: the app is created with bypass_authentication false in a private
project, so CAI's proxy only lets the project's collaborators through.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import ConfigError, Settings
from .db import EventStore, FilterError, PgEventStore, parse_filters, parse_paging
from .privacy import PII_FILTERS, mask_events, mask_summary, may_see_pii

request_logger = logging.getLogger("user_events.request")
http_logger = logging.getLogger("user_events.http")
server_logger = logging.getLogger("user_events.server")
db_logger = logging.getLogger("user_events.db")

# one format for every line
LOG_FORMAT = "[%(asctime)s] %(levelname)s %(name)s: %(message)s"
LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"
USER_HEADER = "Remote-User"  # set by CAI's proxy for signed-in visitors


def setup_logging() -> None:
    """Log to stderr (CAI's application log). Level from UE_LOG_LEVEL, default INFO."""
    level = os.environ.get("UE_LOG_LEVEL", "INFO").upper()
    valid = level in logging.getLevelNamesMapping()
    logging.basicConfig(level=level if valid else "INFO", format=LOG_FORMAT, datefmt=LOG_DATEFMT,
                        stream=sys.stderr)
    if not valid:
        server_logger.warning("UE_LOG_LEVEL=%r is not a log level; using INFO", level)


def _has(qs: dict[str, list[str]], key: str) -> bool:
    return any(v.strip() for v in qs.get(key, []))


STATIC = Path(__file__).parent / "static"
STATIC_FILES = {
    "": ("index.html", "text/html; charset=utf-8"),
    "index.html": ("index.html", "text/html; charset=utf-8"),
    "static/app.css": ("app.css", "text/css; charset=utf-8"),
    "static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "static/vendor/bootstrap.min.css": ("vendor/bootstrap.min.css", "text/css; charset=utf-8"),
    "static/vendor/chart.umd.min.js": ("vendor/chart.umd.min.js", "text/javascript; charset=utf-8"),
}


def make_handler(store: EventStore, info: dict[str, Any],
                 pii_users: frozenset[str] = frozenset()) -> type[BaseHTTPRequestHandler]:
    """pii_users: Remote-User names that see personal data; everyone else gets it masked (privacy.py)."""
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj, default=str).encode(), "application/json")

        def do_HEAD(self) -> None:  # noqa: N802
            self.do_GET()

        def do_GET(self) -> None:  # noqa: N802
            url = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(url.query)
            path = url.path.strip("/")
            if path == "health":  # liveness only: never touches the database
                return self._send(200, b"ok", "text/plain")
            if path in STATIC_FILES:
                name, ctype = STATIC_FILES[path]
                return self._send(200, (STATIC / name).read_bytes(), ctype)
            viewer = self.headers.get(USER_HEADER)
            pii = may_see_pii(viewer, pii_users)
            if not pii and (path == "api/users" or (path in ("api/events", "api/summary")
                                                    and any(_has(qs, k) for k in PII_FILTERS))):
                return self._json(403, {"error": "filtering by user, IP address or user agent, and the user list, "
                                                 "need access to personal data"})
            try:
                if path == "api/config":
                    return self._json(200, {**info, "user": viewer, "pii": pii})
                if path == "api/events":
                    page, size = parse_paging(qs)
                    data = store.events(parse_filters(qs), page, size)
                    return self._json(200, {**data, "pii": True} if pii else mask_events(data))
                if path == "api/summary":
                    data = store.summary(parse_filters(qs))
                    return self._json(200, {**data, "pii": True} if pii else mask_summary(data))
                if path == "api/event-names":
                    return self._json(200, store.event_names())
                if path == "api/users":
                    return self._json(200, store.users())
                if path == "api/db-check":
                    return self._json(200, store.check())
            except FilterError as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:  # database down, timeout, ...: tell the UI, log the detail
                db_logger.exception("%s failed", path)
                return self._json(502, {"error": f"database error: {type(e).__name__}"})
            return self._send(404, b"not found", "text/plain")

        def log_request(self, code: int | str = "-", size: int | str = "-") -> None:
            # a request too broken to parse has no path/headers/requestline
            path = getattr(self, "path", "")
            if urllib.parse.urlparse(path).path.strip("/") == "health":
                return
            headers = getattr(self, "headers", None)
            who = (headers.get(USER_HEADER) if headers else None) or "-"
            request_logger.info('%s "%s" %s', who, getattr(self, "requestline", ""), code)

        def log_message(self, format: str, *args: Any) -> None:  # http.server's own errors
            http_logger.warning(format, *args)

    return Handler


def main() -> None:
    setup_logging()
    try:
        settings = Settings.from_env()
    except ConfigError as e:
        sys.exit(f"user-events: {e}")
    store = PgEventStore(settings)
    store.open()
    info = {"db_host": settings.pg_host, "db_name": settings.pg_database, "db_user": settings.pg_user}
    httpd = ThreadingHTTPServer(("127.0.0.1", settings.port), make_handler(store, info, settings.pii_users))
    server_logger.info("personal data shown to %d allowlisted user(s) (UE_PII_USERS); masked for everyone else",
                       len(settings.pii_users))
    server_logger.info("serving on http://127.0.0.1:%d (db %s@%s/%s, read-only)",
                       settings.port, settings.pg_user, settings.pg_host, settings.pg_database)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        store.close()


if __name__ == "__main__":
    main()
