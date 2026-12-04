"""Generic read-only access to the historical route allowlist.

The snapshot records prior evidence, not current availability or freedom from
side effects. ``call`` refuses payloads and paths outside this exact allowlist.
Private research regeneration is intentionally not part of this package.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from .exceptions import XhhConfigError

# Routes that answered ok during probing but are semantically mutating or
# context-bound: excluded from the callable snapshot (defense in depth — the
# classifier incident showed why "it answered ok" is not proof of read-only).
SAFETY_EXCLUDED = (
    "/account/add_to_cart/push_state",
    "/bbs/app/profile/fav/folder/clean",
    "/bbs/app/profile/friend/del",
    # GET probe answered ok, but the endpoint is a POST setter taking
    # topic_ids; classifying it as a readable route was wrong.
    "/bbs/app/profile/topic/settings",
    "/game/mobile/get_auto_download_list",
    # Historical GET success conflicts with POST contracts or suggests
    # state changes. Quarantine until method and semantics are reviewed.
    "/account/check_account_state",
    "/account/manual_refresh_steam_screenshot",
    "/account/qr_redirect",
    "/account/resolve_clipboard",
    "/bbs/app/api/post_editor/topic_selection/index",
    "/bbs/app/api/recommend/feedback",
    "/account/refresh_steam_stats",
    "/account/getui/fix",
    "/bbs/app/link/steam/game/ignore_review",
)

# Historical allowlist. Update only with reviewed evidence and a new digest.
VERIFIED_READ_ROUTES: tuple[str, ...] = (
    "/account/game_infos",
    "/account/game_list",
    "/account/home_v2",
    "/account/restore_login",
    "/account/steam_friends_v2",
    "/account/user_group",
    "/bbs/app/api/emojis/list",
    "/bbs/app/api/general/search/v1",
    "/bbs/app/api/get/forbid_reason",
    "/bbs/app/api/image_editor/advance_typeface/list",
    "/bbs/app/api/image_editor/sticker/list",
    "/bbs/app/api/post_editor/topic_selection/search",
    "/bbs/app/api/search/found",
    "/bbs/app/api/search/hot_words",
    "/bbs/app/api/search/suggestion/v2",
    "/bbs/app/api/search/topic",
    "/bbs/app/api/user/permission",
    "/bbs/app/feedback/list",
    "/bbs/app/feeds/banner",
    "/bbs/app/hashtag/ranking",
    "/bbs/app/hashtag/search",
    "/bbs/app/hashtag/template/center",
    "/bbs/app/hot_news/main_list",
    "/bbs/app/link/drafts",
    "/bbs/app/link/labels",
    "/bbs/app/max/tag_list",
    "/bbs/app/profile/fav/folder/v2/links",
    "/bbs/app/profile/fav/folders",
    "/bbs/app/profile/fav/tab_list",
    "/bbs/app/profile/follower/list",
    "/bbs/app/profile/following/list",
    "/bbs/app/profile/following/simple_list",
    "/bbs/app/profile/history/search",
    "/bbs/app/profile/history/visit",
    "/bbs/app/profile/preference",
    "/bbs/app/profile/privacy/settings",
    "/bbs/app/profile/recommend/following",
    "/bbs/app/profile/relations",
    "/bbs/app/profile/subscribed/events",
    "/bbs/app/story_mode/list",
    "/bbs/app/topic/categories",
    "/bbs/app/topic/list_infos",
    "/bbs/app/topic/search",
    "/bbs/app/topic/sub/categories/v2",
    "/bbs/notify/developer_messages",
    "/bbs/notify/list",
    "/bbs/notify/official_msg_v2/list",
    "/game/all_recommend/v2",
    "/game/developers",
    "/game/get_similar_games",
    "/game/search",
)

_ROUTE_SET = frozenset(VERIFIED_READ_ROUTES)


def is_verified_read(route: str) -> bool:
    """True when `route` is in the retained historical GET allowlist."""
    return route.rstrip("/") in _ROUTE_SET


def call(client, route: str, *, query: dict | None = None,
         payload: dict | None = None) -> dict:
    """Signed GET against the retained historical allowlist.

    Refuses paths outside the allowlist and all payloads (XhhConfigError).
    Historical success does not prove absence of server-side effects.
    Returns the raw response dict.

        client.call("/account/info")
        client.call("/game/dota2/player/overview", query={"steam_id": "..."})
    """
    if payload is not None:
        raise XhhConfigError("read-only call() does not accept a payload")
    normalized = route.rstrip("/")
    if not is_verified_read(normalized):
        raise XhhConfigError(
            f"route not in the verified read-only snapshot: {route!r}. "
            "Updates require a reviewed package snapshot; private regeneration "
            "is not included in this distribution.")
    return client.transport.signed_request(
        normalized, query=query or None, payload=payload)


CATALOG_SHA256 = "400fb755b1d80186cf81119a5d9b620b4d76aa683fc1a33157d043362685978a"
ROUTES_SHA256 = "08fa23f22cadd9f6f4052f7f2a771d1f4a983e5bfd5bc75e7eb8128c63d77bc0"


def check_snapshot() -> dict:
    """Check the shipped bytes and allowlist, without reading research files."""
    raw = Path(__file__).with_name("api_catalog.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != CATALOG_SHA256:
        raise ValueError("catalog snapshot SHA-256 mismatch")
    routes = tuple(VERIFIED_READ_ROUTES)
    if hashlib.sha256("\n".join(routes).encode("utf-8")).hexdigest() != ROUTES_SHA256:
        raise ValueError("route allowlist SHA-256 mismatch")
    if routes != tuple(sorted(set(routes))) or set(routes) & set(SAFETY_EXCLUDED):
        raise ValueError("route allowlist must be sorted, unique and exclude unsafe routes")
    catalog = json.loads(raw)
    if [row["route"] for row in catalog["routes"]] != list(routes):
        raise ValueError("catalog routes differ from the runtime allowlist")
    return {"routes": len(routes), "catalog_sha256": CATALOG_SHA256,
            "routes_sha256": ROUTES_SHA256, "scope": "offline_snapshot_integrity_only"}


def _main(argv: list[str]) -> int:
    if argv[1:] == ["--check"]:
        try:
            report = check_snapshot()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"snapshot integrity failed: {exc}", file=sys.stderr)
            return 1
        print(f"snapshot integrity verified: {report['routes']} routes")
        return 0
    print("Only --check is supported. Private research regeneration is not "
          "included; updates require a reviewed package snapshot.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv))


