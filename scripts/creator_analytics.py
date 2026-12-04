"""Bounded, read-only Creator Center analytics over the existing Web transport."""
from __future__ import annotations

import argparse
import math
from datetime import datetime, timedelta, timezone

from operations import numeric_id, verify_identity
from xhh_sdk.exceptions import XhhAPIError, XhhConfigError

LIST_ROUTE = "/bbs/app/author/concept/article/list"
DATA_ROUTE = "/bbs/app/author/concept/article/data"
POSTS_ROUTE = "/bbs/app/profile/user/link/list"
SHANGHAI = timezone(timedelta(hours=8))
METRICS = {
    "impressions": "exposure_count", "views": "click", "likes": "award",
    "comments": "comment", "shares": "share", "favourites": "favour",
    "batteries": "battery", "net_followers": "new_follow",
}
PRIVATE_KEYS = {"userid", "user_id", "uid", "heybox_id", "account_uid",
                "username", "nickname", "email", "phone", "mobile", "avatar", "avartar"}


def _bounded(value, maximum):
    number = int(value)
    if not 1 <= number <= maximum:
        raise argparse.ArgumentTypeError(f"must be between 1 and {maximum}")
    return number


def days_argument(value):
    return _bounded(value, 90)


def limit_argument(value):
    return _bounded(value, 7)


days_argument.input_schema = {"type": "integer", "minimum": 1, "maximum": 90}
limit_argument.input_schema = {"type": "integer", "minimum": 1, "maximum": 7}


def register(commands):
    command = commands.add_parser("creator-stats", help="read own Creator metrics and rank a bounded recent-post sample")
    command.add_argument("--days", type=days_argument, default=7, help="completed Shanghai calendar days per comparison period (1..90)")
    command.add_argument("--limit", type=limit_argument, default=5, help="recent posts to analyse (1..7; at most 10 GET requests)")
    command.add_argument("--link-id", type=numeric_id, help="analyse one own post within the latest 100 returned entries")
    command.add_argument("--raw", action="store_true", help="include provider responses with identity and secrets removed")


