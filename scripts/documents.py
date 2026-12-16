from __future__ import annotations

import hashlib
import html
import json
import re
import time
from html.parser import HTMLParser
from functools import lru_cache
from urllib.parse import urlsplit, parse_qs

from emoji_catalog import Catalog
from xhh_sdk.exceptions import XhhConfigError

_IMGHEYBOX_HOST = re.compile(r"imgheybox[0-9]*\.max-c\.com\Z")
_BBS_UPLOAD_PATH = re.compile(
    r"^(?P<prefix>.*/bbs/.+)/(?P<stem>[0-9a-fA-F]{32})\.(?P<ext>png|jpe?g|gif|webp)$")
HASH_SCHEME_RAW_V1 = "raw-image-v1"
HASH_SCHEME_CANONICAL_V2 = "canonical-image-v2"
HASH_SCHEMES = frozenset({HASH_SCHEME_RAW_V1, HASH_SCHEME_CANONICAL_V2})


def _normalized_image_ext(ext):
    ext = ext.lower()
    return "jpg" if ext == "jpeg" else ext


def canonical_image_url(url):
    if not isinstance(url, str):
        return url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    if parsed.scheme not in ("http", "https") or not parsed.path:
        return url
    host = (parsed.hostname or "").lower()
    netloc = parsed.netloc.lower()
    if not host or netloc != host or not _IMGHEYBOX_HOST.fullmatch(host):
        return url
    path = parsed.path
    match = _BBS_UPLOAD_PATH.match(path)
    if match:
        path = (f"{match.group('prefix')}/{match.group('stem')}/thumb."
                f"{_normalized_image_ext(match.group('ext'))}")
    else:
        path = re.sub(r"/thumb\.jpe?g\Z", "/thumb.jpg", path, flags=re.I)
    return "https://imgheybox.max-c.com" + path


