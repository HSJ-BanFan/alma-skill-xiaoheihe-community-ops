"""Command-line interface: `xhh-sdk <command>`.

Commands:
    init        write a config template to ~/.xhh_sdk/config.json
    doctor      Web configuration and Python signing check
    verify      live smoke test (signer + one readback)
    call        signed GET against the historical GET allowlist
    upload      upload image files, print CDN URLs
    drafts      list the draft box
    posts       list the account's own posts
    read        read back one post
    comments    read a post's comment floors
    sub-comments read replies under one floor comment
    my-comments list the account's own comments
    delete      delete a post (asks for --yes)
    publish     create a post from a JSON spec (draft by default)
    comment     comment on one existing post (needs --confirm)
    reply       reply to an observed target in one post's thread (needs --confirm)
    delete-comment  delete an own comment (needs --confirm)
    favourite / unfavourite  reversible single-post save (needs --confirm)
    follow-topic / unfollow-topic  reversible topic follow (needs --confirm)
    canary      comment public-visibility probe on an own post (needs --confirm)
    topic-feeds / hashtag-feed  hot-ordered feed reads
"""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
import shutil
import sys
import time
from pathlib import Path
from .identity import identity_matches as _identity_matches

from . import __version__
from .client import XhhClient
from .config import XhhConfig
from .exceptions import (
    XhhAuthError,
    XhhCaptchaError,
    XhhConfigError,
    XhhError,
    XhhIdentityUnboundError,
    XhhRateLimitError,
    XhhSessionMissingError,
    XhhTransportError,
)
from .payload import Post

DEFAULT_CONFIG = Path.home() / ".xhh_sdk" / "config.json"


def _account_store(args):
    from .accounts import AccountStore
    return AccountStore(Path(args.data_dir) if args.data_dir else Path.home() / ".xhh_sdk")


def _load(args) -> XhhConfig:
    if args.account:
        config = _account_store(args).get_config(
            args.account, protocol=getattr(args, "protocol", None))
    elif args.config:
        config = XhhConfig.from_file(args.config)
    elif args.env:
        config = XhhConfig.from_env()
    else:
        raise XhhConfigError("select --account ALIAS, or explicitly use --config FILE / --env")
    return _protocol_override(config, args)


def _protocol_override(config: XhhConfig, args) -> XhhConfig:
    if getattr(args, "protocol", None) is not None:
        config = replace(config, protocol_mode=args.protocol)
        config.validate()
    return config



def _offline_doctor(args) -> int:
    from .web_signer import sign_web_request
    report = {"offline": True, "signer_executed": False, "signer_ready": callable(sign_web_request),
              "account_checked": False,
              "protocol_mode": "web", "signer_kind": "python-web"}
    try:
        if args.account or args.config or args.env:
            _load(args)
            report["account_checked"] = True
    except XhhError as exc:
        report["error"] = exc.public()
        _print(report)
        return 1
    _print(report)
    return 0 if report["signer_ready"] else 1


def _private_output_field(key, value):
    if value is None or isinstance(value, bool):
        return False
    name = str(key).lower()
    if any(word in name for word in (
            "phone", "mobile", "msisdn", "verifier", "sms_code", "verification_code")):
        return True
    if isinstance(value, (str, int)):
        return (any(word in name for word in (
                    "pkey", "cookie", "token", "secret", "password", "authorization"))
                or name == "code" and str(value).isascii() and str(value).isdigit())
    return False


def _redact(data, secret: str | tuple[str | None, ...] | None = None):
    if isinstance(data, dict):
        return {key: "[REDACTED]" if _private_output_field(key, value)
                else _redact(value, secret) for key, value in data.items()}
    if isinstance(data, (tuple, list)):
        return [_redact(value, secret) for value in data]
    if isinstance(data, str) and secret:
        for candidate in (secret,) if isinstance(secret, str) else secret:
            if candidate:
                data = data.replace(candidate, "[REDACTED]")
    return data


def _print(data, *, secret: str | tuple[str | None, ...] | None = None) -> None:
    print(json.dumps(_redact(data, secret), ensure_ascii=False, indent=2))


def _mask_identity(identity: str) -> str:
    return "***" + identity[-2:] if len(identity) > 4 else "*" * len(identity)


