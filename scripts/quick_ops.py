"""One-command messages compiled through compose and the existing durable sender."""
from __future__ import annotations

import copy
import hashlib
import html
import re
from pathlib import Path

import messages
from emoji_catalog import Catalog
from operations import OperationError, json_text, numeric_id, verify_identity
from xhh_sdk.exceptions import XhhConfigError

COMMANDS = frozenset({"quick-reply", "quick-comment", "quick-draft"})


def register(commands):
    for name in sorted(COMMANDS):
        command = commands.add_parser(name, help="compile inline emojis and send once with durable deduplication")
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="compile locally; zero network requests")
        mode.add_argument("--confirm", action="store_true", help="authorize the existing guarded sender")
        command.add_argument("--operation-id", help="optional explicit retry identity")
        command.add_argument("--text", required=True)
        if name == "quick-draft":
            command.add_argument("--title", required=True)
            command.add_argument("--community", action="append", default=[], help="numeric topic ID, or exact name from creator-options")
            command.add_argument("--image", type=Path, action="append", default=[])
            command.add_argument("--preview-file", type=Path, help="offline HTML text and local image preview")
        else:
            command.add_argument("link_id", type=numeric_id)
        if name == "quick-reply":
            command.add_argument("--to", required=True, type=numeric_id)
            command.add_argument("--root", type=numeric_id, help="root ID from the read result; otherwise resolve on the selected page")
            command.add_argument("--page", type=int, default=1)
            command.add_argument("--limit", type=int, default=50)
            command.add_argument("--sort", choices=messages.SORTS, default="hot")
            command.add_argument("--cursor")


def inline_nodes(text, catalog):
    if not isinstance(text, str):
        raise messages.MessageError("invalid_message_spec", "text must be a string")
    nodes, start = [], 0
    for match in re.finditer(r"\[[^\[\]\n]+\]", text):
        item = catalog.resolve_shortcode(match.group())
        if item is None:
            continue
        if start < match.start():
            nodes.append({"type": "text", "text": text[start:match.start()]})
        nodes.append({"type": "native_emoji", "id": item["id"]})
        start = match.end()
    if start < len(text) or not nodes:
        nodes.append({"type": "text", "text": text[start:]})
    return nodes


def operation_id(uid, prepared):
    spec = copy.deepcopy(prepared["spec"])
    for node in spec["content"]:
        if node["type"] == "text":
            node["text"] = re.sub(r"\s+", " ", node["text"]).strip()
    if spec["kind"] == "reply":
        # The post and target CID identify the action; paging only proves the target.
        spec["target"] = {key: spec["target"][key] for key in ("link_id", "reply_id")}
    material = {"uid": str(uid), "spec": spec, "images": prepared["image_hashes"], "protocol": prepared["protocol"]}
    return "quick-" + hashlib.sha256(json_text(material).encode("utf-8")).hexdigest()[:32]


def resolve_root(client, args):
    verify_identity(client)
    floors = client.comment_thread(args.link_id, page=args.page, limit=args.limit, sort=args.sort)
    found = []
    for floor in floors:
        root = numeric_id(floor["root"].get("commentid") or floor["root"].get("comment_id") or floor["root"].get("id"))
        if args.root and root != args.root:
            continue
        nodes = [floor["root"], *floor["replies"]]
        if any(str(node.get("commentid") or node.get("comment_id") or node.get("id")) == args.to for node in nodes):
            found.append(root)
        elif args.root and args.cursor is not None:
            batch = client.sub_comments(root, lastval=args.cursor)
            if any(str(node.get("commentid") or node.get("comment_id") or node.get("id")) == args.to
                   for node in batch.get("comments", []) if isinstance(node, dict)):
                found.append(root)
    if len(set(found)) != 1:
        raise messages.MessageError("reply_target_not_observed", "target must occur in one observed root; provide --root and its --page/--cursor")
    return found[0]


