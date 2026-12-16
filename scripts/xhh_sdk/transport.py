"""Python Web HTTP transport and authenticated COS uploads."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone
from email.utils import parsedate_to_datetime

from .config import XhhConfig
from .exceptions import (
    SDKDiagnostic,
    XhhAPIError,
    XhhAuthError,
    XhhCaptchaError,
    XhhConfigError,
    XhhRateLimitError,
    XhhTransportError,
)
from .web_signer import V16_RND_ROUTES, calc_rnd_v16, sign_web_nonbrowser, sign_web_request

_RATE_LIMIT_MARK = "发帖频率过快"
_SESSION_FIELDS = frozenset({"pkey", "user_pkey", "x_pkey", "heybox_id",
                             "user_heybox_id", "x_heybox_id"})
_WEB_PROTECTED_QUERY = _SESSION_FIELDS | frozenset({
    "_time", "nonce", "hkey", "_rnd", "version", "os_type", "x_os_type",
    "app", "x_app", "x_client_type", "x_client_version", "channel", "imei", "device_info",
    "device_id", "web_version",
})


def _retry_after_seconds(headers) -> int | None:
    raw = headers.get("Retry-After") if headers is not None else None
    if raw is None:
        return None
    value = str(raw).strip()
    if value.isdigit():
        return int(value)
    try:
        deadline = parsedate_to_datetime(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return max(0, math.ceil(deadline.timestamp() - time.time()))


def _hmac_sha1(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha1).digest()


def _comment_create_wire_payload(payload: dict) -> dict:
    """Normalize the transmitted comment form without changing caller fingerprints."""
    wire = dict(payload)
    for key in ("root_id", "reply_id"):
        value = wire.get(key)
        wire[key] = "-1" if value in (None, "") else str(value)
    wire["is_cy"] = 1 if wire.get("is_cy") in (1, "1", True) else 0
    if not wire.get("imgs"):
        wire.pop("imgs", None)
    return wire


def cos_authorization(secret_id: str, secret_key: str, method: str, path: str,
                      *, host: str, start: int, end: int) -> str:
    """Tencent COS V5 signature.

    The signKey is the HEX TEXT of the first HMAC digest, not its raw bytes;
    raw bytes produce SignatureDoesNotMatch even with an identical StringToSign.
    """
    key_time = f"{start};{end}"
    sign_key = _hmac_sha1(secret_key.encode(), key_time.encode()).hex().encode()
    header_string = f"host={urllib.parse.quote(host, safe='')}"
    http_string = f"{method.lower()}\n{path}\n\n{header_string}\n"
    sha1_http = hashlib.sha1(http_string.encode()).hexdigest()
    string_to_sign = f"sha1\n{key_time}\n{sha1_http}\n"
    signature = hmac.new(sign_key, string_to_sign.encode(), hashlib.sha1).hexdigest()
    return (f"q-sign-algorithm=sha1&q-ak={secret_id}"
            f"&q-sign-time={key_time}&q-key-time={key_time}"
            f"&q-header-list=host&q-url-param-list=&q-signature={signature}")


class Transport:
    """Owns the HTTP calls and the signer for one account."""


    def __init__(self, config: XhhConfig) -> None:
        config.validate()
        self.config = config



    # -- helpers -----------------------------------------------------------

    def _open(self, request: urllib.request.Request) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=self.config.timeout) as r:
                return r.read(4 * 1024 * 1024 + 1)
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                raise XhhRateLimitError(
                    "platform throttled the request",
                    code="rate_limited",
                    retry_after_seconds=_retry_after_seconds(exc.headers),
                ) from exc
            if exc.code in (401, 403):
                raise XhhAuthError(
                    "platform rejected the session (login required or expired)") from exc
            raise XhhAPIError(
                f"HTTP {exc.code}",
                status=f"HTTP_{exc.code}",
                retry_allowed=exc.code >= 500 or exc.code == 408,
            ) from exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                socket.timeout, ConnectionError, OSError) as exc:
            raise XhhTransportError(f"request failed: {exc}") from exc

    def _decode(self, body: bytes) -> dict:
        if len(body) > 4 * 1024 * 1024:
            raise XhhAPIError("response too large")
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise XhhAPIError("response is not valid JSON") from exc
        if not isinstance(data, dict):
            raise XhhAPIError("response is not a JSON object")
        return data

    @staticmethod
    def _check_status(data: dict) -> None:
        status = data.get("status")
        msg = str(data.get("msg") or "")
        if status in ("ok", "success"):
            return
        normalized_status = str(status).casefold()
        if normalized_status in {"show_captcha", "captcha", "verify_captcha"}:
            raise XhhCaptchaError(
                "platform requires interactive captcha verification",
                code="captcha_required",
            )
        if normalized_status in {"http_429", "429"}:
            raise XhhRateLimitError(
                "platform throttled the request",
                code="rate_limited",
            )
        if status in ("login", "relogin"):
            raise XhhAuthError(
                "platform says: login required (请登录后使用该功能)",
                code="session_expired",
            )
        if _RATE_LIMIT_MARK in msg:
            raise XhhRateLimitError(
                f"platform throttled the action: {msg}",
                code="rate_limited",
            )
        raise XhhAPIError(f"platform returned status={status!r} msg={msg!r}",
                          status=str(status or ""),
                          retry_allowed=False)

    @classmethod
    def _checked_response(cls, path: str, data: dict) -> dict:
        # Creator metadata is the one observed endpoint without an envelope.
        if (path.rstrip("/") == "/bbs/app/api/topic/index"
                and not {"status", "msg", "error", "code"}.intersection(data)
                and all(isinstance(data.get(key), list) for key in
                        ("post_article_plan", "post_pic_link_plan", "extra_declaration_choice"))
                and isinstance(data.get("topics_list_v2"), dict)):
            return {"status": "ok", "result": data}
        cls._check_status(data)
        return data

    # -- protocol selection ------------------------------------------------

    def signed_request(self, path: str, *, query: dict | None = None,
                       payload: dict | None = None, extra_cookies: dict | None = None) -> dict:
        return self.web_signed_request(path, query=query, payload=payload, extra_cookies=extra_cookies)

    # -- Web signing ------------------------------------------------------

    # -- session-aware upload POST ----------------------------------------

    def web_request(self, path: str, payload: dict) -> dict:
        return self.web_signed_request(path, payload=payload)

    def web_signed_request(self, path: str, *, query: dict | None = None,
                           payload: dict | None = None,
                           method: str | None = None,
                           extra_cookies: dict | None = None) -> dict:
        """Pure-Python Web signing; payload selects POST unless GET/POST is explicit."""
        if not isinstance(path, str) or not re.fullmatch(r"/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+/?", path):
            raise XhhConfigError("Web request path must be an API route without query or fragment")
        if path.split("/")[1] in ("chat_group", "chatroom"):
            raise XhhConfigError("group and chatroom routes are not supported by this Web tool")
        if _WEB_PROTECTED_QUERY.intersection(query or {}):
            raise XhhConfigError("query cannot override protected Web account, signature or channel fields")
        req_method = method if method is not None else ("POST" if payload is not None else "GET")
        if req_method not in ("GET", "POST"):
            raise XhhConfigError("Web request method must be GET or POST")
        if req_method == "GET" and payload is not None:
            raise XhhConfigError("Web GET requests cannot carry a payload")
        cookie = self.config.cookie_web
        web_risk = (self.config.web_context.risk_token if self.config.web_context is not None
                    else self.config.risk_token)
        for name, value in (extra_cookies or {}).items():
            if name in _SESSION_FIELDS or (name == "x_xhh_tokenid" and web_risk is not None):
                raise XhhConfigError("extra cookies cannot override protected session fields")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", name) or not value:
                raise XhhConfigError("invalid extra cookie name or value")
            if any(ord(c) < 33 or ord(c) > 126 or c == ";" for c in str(value)):
                raise XhhConfigError("invalid extra cookie value")
            cookie += f" {name}={value};"
        web_context = self.config.web_context
        quad = sign_web_nonbrowser(path) if web_context is not None else sign_web_request(path)
        clean_route = "/" + "/".join(p for p in path.split("/") if p)
        is_web_post = clean_route == "/bbs/app/api/link/post" and req_method == "POST"
        is_web_comment = clean_route == "/bbs/app/comment/create" and req_method == "POST"
        is_v16_post = clean_route in V16_RND_ROUTES and req_method == "POST"
        params = {
            "os_type": "web",
            "app": "heybox",
            "x_client_type": "weboutapp",
            "x_client_version": "",
            "x_os_type": "Windows",
            "x_app": "heybox",
            "heybox_id": self.config.heybox_id,
            **{key: value for key, value in quad.items() if key != "_rnd"},
            **(query or {}),
        }
        if is_v16_post:
            params["_rnd"] = quad.get("_rnd") or calc_rnd_v16(int(quad["_time"]), quad["nonce"], path)
        if web_context is not None:
            params.update(web_context.public.query(self.config.heybox_id))
        if is_web_comment:
            if web_context is None:
                params.update({"x_os_type": "Windows", "web_version": "2.5"})
            params.update({
                "app": "heybox",
                "os_type": "web",
                "x_app": "heybox_website",
                "x_client_type": "web",
                "client_type": "web",
                "heybox_id": self.config.heybox_id,
            })
            params.pop("x_client_version", None)
        origin = self.config.web_origin
        user_agent = self.config.user_agent_web
        if web_context is not None:
            origin = web_context.public.origin
            user_agent = web_context.public.user_agent
        url = self.config.api_base.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
        headers = {
            "User-Agent": user_agent,
            "Referer": origin + "/",
            "Origin": origin,
            "Cookie": cookie,
            "Accept": "application/json, text/plain, */*",
        }
        quote_via = urllib.parse.quote if is_web_post else urllib.parse.quote_plus
        wire_payload = (_comment_create_wire_payload(payload)
                        if is_web_comment and isinstance(payload, dict) else payload)
        data = urllib.parse.urlencode(wire_payload, quote_via=quote_via).encode("utf-8") if payload is not None else None
        if req_method == "POST":
            headers["Content-Type"] = ("application/x-www-form-urlencoded;charset=UTF-8"
                                       if is_web_post or is_web_comment
                                       else "application/x-www-form-urlencoded")
        body = self._open(urllib.request.Request(url, data=data, headers=headers, method=req_method))
        parsed = self._decode(body)
        if is_web_post and parsed.get("status") == "failed" and type(parsed.get("msg")) is str:
            diagnostic = {
                "缺失参数": SDKDiagnostic.WEB_POST_MISSING_PARAMETER,
                "发布功能暂不可用": SDKDiagnostic.WEB_POST_PUBLISHING_UNAVAILABLE,
            }.get(parsed["msg"])
            if diagnostic is not None:
                raise XhhAPIError("Web post failed", status="failed", diagnostic=diagnostic)
        return self._checked_response(path, parsed)

    # -- COS ---------------------------------------------------------------
    def put_cos(self, endpoint: str, key: str, data: bytes, *,
                secret_id: str, secret_key: str, session_token: str,
                mime: str) -> None:
        """PUT the object bytes with a V5 signature for the addressed host."""
        host = urllib.parse.urlsplit(endpoint).hostname or ""
        now = int(time.time())
        authorization = cos_authorization(secret_id, secret_key, "put", key,
                                          host=host, start=now - 60, end=now + 3600)
        headers = {
            "Authorization": authorization,
            "x-cos-security-token": session_token,
            "Content-Type": mime,
            "Content-Length": str(len(data)),
            "User-Agent": self.config.user_agent_web,
        }
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(endpoint, data=data, headers=headers,
                                           method="PUT"),
                    timeout=max(120.0, self.config.timeout)) as r:
                r.read(1024)
        except urllib.error.HTTPError as exc:
            raise XhhAPIError(f"COS upload rejected: HTTP {exc.code}",
                              status=f"HTTP_{exc.code}") from exc
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError,
                socket.timeout, ConnectionError, OSError) as exc:
            raise XhhTransportError(f"COS upload failed: {exc}") from exc