def _status_failure(error):
    # Public classification/cooldown survive; upstream prose, status and URLs
    # may contain private response or network details and are not status output.
    public = {key: value for key, value in error.public().items() if key in {
        "code", "type", "retry_allowed", "cooldown_required", "retry_after_seconds"}}
    if isinstance(error, XhhCaptchaError):
        message = "platform requires interactive captcha verification"
        next_step = ("Stop all requests and complete verification interactively. "
                     "Run recovery_argv only after the platform clears the challenge and an online check is authorized.")
    elif isinstance(error, XhhRateLimitError):
        message = "platform throttled the identity check"
        seconds = public.get("retry_after_seconds")
        wait = f"wait at least {seconds} seconds" if seconds is not None else "wait for the platform limit to clear"
        next_step = f"Stop the current task and {wait}; then run recovery_argv once if authorized. Do not auto-retry."
    elif isinstance(error, XhhTransportError):
        message = "network transport failed during the identity check"
        next_step = "Check network access, then run recovery_argv once for a bounded identity check."
    else:
        message = "online identity check failed; upstream details omitted"
        next_step = ("Inspect the selected account with account list and the offline describe entry. "
                     "Run recovery_argv only after the cause is resolved and another online check is authorized.")
    public.update(message=message, fix=type(error).default_fix or next_step)
    return public, next_step