def _image_identity(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.path:
        return None
    host = (parsed.hostname or "").lower()
    netloc = parsed.netloc.lower()
    if not host:
        return None
    if _IMGHEYBOX_HOST.fullmatch(host) and netloc == host:
        return ("cdn", canonical_image_url(url))
    return ("raw", parsed.scheme, netloc, parsed.path, parsed.query)


def identifier(value):
    value = str(value or "")
    return value if re.fullmatch(r"[1-9][0-9]{0,29}", value) else None


def entity_id(item):
    known = next((str(item[key]) for key in ("id", "uid", "topic_id", "topicid", "linkid", "appid", "folder_id")
                  if item.get(key) is not None), None)
    return known or identifier(item.get("userid"))


def merge_media(primary, supplemental):
    result = [dict(asset) for asset in primary]
    positions = {asset.get("url"): index for index, asset in enumerate(result)}
    for asset in supplemental:
        if asset["url"] in positions:
            existing = result[positions[asset["url"]]]
            for key in ("width", "height", "preview_url", "alt"):
                if existing.get(key) is None and asset.get(key) is not None:
                    existing[key] = asset[key]
        else:
            positions[asset["url"]] = len(result)
            result.append(dict(asset))
    return result


def enrich_observation(previous, latest):
    result = dict(previous)
    for key, value in latest.items():
        if value is None:
            continue
        if key == "media" and isinstance(value, list):
            result[key] = merge_media(value, previous.get(key) or [])
        elif isinstance(value, dict) and isinstance(previous.get(key), dict):
            result[key] = enrich_observation(previous[key], value)
        else:
            result[key] = value
    return result


def link_id(value):
    if identifier(value):
        return str(value)
    parsed = urlsplit(str(value))
    if parsed.scheme not in ("https", "heybox"):
        raise XhhConfigError("use a post ID or a Xiaoheihe HTTPS/heybox link")
    if parsed.scheme == "https" and (parsed.hostname not in ("xiaoheihe.cn", "www.xiaoheihe.cn", "api.xiaoheihe.cn")
                                     or parsed.username or parsed.password):
        raise XhhConfigError("post link must belong to Xiaoheihe")
    query = parse_qs(parsed.query)
    found = query.get("link_id", query.get("linkid", []))
    match = re.search(r"/(?:app/bbs/link|bbs/link|link)/(\d+)(?:/|$)", parsed.path)
    candidate = found[0] if found else match.group(1) if match else None
    if parsed.scheme == "heybox" and not candidate:
        candidate = parsed.netloc if parsed.path == "" else parsed.path.strip("/")
    if not identifier(candidate):
        raise XhhConfigError("post ID not present in this link; shortened links are not followed")
    return str(candidate)


def integer(value):
    try:
        number = int(value)
        return number if number >= 0 else None
    except (TypeError, ValueError):
        return None


def truth(value):
    if value is True or value == 1 or value == "1":
        return True
    if value is False or value == 0 or value == "0":
        return False
    return None


def source(client, route):
    return {"route": route, "protocol": client.config.protocol_mode,
            "observed_at": time.time(), "configured_uid": str(client.config.heybox_id),
            "identity_verified": False, "identity_verified_this_read": False}


@lru_cache(maxsize=1)
def default_catalog():
    return Catalog()


def native_event(item):
    result = {key: item.get(key) for key in ("type", "id", "group", "native_id", "name", "shortcode",
                                           "visual_description", "meaning", "annotation_status")}
    result.update(tags=list(item.get("tags") or []), cautions=list(item.get("cautions") or []))
    return result


class Markup(HTMLParser):
    def __init__(self, catalog=None):
        super().__init__(convert_charrefs=True)
        self.catalog = catalog or default_catalog()
        self.parts, self.links, self.images = [], [], []
        self.events, self.chunk = [], []
        self.gaps, self.native_tags = [], []
        self.unknown_native = None

    def flush(self):
        text = "".join(self.chunk)
        if text:
            self.events.append({"type": "text", "text": text})
        self.chunk = []

    def handle_starttag(self, tag, attributes):
        attributes = dict(attributes)
        if self.native_tags:
            if tag not in {"img", "br", "hr", "input", "source", "wbr"}:
                self.native_tags.append(tag)
            return
        item = self.catalog.resolve_attributes(tag, attributes)
        classes = (attributes.get("class") or "").split()
        font_marker = tag == "i" and any(group in classes and any(value.startswith(group + "-e") for value in classes)
                                        for group in ("cube", "heygirl"))
        marked = attributes.get("data-emoji") or "hb-emoji" in classes or font_marker
        if item or marked:
            self.flush()
            if item:
                self.events.append(native_event(item))
                self.parts.append(item["shortcode"])
            else:
                value = attributes.get("data-emoji") or attributes.get("alt") or "unknown"
                fallback = value if value.startswith("[") and value.endswith("]") else "[" + value + "]"
                event = {"type": "unknown", "platform_type": "native_emoji", "fallback_text": fallback,
                         "data": {"tag": tag, "attributes": attributes, "text": ""}}
                self.events.append(event)
                self.parts.append(fallback)
                self.gaps.append("unknown_native_emoji")
                self.unknown_native = event
            if tag not in {"img", "br", "hr", "input", "source", "wbr"}:
                self.native_tags.append(tag)
            else:
                self.unknown_native = None
            return
        if tag in {"br", "p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table"}:
            self.parts.append("\n")
            self.chunk.append("\n")
        if tag == "a" and attributes.get("href"):
            self.links.append(attributes["href"])
            self.flush()
            self.events.append({"type": "link", "url": attributes["href"]})
        image_url = attributes.get("data-original") or attributes.get("src")
        if tag == "img" and image_url:
            self.images.append({"url": image_url, "alt": attributes.get("alt", "")})
            self.flush()
            self.events.append({"type": "image", "url": image_url, "alt": attributes.get("alt", "")})
            self.parts.append("\n")
        if tag not in {"a", "b", "i", "u", "em", "strong", "p", "div", "span", "img", "font", "color", "size",
                       "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "blockquote", "code", "pre",
                       "s", "strike", "del", "ins", "table", "thead", "tbody", "tr", "td", "th", "hr", "br"}:
            self.parts.append(self.get_starttag_text())
            self.chunk.append(self.get_starttag_text())

    def handle_endtag(self, tag):
        if self.native_tags:
            if tag in self.native_tags:
                index = len(self.native_tags) - 1 - self.native_tags[::-1].index(tag)
                del self.native_tags[index:]
            if not self.native_tags:
                self.unknown_native = None
            return
        if tag in {"p", "div", "li", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table"}:
            self.parts.append("\n")
            self.chunk.append("\n")
        if tag in {"td", "th"}:
            self.parts.append("\t")
            self.chunk.append("\t")

    def handle_data(self, data):
        if self.native_tags:
            if self.unknown_native:
                self.unknown_native["data"]["text"] += data
            return
        self.parts.append(data)
        previous = 0
        for match in re.finditer(r"\[[^\]\n]+_[^\]\n]+\]", data):
            item = self.catalog.resolve_shortcode(match.group())
            if item is None:
                if match.group().startswith(("[cube_", "[heygirl_")):
                    self.gaps.append("unknown_native_shortcode")
                continue
            self.chunk.append(data[previous:match.start()])
            self.flush()
            self.events.append(native_event(item))
            previous = match.end()
        self.chunk.append(data[previous:])

    def text(self):
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def plain(value, catalog=None):
    if not isinstance(value, str):
        return ""
    parsed = Markup(catalog)
    parsed.feed(value)
    return parsed.text()


def author(raw):
    user = raw.get("user") if isinstance(raw.get("user"), dict) else raw
    nested = user is not raw
    return {"uid": identifier(
                raw.get("userid") or raw.get("user_id") or user.get("userid")
                or user.get("user_id") or user.get("heybox_id") or user.get("uid")
                or (user.get("id") if nested else None)),
            "name": user.get("username") or user.get("nickname")
                    or user.get("name") or raw.get("username")
                    or raw.get("nickname") or None,
            "avatar_url": user.get("avatar") or user.get("avartar")
                          or raw.get("avatar") or raw.get("avartar") or None}


def media(raw, position=None):
    if isinstance(raw, str):
        raw = {"url": raw}
    if not isinstance(raw, dict):
        return None
    url = raw.get("url") or raw.get("src") or raw.get("img_url")
    if not isinstance(url, str) or not url.startswith(("https://", "http://")):
        return None
    return {"url": url, "width": integer(raw.get("width")), "height": integer(raw.get("height")),
            "position": position, "alt": raw.get("alt") or None, "preview_url": raw.get("thumb_url") or None}


def summary(raw, catalog=None):
    if not isinstance(raw, dict):
        raise XhhConfigError("post record must be an object")
    row = raw.get("link", raw)
    if not isinstance(row, dict):
        raise XhhConfigError("post link must be an object")
    uid = identifier(row.get("linkid") or row.get("link_id") or row.get("id"))
    if not uid:
        raise XhhConfigError("post record has no valid ID")
    topics = row.get("topics")
    communities = [{"id": identifier(topic.get("topic_id") or topic.get("id")),
                    "name": topic.get("name") or topic.get("topic_name")}
                   for topic in topics if isinstance(topic, dict)] if isinstance(topics, list) else None
    article = truth(row.get("is_article"))
    tag = str(row.get("link_tag"))
    kind = {"11": "article", "21": "article", "27": "dynamic", "28": "dynamic"}.get(tag)
    if kind is None:
        kind = "article" if article is True or str(row.get("post_type")) == "3" else "dynamic" if article is False else None
    raw_images = row.get("imgs") if isinstance(row.get("imgs"), list) else []
    images = [asset for asset in (media(item) for item in raw_images) if asset]
    title, excerpt, hashtags = row.get("title"), row.get("description"), row.get("hashtags")
    return {"id": uid, "url": "https://www.xiaoheihe.cn/app/bbs/link/" + uid,
            "title": plain(title, catalog) if title is not None else None,
            "excerpt": plain(excerpt, catalog) if excerpt is not None else None, "content_type": kind, "author": author(row),
            "created_at": integer(row.get("create_at")), "updated_at": integer(row.get("modify_at")),
            "communities": communities, "hashtags": hashtags if isinstance(hashtags, list) else None,
            "statistics": {"comments": integer(row.get("comment_num")), "charges": integer(row.get("link_award_num")),
                           "favourites": integer(row.get("favour_count")), "views": integer(row.get("click"))},
            "media": images, "has_video": truth(row.get("has_video"))}


def document(link, evidence, catalog=None):
    catalog = catalog or default_catalog()
    post = summary(link, catalog)
    post["statistics_provenance"] = {"views": {
        "route": evidence.get("route"), "provider_field": "link.click",
        "provider_value": link.get("click") if isinstance(link.get("click"), (str, int, float)) else None,
        "availability": "observed" if post["statistics"]["views"] is not None else "missing",
        "semantics": "unverified", "cross_route_comparability": "unverified",
        "warning": "Provider click counter preserved; zero does not establish zero readership across other routes.",
    }}
    value = link.get("text")
    blocks, gaps = [], []
    inline_images = {}
    status = "available"
    if isinstance(value, str) and (re.match(r"^\s*\[\s*\{", value) or value.strip() == "[]"):
        original = value
        try:
            decoded = json.loads(value)
            if isinstance(decoded, list) and (not decoded or any(isinstance(node, dict) and any(key in node for key in ("type", "text", "url")) for node in decoded)):
                value = decoded
        except ValueError:
            value = None
            gaps.append("invalid_body_json")
            status = "invalid"
            blocks.append({"type": "unknown", "platform_type": "unparsed_body", "data": original, "position": 0})
    if isinstance(value, str) and value:
        value = [{"type": "html", "text": value}]
    if isinstance(value, list):
        tail_shape = (str(link.get("link_tag")) in ("11", "21")
                      and bool(value and isinstance(value[0], dict) and value[0].get("type") == "html"
                               and all(isinstance(node, dict) and node.get("type") == "img"
                                       for node in value[1:])))
        for position, node in enumerate(value):
            if not isinstance(node, dict):
                gaps.append("invalid_body_block")
                continue
            kind = node.get("type")
            if kind in ("img", "image"):
                asset = media(node, position)
                if asset:
                    identity = _image_identity(asset["url"])
                    if tail_shape and identity is not None and inline_images.get(identity, 0):
                        inline_images[identity] -= 1
                        continue
                    blocks.append({"type": "image", **asset})
                else:
                    gaps.append("image_url_missing")
                    blocks.append({"type": "unknown", "platform_type": kind, "position": position, "data": node})
            elif kind in ("video", "audio"):
                asset = media(node, position)
                if asset:
                    blocks.append({"type": kind, **asset, "data": node})
                else:
                    blocks.append({"type": "unknown", "platform_type": kind, "position": position, "data": node})
                    gaps.append("playable_url_missing")
            elif kind in ("emoji", "native_emoji"):
                item = catalog.resolve_shortcode(node.get("shortcode") or node.get("text") or "")
                if isinstance(node.get("id"), str) and ":" in node["id"]:
                    try:
                        by_id = catalog.get(node["id"])
                    except ValueError:
                        by_id = None
                    item = by_id if item is None else item if by_id and by_id["id"] == item["id"] else None
                if item:
                    blocks.append({**native_event(item), "position": position})
                else:
                    blocks.append({"type": "unknown", "platform_type": kind, "position": position, "data": node})
                    gaps.append("unknown_native_emoji")
            elif kind in ("text", "html", None):
                markup = str(node.get("text") or "")
                parsed = Markup(catalog)
                parsed.feed(html.escape(markup) if kind == "text" else markup)
                parsed.flush()
                gaps.extend(parsed.gaps)
                for event in parsed.events:
                    if event["type"] == "image":
                        asset = media(event, position)
                        if asset:
                            blocks.append({"type": "image", **asset})
                            identity = _image_identity(asset["url"])
                            if identity is not None:
                                inline_images[identity] = inline_images.get(identity, 0) + 1
                        else:
                            gaps.append("image_url_missing")
                    else:
                        blocks.append({**event, "position": position})
            else:
                blocks.append({"type": "unknown", "platform_type": kind, "position": position, "data": node})
                gaps.append("unsupported_body_block")
    elif value is not None and value != "":
        gaps.append("invalid_body_shape")
        status = "invalid"
    pieces, previous_position = [], None
    for block in blocks:
        position = block.get("position")
        if previous_position is not None and position != previous_position and pieces and not pieces[-1].endswith("\n"):
            pieces.append("\n")
        if block["type"] == "text":
            pieces.append(block["text"])
        elif block["type"] == "native_emoji":
            pieces.append(block["shortcode"])
        elif block["type"] == "unknown" and block.get("fallback_text"):
            pieces.append(block["fallback_text"])
        elif block["type"] in ("image", "video", "audio"):
            pieces.append("\n")
        previous_position = position
    text = "".join(pieces).strip()
    if not blocks and status != "invalid":
        status = "missing"
        gaps.append("body_not_returned")
    partial = truth(link.get("is_summary")) is True or truth(link.get("has_more_text")) is True
    full = truth(link.get("is_full_text")) is True
    completeness = "unknown" if status in ("missing", "invalid") else "partial" if partial or gaps else "complete" if full else "unknown"
    post.update(body={"status": status, "completeness": completeness, "text": text, "blocks": blocks,
                      "gaps": sorted(set(gaps)), "source_field": "link.text", "excerpt_is_body": False}, source=evidence)
    body_media = [{**block, "origin": "body"} for block in blocks if block["type"] in ("image", "video", "audio")]
    post["media"] = merge_media(body_media, [{"type": "image", **asset, "origin": "link.imgs"} for asset in post["media"]])
    post["content_sha256"] = hashlib.sha256(json.dumps({k: post[k] for k in ("id", "title", "body", "media")},
                                             sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return post


def comment(raw, post_id, root_id, catalog=None):
    if not isinstance(raw, dict):
        raise XhhConfigError("comment node must be an object")
    uid = identifier(raw.get("commentid") or raw.get("comment_id") or raw.get("id"))
    if not uid:
        raise XhhConfigError("comment record has no valid ID")
    attachment_keys = ("imgs", "images", "comment_images")
    attachment_key = next((key for key in attachment_keys if raw.get(key) is not None), None)
    assets = raw[attachment_key] if attachment_key else []
    if not isinstance(assets, list):
        assets = [assets]
    parsed = Markup(catalog)
    parsed.feed(str(raw.get("text") or ""))
    parsed.flush()
    inline = [asset for asset in (media(event, index) for index, event in enumerate(parsed.events)
                                 if event["type"] == "image") if asset]
    explicit = [asset for asset in (media(item) for item in assets) if asset]
    text = raw.get("text")
    combined = merge_media(inline, explicit)
    for asset in combined:
        asset["origins"] = [origin for origin, group in (("inline", inline), ("attachment", explicit))
                            if any(item["url"] == asset["url"] for item in group)]
    media_observed = (["inline"] if isinstance(text, str) else []) + (["attachment"] if attachment_key else [])
    return {"id": uid, "post_id": post_id, "root_id": root_id,
            "reply_to_id": identifier(raw.get("replyid") or raw.get("reply_id") or raw.get("reply_to_id")) if uid != root_id else None,
            "reply_to_uid": identifier(raw.get("replyuserid") or raw.get("reply_userid") or raw.get("reply_to_uid")), "author": author(raw),
            "text": parsed.text() if text is not None else None,
            "raw_text": text, "updated_at": integer(raw.get("modify_at") or raw.get("update_at")),
            "observed_fields": ["media"] if len(media_observed) == 2 else [], "media_observed": media_observed,
            "created_at": integer(raw.get("create_at")), "children_count": integer(raw.get("child_num")),
            "has_more": truth(raw.get("has_more")), "statistics": {"up": integer(raw.get("up"))},
            "media": combined, "content": parsed.events, "gaps": sorted(set(parsed.gaps))}


def floors(rows, post_id, catalog=None):
    if not isinstance(rows, list):
        raise XhhConfigError("comment floors missing from platform response")
    result = []
    for floor in rows:
        nodes = floor.get("comment") if isinstance(floor, dict) else None
        if not isinstance(nodes, list) or not nodes:
            raise XhhConfigError("invalid comment floor")
        if not all(isinstance(node, dict) for node in nodes):
            raise XhhConfigError("comment floor contains a non-object node")
        root = identifier(nodes[0].get("commentid") or nodes[0].get("comment_id") or nodes[0].get("id"))
        for node in nodes:
            result.append(comment(node, post_id, root, catalog))
    return result


def result_object(raw):
    value = raw.get("result") if isinstance(raw, dict) else None
    if not isinstance(value, dict):
        raise XhhConfigError("platform result must be an object")
    return value
