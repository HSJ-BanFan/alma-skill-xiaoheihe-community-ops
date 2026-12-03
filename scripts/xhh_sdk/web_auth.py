"""One bounded, unauthenticated Web QR session. No browser or App transport."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import http.client
import http.cookiejar
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request

from .exceptions import XhhConfigError
from .identity import identity_matches
from .web_context import (WebAuthContext, WebSessionContext, cookie_value,
                          numeric_uid, _unique_object)
from .web_signer import sign_web_nonbrowser

API = "https://api.xiaoheihe.cn"
QR_PATH = "/account/get_qrcode_url/"
STATE_PATH = "/account/qr_state/"
IDENTITY_PATH = "/account/restore_login"
_PATHS = {QR_PATH, STATE_PATH, IDENTITY_PATH}
_MAX_RESPONSE = 256 * 1024
_AUTH_COOKIES = {"pkey", "user_pkey", "heybox_id", "user_heybox_id"}


class WebAuthError(XhhConfigError):
    """A closed diagnostic. Never include server messages, URLs or credentials."""

    def __init__(self, code: str):
        super().__init__("Web QR login stopped; no candidate was saved", code=code)


@dataclass(frozen=True, slots=True)
class QrChallenge:
    qr_url: str = field(repr=False)
    token: str = field(repr=False)
    expire_raw: str | int | float | None = field(repr=False)
    expires_at: float | None = field(default=None, repr=False)


class QrState(Enum):
    WAITING = "waiting"
    SCANNED = "scanned"
    CANDIDATE = "candidate"


@dataclass(frozen=True, slots=True)
class CandidateWebSession:
    pkey: str = field(repr=False)
    identity: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class VerifiedWebSession:
    pkey: str = field(repr=False)
    identity: str = field(repr=False)
    context: WebSessionContext = field(repr=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Even an allowed redirect would be a new request with its own budget.
        raise WebAuthError("web_redirect_rejected")


def _cookie_scope(cookie) -> bool:
    domain = cookie.domain.lstrip(".")
    return (domain in {"api.xiaoheihe.cn", "xiaoheihe.cn"}
            and (domain == "api.xiaoheihe.cn" or cookie.domain_specified)
            and any(http.cookiejar.request_path(urllib.request.Request(API + path)) == cookie.path
                    or path.startswith(cookie.path.rstrip("/") + "/") for path in _PATHS))


class _ApiCookiePolicy(http.cookiejar.DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return _cookie_scope(cookie) and super().set_ok(cookie, request)


def _opener(jar):
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(),
                                      urllib.request.HTTPCookieProcessor(jar))


def _set_cookie(jar, name, value):
    jar.set_cookie(http.cookiejar.Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain="api.xiaoheihe.cn", domain_specified=False, domain_initial_dot=False,
        path="/", path_specified=True, secure=True, expires=None, discard=True,
        comment=None, comment_url=None, rest={"HttpOnly": None}, rfc2109=False))


def _derived_cookies(jar, candidate, context, *, include_risk=True):
    for name in ("pkey", "user_pkey"):
        _set_cookie(jar, name, candidate.pkey)
    for name in ("heybox_id", "user_heybox_id"):
        _set_cookie(jar, name, candidate.identity)
    if include_risk and context.risk_token:
        _set_cookie(jar, "x_xhh_tokenid", context.risk_token)


def _check_cookies(jar, candidate):
    for cookie in jar:
        if cookie.is_expired() or not _cookie_scope(cookie) or cookie.name not in _AUTH_COOKIES:
            continue
        expected = candidate.pkey if "pkey" in cookie.name else candidate.identity
        if cookie.value != expected:
            raise WebAuthError("web_cookie_conflict")


def _result(data):
    if not isinstance(data, dict):
        raise WebAuthError("web_response_invalid")
    status = data.get("status")
    if not isinstance(status, str):
        raise WebAuthError("web_response_invalid")
    if status in {"lack_token", "show_captcha", "captcha", "verify_captcha",
                  "need_google_check", "name_verify", "need_alipay_verify",
                  "need_bind_phone", "need_phone_code"}:
        raise WebAuthError("web_interaction_required")
    if status in {"login", "relogin"}:
        raise WebAuthError("web_session_expired")
    if status != "ok" or not isinstance(data.get("result"), dict):
        raise WebAuthError("web_response_rejected")
    return data["result"]


def _challenge(result):
    url = result.get("qr_url")
    if not isinstance(url, str) or not 1 <= len(url.encode("utf-8")) <= 8192:
        raise WebAuthError("web_challenge_invalid")
    if any(ord(c) < 32 or ord(c) == 127 for c in url):
        raise WebAuthError("web_challenge_invalid")
    try:
        parsed = urllib.parse.urlsplit(url)
        values = urllib.parse.parse_qs(parsed.query, strict_parsing=True, max_num_fields=64)
        tokens = values.get("qr", [])
        if (parsed.scheme not in {"https", "http"} or not parsed.hostname
                or parsed.username or parsed.password or len(tokens) != 1
                or not cookie_value(tokens[0]) or len(tokens[0]) > 2048):
            raise ValueError()
    except ValueError:
        raise WebAuthError("web_challenge_invalid") from None
    raw = result.get("expire")
    if (raw is not None and (type(raw) not in (int, float, str)
            or isinstance(raw, (int, float)) and not math.isfinite(raw)
            or isinstance(raw, str) and len(raw) > 128)):
        raise WebAuthError("web_challenge_invalid")
    expires_at = None
    if isinstance(raw, str):
        try:
            date = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if date.tzinfo is not None:
                expires_at = date.timestamp()
        except ValueError:
            pass  # Numeric values and ambiguous dates have no established unit.
    return QrChallenge(url, tokens[0], raw, expires_at)


def _web_uid(result):
    identities = set()
    for name, key in (("profile", "heybox_id"), ("account_detail", "userid")):
        if name in result:
            container = result[name]
            if not isinstance(container, dict) or key not in container:
                raise WebAuthError("web_candidate_invalid")
            identity = numeric_uid(container[key])
            if identity is None:
                raise WebAuthError("web_candidate_invalid")
            identities.add(identity)
    if len(identities) != 1:
        raise WebAuthError("web_identity_conflict")
    return identities.pop()


def _verified_web_identity(result, expected):
    try:
        return _web_uid(result) == expected and identity_matches(result, expected)
    except WebAuthError:
        return False


def _candidate(result, jar):
    pkey = result.get("pkey")
    if not cookie_value(pkey):
        raise WebAuthError("web_candidate_invalid")
    candidate = CandidateWebSession(pkey, _web_uid(result))
    if not identity_matches(result, candidate.identity):
        raise WebAuthError("web_identity_conflict")
    _check_cookies(jar, candidate)
    return candidate


class WebAuthSession:
    """Own a single challenge, jar, deadline and budget through both verifications."""

    def __init__(self, context: WebAuthContext, *, timeout: float = 180,
                 max_requests: int = 128, cancelled=None):
        if (not isinstance(context, WebAuthContext) or type(timeout) not in (float, int)
                or not math.isfinite(timeout) or not 0 < timeout <= 3600
                or type(max_requests) is not int or not 3 <= max_requests <= 1000):
            raise WebAuthError("web_limits_invalid")
        self.context = context
        self.deadline = time.monotonic() + timeout
        self.max_requests = max_requests
        self.requests = 0
        self.cancelled = cancelled or (lambda: False)
        self.jar = http.cookiejar.CookieJar(policy=_ApiCookiePolicy())
        if context.session.risk_token:
            _set_cookie(self.jar, "x_xhh_tokenid", context.session.risk_token)
        self.opener = _opener(self.jar)
        self.challenge = None
        self.finished = False

    def check_active(self):
        if self.cancelled():
            raise WebAuthError("web_cancelled")
        if time.monotonic() >= self.deadline:
            raise WebAuthError("web_deadline_exceeded")
        if self.challenge and self.challenge.expires_at is not None:
            if time.time() >= self.challenge.expires_at:
                raise WebAuthError("web_challenge_expired")

    def _request(self, path, *, candidate=None, opener=None):
        self.check_active()
        if path not in _PATHS:
            raise WebAuthError("web_route_rejected")
        if self.requests >= self.max_requests:
            raise WebAuthError("web_budget_exhausted")
        self.requests += 1
        identity = candidate.identity if candidate else ""
        params = self.context.session.public.query(identity,
            app="heybox" if path == IDENTITY_PATH else "web")
        params.update(sign_web_nonbrowser(path))
        if path == STATE_PATH:
            params["qr"] = self.challenge.token
        public = self.context.session.public
        request = urllib.request.Request(API + path + "?" + urllib.parse.urlencode(params),
            headers={"User-Agent": public.user_agent, "Origin": public.origin,
                     "Referer": public.origin + "/", "Accept": "application/json"})
        try:
            with (opener or self.opener).open(request, timeout=min(
                    self.context.request_timeout, self.deadline - time.monotonic())) as response:
                if response.geturl() != request.full_url or response.status != 200:
                    raise WebAuthError("web_response_rejected")
                raw = response.read(_MAX_RESPONSE + 1)
            self.check_active()
            if len(raw) > _MAX_RESPONSE:
                raise WebAuthError("web_response_too_large")
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except WebAuthError:
            raise
        except (urllib.error.URLError, http.client.HTTPException, OSError):
            raise WebAuthError("web_network_uncertain") from None
        except (ValueError, UnicodeError, RecursionError):
            raise WebAuthError("web_response_invalid") from None
        return _result(data)

    def login(self, *, expected_identity: str = "", on_challenge=None, on_state=None) -> VerifiedWebSession:
        if self.finished or self.challenge is not None:
            raise WebAuthError("web_session_already_used")
        if expected_identity and numeric_uid(expected_identity) != expected_identity:
            raise WebAuthError("web_identity_invalid")
        try:
            self.challenge = _challenge(self._request(QR_PATH))
            self.check_active()
            if on_challenge:
                on_challenge(self.challenge)
            while True:
                result = self._request(STATE_PATH)
                error = result.get("error")
                if error in ("wait", "ready"):
                    state = QrState.WAITING if error == "wait" else QrState.SCANNED
                    if on_state:
                        on_state(state)
                    self.check_active()
                    time.sleep(min(1.5, max(0, self.deadline - time.monotonic())))
                    continue
                if error != "ok":
                    raise WebAuthError("web_state_unknown")
                candidate = _candidate(result, self.jar)
                if expected_identity and candidate.identity != expected_identity:
                    raise WebAuthError("web_identity_conflict")
                _derived_cookies(self.jar, candidate, self.context.session, include_risk=False)
                original = self._request(IDENTITY_PATH, candidate=candidate)
                _check_cookies(self.jar, candidate)
                if not _verified_web_identity(original, candidate.identity):
                    raise WebAuthError("web_identity_unverified")
                fresh_jar = http.cookiejar.CookieJar(policy=_ApiCookiePolicy())
                _derived_cookies(fresh_jar, candidate, self.context.session)
                try:
                    fresh = self._request(IDENTITY_PATH, candidate=candidate, opener=_opener(fresh_jar))
                    _check_cookies(fresh_jar, candidate)
                    if not _verified_web_identity(fresh, candidate.identity):
                        raise WebAuthError("web_identity_unverified")
                except WebAuthError as exc:
                    if exc.code in {"web_cancelled", "web_deadline_exceeded", "web_budget_exhausted",
                                    "web_challenge_expired", "web_interaction_required"}:
                        raise
                    raise WebAuthError("web_context_unrestorable") from None
                self.check_active()
                return VerifiedWebSession(candidate.pkey, candidate.identity, self.context.session)
        finally:
            self.finished = True