def topic_ids(values, *, client=None):
    def topics(value):
        if isinstance(value, list):
            for item in value:
                yield from topics(item)
        elif isinstance(value, dict):
            if "topic_id" in value and ("name" in value or "topic_name" in value):
                yield value
            else:
                for key in ("topics", "topic_list", "list", "topic_infos", "topics_list_v2"):
                    children = value.get(key)
                    if key == "topics_list_v2" and isinstance(children, dict):
                        for group in children.values():
                            yield from topics(group)
                    else:
                        yield from topics(children)

    entries = None
    ids = []
    for value in values:
        if re.fullmatch(r"[1-9][0-9]{0,29}", value):
            ids.append(value)
            continue
        if client is None:
            raise messages.MessageError("community_id_required", "offline preparation needs numeric community IDs from creator-options")
        from slim_views import first
        if entries is None:
            entries = list(topics(client.topic_index()))
        matches = [numeric_id(first(entry, "topic_id", "id")) for entry in entries
                   if first(entry, "name", "topic_name") == value]
        if len(set(matches)) != 1:
            raise messages.MessageError("community_not_unique", "community name must match one creator-options entry; use its numeric ID")
        ids.append(matches[0])
    return list(dict.fromkeys(ids))


def preview(prepared, file):
    text = html.escape(prepared["preview"]["text"])
    images = "".join('<img style="max-width:100%" src="' + html.escape(Path(asset["file"]).resolve().as_uri(), quote=True) + '">'
                     for asset in prepared["preview"]["image_stickers"])
    file.write_text('<!doctype html><html lang="zh"><meta charset="utf-8"><title>Draft preview</title>'
                    + '<h1>' + html.escape(prepared["spec"].get("title", "")) + '</h1>'
                    + '<p>Offline preview; native emojis are displayed as shortcodes.</p><pre style="white-space:pre-wrap">'
                    + text + '</pre>' + images + '</html>', encoding="utf-8")


def execute(args, config, *, client_factory):
    if not args.dry_run and not args.confirm:
        raise OperationError("confirmation_required")
    client = None if args.dry_run else client_factory(config)
    catalog = Catalog(data_dir=args.data_dir)
    kind = {"quick-reply": "reply", "quick-comment": "comment", "quick-draft": "post"}[args.command]
    spec = {"kind": kind, "content": inline_nodes(args.text, catalog)}
    infer_root = kind == "reply" and not args.root
    if kind == "post":
        spec.update(title=args.title, topic_ids=topic_ids(args.community, client=client))
        if args.image:
            from sticker_store import register as register_image
            for file in args.image:
                asset = register_image(file, args.data_dir)
                spec["content"].append({"type": "image_sticker", "id": asset["id"]})
    else:
        spec["target"] = {"link_id": args.link_id}
    if kind == "reply":
        spec["target"].update(root_id=args.root or args.to, reply_id=args.to, page=args.page,
                              limit=args.limit, sort=args.sort, cursor=args.cursor)
    prepared = messages.compose(spec, args.data_dir, protocol=config.protocol_mode, catalog=catalog)
    identity = args.operation_id or operation_id(config.heybox_id, prepared)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", identity):
        raise XhhConfigError("--operation-id requires 1-128 letters, digits, underscores or hyphens")
    if args.dry_run:
        result = {"operation_id": identity, "dry_run": True, "prepared": prepared,
                  "root_resolution_pending": infer_root, "public_visibility": "not_checked"}
        if kind == "post" and args.preview_file:
            preview(prepared, args.preview_file)
            result["preview_file"] = str(args.preview_file)
        return result, {"network": "not_used", "journal_reserved": False}
    if infer_root:
        prepared["spec"]["target"]["root_id"] = resolve_root(client, args)
        prepared = messages.compose(prepared["spec"], args.data_dir, protocol=config.protocol_mode, catalog=catalog)
    if kind == "post" and args.preview_file:
        preview(prepared, args.preview_file)
    return messages.send(client, prepared, args.data_dir, identity, confirm=True, public=False), {"public_visibility": "not_checked"}
