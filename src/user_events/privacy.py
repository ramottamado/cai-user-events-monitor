"""Personal data (PII) is shown only to viewers on the allowlist; everyone else gets it masked.

The viewer is CAI's `Remote-User` header. The allowlist is UE_PII_USERS (comma-separated
usernames); unset or empty means nobody sees personal data. Masking happens on the server, so
the data never reaches a browser that may not see it:

- username: "user #<user_id>", a stable pseudonym (the id says who it is only to someone who
  can read public.users); name: removed
- ipaddr and user_agent: MASK
- description: every string in the JSON becomes MASK; keys, numbers, booleans and nulls stay.
  Text that is not JSON becomes MASK.

Filtering by user, IP or user agent is refused to masked viewers (counts would reveal what
the masking hides), and so is the user list.
"""

from __future__ import annotations

import json
from typing import Any

MASK = "•••"
PII_FILTERS = ("user", "ip", "ua")  # query-string keys a masked viewer may not use


def parse_allowlist(value: str | None) -> frozenset[str]:
    return frozenset(u.strip() for u in (value or "").split(",") if u.strip())


def may_see_pii(remote_user: str | None, allowlist: frozenset[str]) -> bool:
    return bool(remote_user) and remote_user in allowlist


def pseudonym(user_id: Any) -> str | None:
    return None if user_id is None else f"user #{user_id}"


def _mask_strings(value: Any) -> Any:
    if isinstance(value, str):
        return MASK
    if isinstance(value, list):
        return [_mask_strings(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, dict):
        return {k: _mask_strings(v) for k, v in value.items()}  # pyright: ignore[reportUnknownVariableType]
    return value


def mask_description(text: str | None) -> str | None:
    if text is None or text == "":
        return text
    try:
        parsed = json.loads(text)
    except ValueError:
        return MASK
    return json.dumps(_mask_strings(parsed), ensure_ascii=False)


def mask_event(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **row,
        "username": pseudonym(row.get("user_id")),
        "name": None,
        "ipaddr": None if row.get("ipaddr") is None else MASK,
        "user_agent": None if row.get("user_agent") is None else MASK,
        "description": mask_description(row.get("description")),
    }


def mask_events(data: dict[str, Any]) -> dict[str, Any]:
    return {**data, "pii": False, "rows": [mask_event(r) for r in data.get("rows", [])]}


def mask_summary(data: dict[str, Any]) -> dict[str, Any]:
    users = [{**u, "username": pseudonym(u.get("user_id"))} for u in data.get("top_users", [])]
    return {**data, "pii": False, "top_users": users}
