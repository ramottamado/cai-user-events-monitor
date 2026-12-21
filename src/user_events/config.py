"""Settings from the environment (the CAI Application's env vars)."""

from __future__ import annotations

import os
from dataclasses import dataclass

from .privacy import parse_allowlist


class ConfigError(Exception):
    """A required setting is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    pg_host: str
    pg_port: int
    pg_database: str
    pg_user: str
    pg_password: str
    pg_sslmode: str
    port: int
    statement_timeout_ms: int = 5000
    api_v2_offset_hours: int = 7  # CAI's API v2 path stores UTC+7; 0 turns the correction off
    pii_users: frozenset[str] = frozenset()  # Remote-User names that see personal data; empty: nobody

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        env = dict(os.environ) if env is None else env
        missing = [k for k in ("PG_HOST", "PG_DATABASE", "PG_PASSWORD") if not env.get(k)]
        if missing:
            raise ConfigError(f"missing required environment variable(s): {', '.join(missing)}")
        try:
            pg_port = int(env.get("PG_PORT") or 5432)
            port = int(env.get("CDSW_APP_PORT") or env.get("UE_PORT") or 8100)
            timeout = int(env.get("UE_STATEMENT_TIMEOUT_MS") or 5000)
            offset = int(env.get("UE_API_V2_OFFSET_HOURS") or 7)
        except ValueError as e:
            raise ConfigError(f"invalid number in settings: {e}") from e
        if abs(offset) > 14:
            raise ConfigError("UE_API_V2_OFFSET_HOURS must be within ±14")
        return cls(
            pg_host=env["PG_HOST"],
            pg_port=pg_port,
            pg_database=env["PG_DATABASE"],
            pg_user=env.get("PG_USER") or "sense",
            pg_password=env["PG_PASSWORD"],
            pg_sslmode=env.get("PG_SSLMODE") or "prefer",
            port=port,
            statement_timeout_ms=timeout,
            api_v2_offset_hours=offset,
            pii_users=parse_allowlist(env.get("UE_PII_USERS")),
        )
