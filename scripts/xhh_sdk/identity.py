"""Shared identity consistency checks for candidate and existing login flows."""
from .web_context import numeric_uid


def identity_matches(data: dict, expected: str) -> bool:
    if not isinstance(data, dict):
        return False
    identities = set()
    for container in (data, data.get("user"), data.get("account_detail"), data.get("profile")):
        if not isinstance(container, dict):
            continue
        for key in ("heybox_id", "userid", "user_id", "id"):
            if key in container:
                value = numeric_uid(container[key])
                if value is None:
                    return False
                identities.add(value)
    return identities == {expected}