def _manage_account(args) -> int:
    action = args.account_action
    secrets = []

    def emit(data):
        _print(data, secret=tuple(secrets))

    try:
        if args.account or args.config or args.env:
            raise XhhConfigError(
                "account commands take their own alias; do not combine credential selectors",
                code="account_selector_conflict",
            )
        if (
            action in {
                "login", "logout", "remove", "configure", "risk-token",
            }
            and not args.confirm
        ):
            raise XhhConfigError(
                "refusing account change without --confirm",
                code="confirmation_required",
                fix="repeat the account change with --confirm",
            )
        store = _account_store(args)
        if action == "list":
            listed = store.list()
            emit({"accounts": listed, "session_valid": "not_checked", "data_dir": str(store.root),
                  "next": ("Use account status <alias from accounts> in the same data directory; "
                           "sessions.*.present is local presence, not online validity."
                           if listed else
                           "No accounts in this directory. For an existing login, select its known --data-dir "
                           "and run account list; no other directories were searched. "
                           "For a new account, use account add <chosen-alias>, then account login --help.")})
        elif action == "add":
            emit(store.add(args.alias, identity=args.identity))
        elif action == "configure":
            values = {}
            for pair in args.set:
                if "=" not in pair:
                    raise XhhConfigError("settings must use KEY=VALUE")
                key, value = pair.split("=", 1)
                if key in values:
                    raise XhhConfigError("duplicate configuration key")
                if key == "timeout":
                    try:
                        value = float(value)
                    except ValueError:
                        raise XhhConfigError("timeout must be numeric") from None
                values[key] = value
            emit(store.configure(args.alias, values))
        elif action == "login":
            account = store.get(args.alias)
            protocol_mode = "web"
            if getattr(args, "protocol", None) not in (None, protocol_mode):
                raise XhhConfigError("protocol override conflicts with the login method")
            if args.method == "web-qr":
                from .accounts import VerifiedLoginObservation
                from .qr_display import QrDisplay
                from .web_auth import WebAuthSession, WebAuthError
                from .web_context import WebAuthContext, WebSessionContext
                context = (WebSessionContext.from_file(args.web_context) if args.web_context
                           else account.session_contexts.get("web"))
                if context is None:
                    raise XhhConfigError(
                        "Use --web-context with legitimate Web device inputs; "
                        "fresh headless device initialization is UNVERIFIED",
                        code="web_context_required")
                session = WebAuthSession(WebAuthContext(context), timeout=args.timeout,
                                         max_requests=args.max_requests)
                try:
                    with QrDisplay(args.qr_display) as display:
                        result = session.login(expected_identity=account.identity,
                            on_challenge=display.show,
                            on_state=lambda state: print("Web QR: " + state.value, file=sys.stderr))
                    session.check_active()
                    saved = store.save_login(args.alias, pkey=result.pkey, identity=result.identity,
                        expected_revision=account.revision, protocol_mode="web", web_context=result.context,
                        observation=VerifiedLoginObservation(result.identity, "web", "web-qr"))
                except KeyboardInterrupt:
                    raise WebAuthError("web_cancelled") from None
                emit({**saved, "state": "verified", "protocol_mode": "web", "login_method": "web-qr",
                      "session_valid": True, "api_identity_verified": True, "candidate_persisted": True,
                      "browser_session_persisted": False})
                return 0
            if args.method == "qr":
                from .login import login_wechat_qr as login_impl
                print(f"Scan the QR image that opens in your browser for alias {account.alias}; "
                      "confirm it is the intended account.", file=sys.stderr)
                result = login_impl(expected_identity=account.identity, timeout=args.timeout)
            elif args.method == "creator":
                from .login import login_creator as login_impl
                print(f"Opening Creator login for alias {account.alias}; click Login, then use "
                      "the 小黑盒 App QR scanner (not 微信) or the page's SMS login.", file=sys.stderr)
                result = login_impl(expected_identity=account.identity,
                                    browser_channel=args.browser, timeout=args.timeout)
            else:
                from .login import login_wechat as login_impl
                print(f"Opening official login for alias {account.alias}; confirm the intended account.",
                      file=sys.stderr)
                result = login_impl(expected_identity=account.identity,
                                    browser_channel=args.browser, timeout=args.timeout)
            secrets.append(result.pkey)
            if account.identity and result.identity != account.identity:
                raise XhhConfigError("Login identity does not match the bound account")
            candidate = XhhConfig(pkey=result.pkey, heybox_id=result.identity,
                                  **{**account.config, "protocol_mode": protocol_mode})
            candidate.validate()
            report = {**store.status(args.alias, expected_revision=account.revision),
                      "changed": False,
                      "protocol_mode": protocol_mode, "session_valid": False,
                      "candidate_persisted": False,
                      "browser_session_persisted": False, "login_method": args.method}
            # Verify the candidate without replacing the current session. The
            # store's revision check catches concurrent changes during this read.
            try:
                data = XhhClient(candidate).account_info()
            except XhhAuthError:
                report.update(state="expired", session_valid=False)
            except XhhError:
                report.update(state="rejected", session_valid=False)
            else:
                verified = _identity_matches(data, result.identity)
                report.update(state="verified" if verified else "identity_unverified",
                              session_valid=bool(verified), api_identity_verified=verified)
                if verified:
                    from .accounts import VerifiedLoginObservation
                    observation = VerifiedLoginObservation(
                        identity=result.identity, protocol=protocol_mode,
                        method=args.method)
                    saved = store.save_login(args.alias, pkey=result.pkey, identity=result.identity,
                                             expected_revision=account.revision,
                                             protocol_mode=protocol_mode,
                                             observation=observation)
                    report.update(saved, state="verified", candidate_persisted=True)
            emit(report)
            return 0 if report["api_identity_verified"] else 1
        elif action in {"logout", "remove"}:
            if action == "logout":
                result = store.logout(args.alias)
            else:
                result = store.remove(args.alias)
            emit({**result, "server_session_revoked": False, "browser_session_persisted": False})
        elif action == "risk-token":
            from .login import capture_risk_token
            print(f"Opening the site for alias {args.alias}; sign in if it asks.", file=sys.stderr)
            token = capture_risk_token(browser_channel=args.browser, timeout=args.timeout)
            secrets.append(token)
            emit({**store.set_risk_token(args.alias, token), "risk_token_present": True})
        elif action == "status":
            account = store.get(args.alias)
            report = store.status(args.alias, expected_revision=account.revision)
            report["data_dir"] = str(store.root)
            report["protocol_mode"] = getattr(args, "protocol", None) or report["protocol_mode"]
            if args.online:
                try:
                    selection = account.select_session(
                        getattr(args, "protocol", None))
                except XhhSessionMissingError:
                    emit(report)
                    return 1
                report["protocol_mode"] = selection.protocol
                report["session_selection"] = selection.public()
                config = store.get_config(
                    args.alias, protocol=selection.protocol)
                secrets.extend((config.pkey, config.risk_token))
                try:
                    data = XhhClient(config).account_info()
                except XhhAuthError:
                    emit({**report, "state": "expired", "session_valid": False})
                    return 1
                except XhhError as exc:
                    error, next_step = _status_failure(exc)
                    emit({**report, "state": "check_failed", "session_valid": "unknown",
                          "api_identity_verified": False, "error": error, "next": next_step,
                          "recovery_argv": ["xhh", "--data-dir", str(store.root),
                                            "account", "status", args.alias, "--online"]})
                    return 1
                verified = _identity_matches(data, account.identity)
                try:
                    fresh = store.status(
                        args.alias, expected_revision=account.revision,
                        verified_identity=account.identity if verified else None)
                except XhhConfigError as exc:
                    if exc.public().get("code") != "account_changed":
                        raise
                    emit({**report, "state": "account_changed", "session_valid": "unknown"})
                    return 1
                report.update(fresh, protocol_mode=selection.protocol,
                              api_identity_verified=verified,
                              session_valid=True if verified else "unknown",
                              state="verified" if verified else "identity_unverified")
                emit(report)
                return 0 if verified else 1
            emit(report)
        return 0
    except XhhError as exc:
        emit({
            "ok": False,
            "command": "account",
            "error": exc.public(),
        })
        return 1


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    parser = argparse.ArgumentParser(
        prog="xhh-sdk", description="Unofficial xiaoheihe creation/upload SDK (research use only)")
    parser.add_argument("--version", action="version", version=f"xhh-sdk {__version__}")
    selectors = parser.add_mutually_exclusive_group()
    selectors.add_argument("--account", help="explicit managed account alias for this operation")
    selectors.add_argument("--config", help="explicit legacy credential file (no automatic fallback)")
    selectors.add_argument("--env", action="store_true", help="explicitly use XHH_* legacy credentials")
    parser.add_argument("--data-dir", help="managed account directory (default: ~/.xhh_sdk)")
    parser.add_argument("--protocol", choices=["web"],
                        help="override the protocol for this invocation only")
    sub = parser.add_subparsers(dest="command", required=True)

    p_account = sub.add_parser("account", help="manage isolated system-vault accounts")
    actions = p_account.add_subparsers(dest="account_action", required=True)
    actions.add_parser("list", help="list aliases, without network or secret output")
    p_add = actions.add_parser("add", help="create an alias without credentials")
    p_add.add_argument("alias")
    p_add.add_argument("--identity", help="optional expected numeric account ID")
    p_status = actions.add_parser("status", help="local state; --online checks API identity")
    p_status.add_argument("alias")
    p_status.add_argument("--online", action="store_true")
    p_login = actions.add_parser(
        "login", help="log in: Creator Web session, legacy WeChat web session, only")
    p_login.add_argument("alias")
    p_login.add_argument("--browser", choices=["msedge", "chrome", "chromium"], default="msedge")
    p_login.add_argument("--method", choices=["creator", "qr", "browser", "web-qr"], default="web-qr",
                         help="web-qr: private native scan; creator: official Creator page; qr/browser: legacy Web SSO")
    p_login.add_argument("--timeout", type=float, default=180)
    p_login.add_argument("--web-context", help="private JSON with legitimate Web device inputs for web-qr; "
                         "or reuse a securely saved Web context; fresh headless initialization UNVERIFIED")
    p_login.add_argument("--max-requests", type=int, default=128,
                         help="web-qr attempt budget including request, polls and both identity checks")
    p_login.add_argument("--qr-display", choices=["png", "terminal"], default="png",
                         help="web-qr short-lived private local PNG by default; terminal reveals QR only when selected")
    p_login.add_argument("--confirm", action="store_true")
    for action in ("logout", "remove"):
        p = actions.add_parser(action, help="local account change, does not revoke server sessions")
        p.add_argument("alias")
        p.add_argument("--confirm", action="store_true")
    p_configure = actions.add_parser("configure", help="set nonsecret Web timeout settings")
    p_configure.add_argument("alias")
    p_configure.add_argument("--set", action="append", required=True, metavar="KEY=VALUE")
    p_configure.add_argument("--confirm", action="store_true")
    p_risk = actions.add_parser("risk-token",
                                help="open the site and store the device anti-fraud token")
    p_risk.add_argument("alias")
    p_risk.add_argument("--browser", choices=["msedge", "chrome", "chromium"], default="msedge")
    p_risk.add_argument("--timeout", type=float, default=180)
    p_risk.add_argument("--confirm", action="store_true")

    sub.add_parser("init", help="write a config template")
    p_doctor = sub.add_parser("doctor", help="environment check; --offline never executes the signer")
    p_doctor.add_argument("--offline", action="store_true", help="check Python Web signing without network")
    sub.add_parser("verify", help="live smoke test")
    p_catalog = sub.add_parser("catalog", help="offline interface purposes and historical evidence")
    p_catalog.add_argument("--search", default="", help="filter routes, purposes or commands")
    p_catalog.add_argument("--route", help="show one exact route, including review status")
    p_catalog.add_argument("--json", action="store_true", help="machine-readable catalog")

    p_call = sub.add_parser("call", help="signed request using the historical GET allowlist")
    p_call.add_argument("route", help="e.g. /account/restore_login")
    p_call.add_argument("--query", action="append", default=[],
                        metavar="K=V", help="query parameter (repeatable)")

    p_upload = sub.add_parser("upload", help="upload images")
    p_upload.add_argument("files", nargs="+")
    p_upload.add_argument("--confirm", action="store_true")

    sub.add_parser("drafts", help="list drafts")
    sub.add_parser("posts", help="list own posts")

    p_read = sub.add_parser("read", help="read one post")
    p_read.add_argument("link_id")

    p_edit = sub.add_parser("edit-info", help="read editable post or draft state")
    p_edit.add_argument("link_id")
    p_options = sub.add_parser("creator-options", help="read editor topics, tags and author-plan options")
    p_options.add_argument("--link-id", help="include options for an existing post or draft")

    p_comments = sub.add_parser("comments", help="read a post's comment floors")
    p_comments.add_argument("link_id")
    p_comments.add_argument("--page", type=int, default=1)
    p_comments.add_argument("--limit", type=int, default=50)
    p_comments.add_argument("--sort", choices=["hot", "time_aes", "time_desc"])

    p_sub = sub.add_parser("sub-comments",
                           help="read replies under one floor comment")
    p_sub.add_argument("root_comment_id")
    p_sub.add_argument("--lastval", default=None)

    p_myc = sub.add_parser("my-comments",
                           help="list the account's own comments")
    p_myc.add_argument("--offset", type=int, default=0)
    p_myc.add_argument("--limit", type=int, default=20)

    p_delete = sub.add_parser("delete", help="delete a post")
    p_delete.add_argument("link_id")
    p_delete.add_argument("--yes", action="store_true", help="confirm deletion")
    p_delete.add_argument("--confirm", action="store_true", help="confirm deletion")

    p_publish = sub.add_parser("publish", help="create a post from JSON")
    p_publish.add_argument("spec", help="JSON file or '-' for stdin")
    p_publish.add_argument("--publish", action="store_true",
                           help="publish for real (default: save as draft)")
    p_publish.add_argument("--confirm", action="store_true", help="confirm draft or public write")

    p_comment = sub.add_parser("comment", help="comment on one existing post")
    p_comment.add_argument("link_id")
    p_comment.add_argument("text")
    p_comment.add_argument("--cy", action="store_true", help="mark as CY")
    p_comment.add_argument("--confirm", action="store_true",
                           help="confirm this live write")

    p_reply = sub.add_parser("reply",
                             help="reply to an observed target in one post's thread")
    p_reply.add_argument("link_id")
    p_reply.add_argument("root_id")
    p_reply.add_argument("reply_id")
    p_reply.add_argument("text")
    p_reply.add_argument("--confirm", action="store_true")

    p_delc = sub.add_parser("delete-comment", help="delete an own comment")
    p_delc.add_argument("link_id")
    p_delc.add_argument("comment_id")
    p_delc.add_argument("--confirm", action="store_true")

    p_fav = sub.add_parser("favourite", help="favourite one post")
    p_fav.add_argument("link_id")
    p_fav.add_argument("--folder-id", default=None)
    p_fav.add_argument("--confirm", action="store_true")

    p_unfav = sub.add_parser("unfavourite", help="remove one post from favourites")
    p_unfav.add_argument("link_id")
    p_unfav.add_argument("--confirm", action="store_true")

    p_follow = sub.add_parser("follow-topic", help="follow one topic")
    p_follow.add_argument("topic_id")
    p_follow.add_argument("--confirm", action="store_true")

    p_unfollow = sub.add_parser("unfollow-topic", help="unfollow one topic")
    p_unfollow.add_argument("topic_id")
    p_unfollow.add_argument("--confirm", action="store_true")

    p_canary = sub.add_parser(
        "canary", help="comment public-visibility probe on an own post")
    p_canary.add_argument("link_id")
    p_canary.add_argument("--wait", type=int, default=20,
                          help="seconds before the second visibility check")
    p_canary.add_argument("--confirm", action="store_true")

    p_topic = sub.add_parser("topic-feeds",
                             help="hot-ordered posts in a topic")
    p_topic.add_argument("topic_id")
    p_topic.add_argument("--offset", type=int, default=0)
    p_topic.add_argument("--limit", type=int, default=20)

    p_hashtag = sub.add_parser("hashtag-feed",
                               help="hot-ordered posts with one hashtag")
    p_hashtag.add_argument("hashtag_id")
    p_hashtag.add_argument("--name", required=True, help="hashtag name")
    p_hashtag.add_argument("--offset", type=int, default=0)
    p_hashtag.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)


    if args.command == "doctor" and args.offline:
        return _offline_doctor(args)

    if args.command == "account":
        return _manage_account(args)

    if args.command == "catalog":
        from .catalog import display, select
        try:
            data = select(search=args.search, route=args.route, )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        _print(data) if args.json else print(display(data))
        return 0

    writes = {"upload", "publish", "delete", "comment", "reply", "delete-comment",
              "favourite", "unfavourite", "follow-topic", "unfollow-topic", "canary"}
    if args.command in writes and not (getattr(args, "confirm", False) or
                                      (args.command == "delete" and args.yes)):
        print("refusing live write without --confirm", file=sys.stderr)
        return 2

    if args.command == "init":
        if DEFAULT_CONFIG.exists():
            print(f"config already exists: {DEFAULT_CONFIG}")
            return 1
        template = {
            "pkey": "<your session cookie pkey>",
            "heybox_id": "<your numeric heybox id>",
        }
        DEFAULT_CONFIG.parent.mkdir(parents=True, exist_ok=True)
        DEFAULT_CONFIG.write_text(json.dumps(template, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        print(f"wrote template: {DEFAULT_CONFIG}")
        print("legacy mode: fill it in, then run xhh-sdk --config <path> doctor; prefer account login")
        return 0

    try:
        config = _load(args)
    except XhhError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        print("use `xhh-sdk account add ALIAS`, then `account login ALIAS --confirm`", file=sys.stderr)
        return 2

    try:
        client = XhhClient(config)
        def emit(data):
            _print(data, secret=(config.pkey, config.risk_token))
        if args.command == "doctor":
            from .web_signer import sign_web_request
            ready = {"_time", "nonce", "hkey", "_rnd"} <= set(sign_web_request("/bbs/app/link/tree"))
            emit({"config": "ok", "identity_masked": _mask_identity(config.heybox_id),
                  "protocol_mode": "web", "signer_kind": "python-web", "signer_executed": True,
                  "signer": "ok" if ready else "failed"})
            return 0 if ready else 1
        if args.command == "verify":
            emit(client.verify())
            return 0
        if args.command == "call":
            query = {}
            for pair in args.query:
                if "=" not in pair:
                    print(f"bad --query (want K=V): {pair}", file=sys.stderr)
                    return 2
                key, value = pair.split("=", 1)
                query[key] = value
            emit(client.call(args.route, query=query or None))
            return 0
        if args.command == "upload":
            emit([client.upload(f) for f in args.files])
            return 0
        if args.command == "drafts":
            emit(client.drafts())
            return 0
        if args.command == "posts":
            emit(client.my_posts())
            return 0
        if args.command == "read":
            emit(client.read_post(args.link_id))
            return 0
        if args.command == "edit-info":
            emit(client.edit_info(args.link_id))
            return 0
        if args.command == "creator-options":
            emit({"topic_index": client.topic_index(link_id=args.link_id),
                  "topic_selection": client.topic_selection()})
            return 0
        if args.command == "comments":
            emit(client.comment_thread(args.link_id, page=args.page,
                                         limit=args.limit, sort=args.sort))
            return 0
        if args.command == "sub-comments":
            emit(client.sub_comments(args.root_comment_id,
                                       lastval=args.lastval))
            return 0
        if args.command == "my-comments":
            emit(client.my_comments(offset=args.offset, limit=args.limit))
            return 0
        if args.command == "delete":
            if not (args.yes or args.confirm):
                print("refusing without --yes", file=sys.stderr)
                return 2
            emit(client.delete(args.link_id))
            return 0
        if args.command == "publish":
            raw = sys.stdin.read() if args.spec == "-" else Path(args.spec).read_text(encoding="utf-8")
            spec = json.loads(raw)
            post = Post(
                title=spec.get("title", ""), content=spec.get("content", ""),
                content_format=spec.get("content_format", "html"),
                hashtags=spec.get("hashtags", []),
                topic_ids=[str(t) for t in spec.get("topic_ids", [])],
                images=spec.get("images", []),
                cover_url=spec.get("cover_url"),
                post_type=str(spec.get("post_type", "1")),
                visibility=spec.get("visibility"),
                original=bool(spec.get("original", True)),
                draft=not args.publish,
                post_plan=spec.get("post_plan"),
                extra_declaration=spec.get("extra_declaration"),
            )
            emit(client.publish(post, confirm=args.publish))
            return 0
        if args.command == "comment":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.comment(args.link_id, args.text, is_cy=args.cy,
                                  confirm=True))
            return 0
        if args.command == "reply":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.reply(args.link_id, args.root_id, args.reply_id,
                                args.text, confirm=True))
            return 0
        if args.command == "delete-comment":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.delete_comment(args.link_id, args.comment_id,
                                         confirm=True))
            return 0
        if args.command == "favourite":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.favourite(args.link_id, folder_id=args.folder_id,
                                    confirm=True))
            return 0
        if args.command == "unfavourite":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.unfavourite(args.link_id, confirm=True))
            return 0
        if args.command == "follow-topic":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.follow_topic(args.topic_id, confirm=True))
            return 0
        if args.command == "unfollow-topic":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            emit(client.unfollow_topic(args.topic_id, confirm=True))
            return 0
        if args.command == "canary":
            if not args.confirm:
                print("refusing without --confirm", file=sys.stderr)
                return 2
            marker = "【xhh-sdk canary】临时评论，自动删除"
            client._assert_own_post(args.link_id)
            created = client.comment(args.link_id, marker, confirm=True)
            comment_id = str(created.get("comment_id") or "")
            if not comment_id:
                print("error: canary comment returned no id", file=sys.stderr)
                return 1
            try:
                def visible() -> bool:
                    return any(
                        str(node.get("commentid")) == comment_id
                        for floor in client.comment_thread(args.link_id,
                                                           sort="time_desc")
                        for node in [floor["root"], *floor["replies"]])

                at_once = visible()
                time.sleep(min(max(args.wait, 0), 120))
                after_wait = visible()
                emit({"link_id": args.link_id, "comment_id": comment_id,
                        "public_at_once": at_once,
                        "public_after_wait": after_wait,
                        "verdict": "PUBLIC" if after_wait else "NOT_PUBLIC"})
                return 0
            finally:
                client.delete_comment(args.link_id, comment_id, confirm=True)
        if args.command == "topic-feeds":
            data = client.transport.signed_request(
                "/bbs/app/topic/feeds",
                query={"topic_id": str(args.topic_id),
                       "offset": str(args.offset), "limit": str(args.limit),
                       "h_src": ""})
            emit(data.get("result") or {})
            return 0
        if args.command == "hashtag-feed":
            data = client.transport.signed_request(
                "/bbs/app/hashtag/link/list",
                query={"hashtag_id": str(args.hashtag_id), "hashtag_name": args.name,
                       "offset": str(args.offset), "limit": str(args.limit),
                       "h_src": ""})
            emit(data.get("result") or {})
            return 0
    except XhhError as exc:
        print(f"error: {_redact(str(exc), (config.pkey, config.risk_token))}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
