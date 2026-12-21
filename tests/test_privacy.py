import json

from user_events.config import Settings
from user_events.privacy import MASK, mask_description, mask_event, may_see_pii, parse_allowlist


def test_allowlist():
    assert parse_allowlist(" dana, ,ana ") == frozenset({"dana", "ana"})
    assert parse_allowlist(None) == parse_allowlist("") == frozenset()
    allow = frozenset({"dana"})
    assert may_see_pii("dana", allow)
    assert not may_see_pii("Dana", allow)  # exact match
    assert not may_see_pii(None, allow) and not may_see_pii("", allow)
    assert not may_see_pii("dana", frozenset())  # empty list: nobody


def test_setting_defaults_to_nobody():
    env = {"PG_HOST": "h", "PG_DATABASE": "d", "PG_PASSWORD": "p"}
    assert Settings.from_env(env).pii_users == frozenset()
    assert Settings.from_env({**env, "UE_PII_USERS": "dana"}).pii_users == frozenset({"dana"})


def test_description_keeps_shape_and_masks_every_string():
    text = json.dumps({"message": "key created for 'bob' by SYSTEM", "path": "/home/cdsw/a.py", "ids": [1, "x"],
                       "nested": {"eventUser": "bob", "ok": True, "n": None}, "projectId": 34})
    assert json.loads(mask_description(text) or "") == {
        "message": MASK, "path": MASK, "ids": [1, MASK], "nested": {"eventUser": MASK, "ok": True, "n": None},
        "projectId": 34}
    assert mask_description("not json, bob@example.com") == MASK
    assert mask_description('"just a string"') == json.dumps(MASK, ensure_ascii=False)
    assert mask_description(None) is None and mask_description("") == ""


def test_event_without_user_or_ip():
    row = {"id": 1, "user_id": None, "username": None, "name": None, "ipaddr": None, "user_agent": None,
           "description": None, "event_name": "rotated API v2 key"}
    assert mask_event(row) == row
