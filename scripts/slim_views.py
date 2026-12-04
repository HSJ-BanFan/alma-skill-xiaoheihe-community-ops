"""Allowlisted private read views; raw responses remain available to callers."""
from __future__ import annotations

import json
import math

from documents import author, identifier, integer, plain, truth
from xhh_sdk.exceptions import XhhConfigError

COMMANDS = frozenset({"account-info", "inbox", "my-posts", "my-comments", "drafts"})


def first(row, *keys):
    return next((row[key] for key in keys if row.get(key) is not None), None)


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(data, *keys):
    if isinstance(data, list):
        result = data
    elif isinstance(data, dict):
        result = first(data, *keys)
        if result is None and "result" in data:
            return rows(data["result"], *keys)
    else:
        result = None
    if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
        raise XhhConfigError("private read response has no supported item list")
    return result


def communities(row):
    values = first(row, "topics", "communities", "topic_list")
    if not isinstance(values, list):
        return None
    return [{"id": identifier(first(value, "topic_id", "id")),
             "name": first(value, "name", "topic_name")} for value in values if isinstance(value, dict)]


def excerpt(value):
    if isinstance(value, str) and value.lstrip().startswith("["):
        try:
            decoded = json.loads(value)
        except ValueError:
            decoded = None
        if isinstance(decoded, list) and all(isinstance(node, dict) and "type" in node for node in decoded):
            value = decoded
    if isinstance(value, list):
        value = "\n".join(plain(node["text"]).strip() for node in value if isinstance(node, dict)
                          and node.get("type") in ("text", "html") and isinstance(node.get("text"), str))
    return plain(value)[:280]


def post(row, *, draft=False):
    row = obj(row.get("link", row))
    pid = identifier(first(row, "linkid", "link_id", "id"))
    images = first(row, "imgs", "images")
    images = images if isinstance(images, list) else []
    cover = images[0] if images else None
    if isinstance(cover, dict):
        cover = first(cover, "url", "src", "img_url")
    result = {"id": pid, "title": row.get("title"),
              "excerpt": excerpt(first(row, "description", "text") or ""),
              "created_at": integer(first(row, "create_at", "created_at")),
              "modify_at": integer(first(row, "modify_at", "updated_at")),
              "communities": communities(row),
              "hashtags": row.get("hashtags") if isinstance(row.get("hashtags"), list) else None}
    if not draft:
        result.update(url="https://www.xiaoheihe.cn/app/bbs/link/" + pid if pid else None,
                      metrics={"views_click": integer(row.get("click")), "up": integer(row.get("up")),
                               "down": integer(row.get("down")), "comments": integer(row.get("comment_num")),
                               "charges": integer(first(row, "link_award_num", "charge_num")),
                               "forwards": integer(first(row, "forward_num", "share_num")),
                               "is_favour": truth(row.get("is_favour"))},
                      image_count=len(images), cover_url=first(row, "cover_url", "cover") or cover)
    return result


def _inbox_timestamp(value):
    if type(value) not in (str, int, float):
        return None
    try:
        value = float(value)
    except (ValueError, OverflowError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    return int(value) if value.is_integer() else value


def inbox(row):
    link = obj(row.get("link"))
    pid = identifier(first(row, "linkid", "link_id") or first(link, "linkid", "id"))
    incoming = identifier(row.get("comment_a_id"))
    peer = author({"user": obj(first(row, "user_a", "comment_a_user", "user")),
                   "userid": first(row, "userid_a", "comment_a_userid", "comment_a_uid")})
    community = first(row, "topic_name", "community")
    if isinstance(community, dict):
        community = {"id": identifier(first(community, "topic_id", "id")), "name": first(community, "name", "topic_name")}
    time_field = next((key for key in ("create_at", "comment_a_create_at", "created_at") if row.get(key) is not None), None)
    created_at = integer(row.get(time_field))
    if created_at is None:
        created_at = _inbox_timestamp(row.get("timestamp"))
        time_field = "timestamp" if created_at is not None else None
    return {"message_id": first(row, "message_id", "id"),
            "created_at": created_at, "created_at_source": time_field, "created_at_unit": "unverified",
            "post": {"id": pid, "title": first(row, "link_title", "title") or link.get("title"),
                     "community": community or communities(link)},
            "peer": {"uid": peer["uid"], "username": peer["name"]},
            "incoming_comment": {"id": incoming, "root_id": identifier(row.get("root_comment_id")),
                                 "text": row.get("comment_a_text")},
            "my_target_comment": {"id": identifier(row.get("comment_b_id")), "text": row.get("comment_b_text")},
            "reply_target": {"link_id": pid, "reply_to_comment_id": incoming}}


def comment(row):
    raw = obj(row.get("comment", row))
    link = obj(row.get("link"))
    return {"id": identifier(first(raw, "commentid", "comment_id", "id")),
            "text": first(raw, "text", "content"), "up": integer(raw.get("up")),
            "created_at": integer(raw.get("create_at")),
            "root_id": identifier(first(raw, "root_comment_id", "rootid", "root_id")),
            "post": {"id": identifier(first(raw, "linkid", "link_id") or first(row, "linkid", "link_id")
                                       or first(link, "linkid", "id")),
                     "title": link.get("title") or row.get("link_title")}}


def project(kind, data):
    if kind == "account-info":
        row = {**obj(data), **obj(data.get("account_detail")), **obj(data.get("user"))}
        identity = author({"user": row})
        level = first(row, "level")
        if level is None:
            level = obj(row.get("level_info")).get("level")
        return {"uid": identity["uid"], "username": identity["name"], "level": level,
                "avatar_url": identity["avatar_url"], "session_expire_at": row.get("session_expire_at"),
                "provider_expire_at": {"value": data.get("expire_at"), "source": "/account/restore_login.expire_at",
                                       "unit": "unverified", "semantics": "unverified"},
                "need_refresh": row.get("need_refresh"), "post_topic_limit": row.get("post_topic_limit")}
    if kind == "inbox":
        result = {"items": [inbox(row) for row in rows(data, "entries", "messages")]}
        unread = data.get("message_unread_num")
        if isinstance(unread, dict):
            result["unread"] = {key: unread[key] for key in ("comment", "like", "system") if key in unread}
        return result
    if kind == "my-comments":
        return {"items": [comment(row) for row in rows(data, "comments", "items")]}
    return {"items": [post(row, draft=kind == "drafts") for row in rows(data, "post_links", "links", "items")]}