def number(value):
    """Missing, abbreviated and invalid counters are unknown, never zero."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        if not value or value in ("-", "--"):
            return None
    try:
        parsed = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(parsed):
        return None
    return int(parsed) if parsed.is_integer() else parsed


def ratio(numerator, denominator):
    if numerator is None or denominator is None or denominator <= 0:
        return None
    return round(numerator / denominator, 6)


def sanitize(value, secrets):
    if isinstance(value, dict):
        return {key: sanitize(item, secrets) for key, item in value.items()
                if key.casefold() not in PRIVATE_KEYS and not any(
                    marker in key.casefold() for marker in
                    ("pkey", "cookie", "token", "secret", "password", "authorization"))}
    if isinstance(value, (list, tuple)):
        return [sanitize(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(str(secret), "[REDACTED]")
    elif value is not None and str(value) in secrets:
        return "[REDACTED]"
    return value


def _object(value):
    return value if isinstance(value, dict) else {}


def _post_id(post):
    value = post.get("link_id", post.get("linkid", post.get("id")))
    return str(value) if str(value).isdigit() and int(value) > 0 else None


def normalize_post(post, fallback=None):
    fallback = _object(fallback)
    statistics = _object(post.get("statistic_data"))
    legacy = {"views": "click", "likes": "link_award_num", "comments": "comment_num", "shares": "forward_num"}
    metrics = {}
    for name, key in METRICS.items():
        value = number(_object(statistics.get(key)).get("total"))
        if value is None:
            value = number(post.get(key))
        if value is None and name in legacy:
            value = number(fallback.get(legacy[name]))
        # Net follower growth is the one signed counter in this contract.
        metrics[name] = value if value is None or value >= 0 or name == "net_followers" else None
    interaction = [metrics[name] for name in ("likes", "comments", "shares", "favourites")]
    rates = {"view_through_rate": ratio(metrics["views"], metrics["impressions"]),
             "interaction_rate": ratio(sum(interaction), metrics["views"]) if all(v is not None for v in interaction) else None,
             "like_rate": ratio(metrics["likes"], metrics["views"]),
             "comment_rate": ratio(metrics["comments"], metrics["views"])}
    platform_rates = {}
    for name in ("award_rate", "comment_rate", "share_rate", "favour_rate"):
        value = _object(statistics.get(name)).get("total")
        if isinstance(value, str) and value.endswith("%"):
            parsed = number(value[:-1])
            platform_rates[name] = ratio(parsed, 100)
    return {"post_id": _post_id(post), "created_at": number(post.get("create_at")),
            "metrics": metrics, "rates": rates, "platform_rates": platform_rates}


def normalize_trends(rows):
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise XhhAPIError("Creator data_trends must be a list of objects", code="creator_response_invalid")
    result = []
    dates = set()
    for row in rows:
        timestamp = number(row.get("timestamp"))
        if timestamp is None:
            raise XhhAPIError("Creator trend timestamp is missing", code="creator_response_invalid")
        try:
            day = datetime.fromtimestamp(timestamp, SHANGHAI).date().isoformat()
        except (ValueError, OSError, OverflowError):
            raise XhhAPIError("Creator trend timestamp is invalid", code="creator_response_invalid") from None
        if day in dates:
            raise XhhAPIError("Creator trend contains duplicate days", code="creator_response_invalid")
        dates.add(day)
        result.append({"date": day, **{name: number(row.get(key)) for name, key in METRICS.items() if name != "impressions"}})
    return sorted(result, key=lambda row: row["date"])


def _totals(items):
    totals, available = {}, {}
    for name in METRICS:
        values = [item["metrics"][name] for item in items if item["metrics"][name] is not None]
        totals[name] = sum(values) if values else None
        available[name] = len(values)
    return totals, available


def compare_periods(items, days, now):
    today = now.astimezone(SHANGHAI).date()
    current_start = today - timedelta(days=days)
    previous_start = current_start - timedelta(days=days)
    periods = []
    for start, end in ((current_start, today), (previous_start, current_start)):
        rows = [row for item in items for row in item["daily_trends"] if start.isoformat() <= row["date"] < end.isoformat()]
        totals = {}
        for name in METRICS:
            values = [row[name] for row in rows if row.get(name) is not None]
            totals[name] = sum(values) if values else None
        by_day = {}
        for row in rows:
            entry = by_day.setdefault(row["date"], {"date": row["date"], "net_followers": None, "observed_posts": 0})
            if row.get("net_followers") is not None:
                entry["net_followers"] = (entry["net_followers"] or 0) + row["net_followers"]
                entry["observed_posts"] += 1
        periods.append({"start": start.isoformat(), "end_exclusive": end.isoformat(), "totals": totals,
                        "observed_days": len({row["date"] for row in rows}), "observed_post_days": len(rows),
                        "sample_net_follower_trend": sorted(by_day.values(), key=lambda row: row["date"])})
    changes = {}
    for name in METRICS:
        current, previous = (period["totals"][name] for period in periods)
        changes[name] = {"delta": current - previous if current is not None and previous is not None else None,
                         "relative_change": ratio(current - previous, previous) if current is not None and previous is not None else None}
    return {"timezone": "Asia/Shanghai", "source": "sample_provider_daily_trends",
            "current": periods[0], "previous": periods[1], "changes": changes}


def execute(client, args, *, now=None):
    if client.config.protocol_mode != "web":
        raise XhhConfigError("creator-stats requires a Web session; select --protocol web", code="web_session_required")
    if not 1 <= args.limit <= 7 or not 1 <= args.days <= 90:
        raise XhhConfigError("creator-stats days or limit exceeds its read budget")
    now = now or datetime.now(SHANGHAI)
    today = now.astimezone(SHANGHAI).date().isoformat()
    trend_start = (now.astimezone(SHANGHAI).date() - timedelta(days=2 * args.days)).isoformat()
    verify_identity(client)  # Existing restore_login chain; no session/store writes.
    requests = 1
    sources, raw = {}, {}

    def get(path, query):
        nonlocal requests
        requests += 1
        try:
            data = client.transport.signed_request(path, query=query)
        except XhhAPIError as error:
            if error.retry_allowed or error.code == "rate_limited":
                raise
            source = sources.setdefault(path, {"available": 0, "unavailable": 0})
            source["unavailable"] += 1
            source["reason"] = "creator_access_or_api_rejected"
            return None
        if not isinstance(data, dict):
            raise XhhAPIError("Creator response must be an object", code="creator_response_invalid")
        sources.setdefault(path, {"available": 0, "unavailable": 0})["available"] += 1
        if args.raw:
            raw.setdefault(path, []).append(data)
        return data

    link_id = getattr(args, "link_id", None)
    list_limit = 100 if link_id else args.limit
    listing = get(LIST_ROUTE, {"article_type": "all", "artilce_state": "all", "sort_filter": "create_at",
                               "offset": "0", "limit": str(list_limit)})
    posts = get(POSTS_ROUTE, {"userid": client.config.heybox_id, "offset": "0", "limit": str(list_limit)})
    if posts is None:
        raise XhhAPIError("Own-post overview was rejected", code="creator_overview_unavailable")
    legacy_posts = posts.get("post_links")
    if not isinstance(legacy_posts, list) or any(not isinstance(post, dict) for post in legacy_posts):
        raise XhhAPIError("Own-post list is malformed", code="creator_response_invalid")
    user = _object(posts.get("user"))
    if user.get("userid") is not None and str(user["userid"]) != str(client.config.heybox_id):
        raise XhhConfigError("Own-post overview identity differs from the restored session", code="account_identity_not_verified")
    fallback = {_post_id(post): post for post in legacy_posts if _post_id(post)}
    if listing is None:
        articles = legacy_posts
    else:
        articles = _object(listing.get("result")).get("articles")
        if not isinstance(articles, list) or any(not isinstance(post, dict) for post in articles):
            raise XhhAPIError("Creator article list is malformed", code="creator_response_invalid")
    if link_id:
        articles = [article for article in articles[:list_limit] if _post_id(article) == link_id]
        if not articles:
            raise XhhConfigError("Post is outside the returned recent own-post sample", code="post_not_in_recent_own_sample")
    items, seen = [], set()
    for article in articles[:args.limit]:
        post_id = _post_id(article)
        if post_id is None:
            raise XhhAPIError("Creator article ID is missing", code="creator_response_invalid")
        if post_id in seen:
            continue
        seen.add(post_id)
        # A denied Creator list uses only public own-post counters, without extra probes.
        detail = get(DATA_ROUTE, {"link_id": post_id}) if listing is not None else None
        selected = article
        if detail is not None:
            selected = _object(_object(detail.get("result")).get("article"))
            if _post_id(selected) != post_id:
                raise XhhAPIError("Creator detail ID differs from its request", code="creator_response_invalid")
        item = normalize_post(selected, fallback.get(post_id, article))
        item["analytics_status"] = "available" if detail is not None else "unavailable"
        item["daily_trends"] = normalize_trends(_object(detail.get("result")).get("data_trends")) if detail is not None else []
        item["daily_trends"] = [row for row in item["daily_trends"] if trend_start <= row["date"] < today]
        items.append(item)
    items.sort(key=lambda item: (item["metrics"]["views"] is not None, item["metrics"]["views"] or 0), reverse=True)
    totals, available = _totals(items)
    data = {"status": "empty" if not items else "available" if all(item["analytics_status"] == "available" for item in items) else "partial",
            "account_totals": {"followers": number(user.get("fan_num")), "following": number(user.get("follow_num")),
                               "likes": number(user.get("awarded_num")), "favourites": number(user.get("be_favoured_post_num"))},
            "sample_totals": totals, "ranking": {"by": "lifetime_views", "items": items},
            "period_comparison": compare_periods(items, args.days, now)}
    secrets = tuple(str(value) for value in (client.config.pkey, client.config.risk_token, client.config.heybox_id) if value)
    if args.raw:
        data["raw"] = sanitize(raw, secrets)
    coverage = {"protocol": "web", "identity_verified": True, "requests": requests, "request_limit": 10,
                "sources": sources, "sample_size": len(items), "limit": args.limit, "list_limit": list_limit, "metric_posts": available,
                "full_history": False, "account_wide_impressions": "not_available",
                "account_wide_follower_trend": "not_available", "missing_days": "unknown_not_zero",
                "rates": "fractions; view_through_rate is views/impressions, not a platform unique CTR"}
    return sanitize(data, secrets), coverage
