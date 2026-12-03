"""Drive the real Web QR HTTP state machine with an offline HTTPS handler."""
from __future__ import annotations

import contextlib
import io
import json
import socket
import sys
from pathlib import Path
import unittest
from unittest.mock import patch
import urllib.parse
import urllib.request
import urllib.response
from email.message import Message

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from xhh_sdk import web_auth as auth
from xhh_sdk.web_context import WebAuthContext, WebPublicParams, WebSessionContext
from xhh_sdk.web_signer import sign_web_nonbrowser, calc_hkey

UID = "12345678"
PKEY = "synthetic-web-session-only"
RISK = "synthetic-web-risk-only"
QR = "https://example.invalid/scan?qr=synthetic-challenge-only"


def context():
    return WebSessionContext(WebPublicParams("0123456789abcdef" * 2, "synthetic-1"), RISK)


def ok(result):
    return {"status": "ok", "result": result}


def confirmed():
    return ok({"error": "ok", "pkey": PKEY, "profile": {"heybox_id": UID},
               "account_detail": {"userid": UID}})


def responses():
    return [ok({"qr_url": QR, "expire": 180}), ok({"error": "wait"}),
            ok({"error": "ready"}), confirmed(),
            ok({"profile": {"heybox_id": UID}}), ok({"profile": {"heybox_id": UID}})]


class OfflineHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, replies, hook=None):
        super().__init__()
        self.replies = iter(replies)
        self.calls = []
        self.hook = hook

    def https_open(self, request):
        self.calls.append(request)
        if self.hook:
            self.hook(request, len(self.calls))
        reply = next(self.replies)
        if isinstance(reply, BaseException):
            raise reply
        cookies = []
        if isinstance(reply, tuple):
            reply, cookies = reply
        headers = Message()
        for value in cookies:
            headers.add_header("Set-Cookie", value)
        raw = reply if isinstance(reply, bytes) else json.dumps(reply).encode()
        response = urllib.response.addinfourl(io.BytesIO(raw), headers, request.full_url, 200)
        response.msg = "OK"
        return response


@contextlib.contextmanager
def offline(replies=None, hook=None):
    handler = OfflineHTTPS(responses() if replies is None else replies, hook)
    def opener(jar):
        return urllib.request.build_opener(urllib.request.ProxyHandler({}), auth._NoRedirect(),
            urllib.request.HTTPCookieProcessor(jar), handler)
    with patch.object(auth, "_opener", side_effect=opener), patch.object(
            auth.time, "sleep"), patch.object(socket.socket, "connect",
            side_effect=AssertionError("real network forbidden")):
        yield handler


class WebAuthTests(unittest.TestCase):
    def session(self, **options):
        return auth.WebAuthSession(WebAuthContext(context()), **options)

    def test_shared_context_cookie_budget_and_fresh_opener(self):
        states = []
        with offline() as handler:
            session = self.session()
            result = session.login(expected_identity=UID, on_state=states.append)
        self.assertEqual(states, [auth.QrState.WAITING, auth.QrState.SCANNED])
        self.assertEqual(result.pkey, PKEY)
        self.assertEqual(session.requests, 6)
        self.assertEqual(result.context, context())
        for index, request in enumerate(handler.calls):
            parsed = urllib.parse.urlsplit(request.full_url)
            params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            self.assertEqual(parsed.netloc, "api.xiaoheihe.cn")
            self.assertEqual(params["device_id"], [context().public.device_id])
            self.assertEqual(params["web_version"], ["synthetic-1"])
            self.assertEqual(params["x_app"], ["heybox_website"])
            self.assertEqual(params["app"], ["heybox" if index >= 4 else "web"])
            self.assertEqual(params["heybox_id"], [UID if index >= 4 else ""])
            self.assertNotIn("_rnd", params)
            self.assertEqual(params["hkey"], [calc_hkey(parsed.path, int(params["_time"][0]), params["nonce"][0])])
            self.assertLessEqual(request.timeout, 30)
            self.assertIn("x_xhh_tokenid=" + RISK, request.get_header("Cookie"))
            if index in (1, 2, 3):
                self.assertEqual(params["qr"], ["synthetic-challenge-only"])
            if index >= 4:
                for name in ("pkey", "user_pkey"):
                    self.assertIn(name + "=" + PKEY, request.get_header("Cookie"))

    def test_nonce_official_fixed_nonbrowser_formula(self):
        result = sign_web_nonbrowser(auth.QR_PATH, milliseconds=1700000000123, random_value=0.125)
        self.assertEqual(result["nonce"], "147A652C1A0C6620C64E025DA9A2433C")
        self.assertNotIn("_rnd", result)
        self.assertNotEqual(result, sign_web_nonbrowser(auth.QR_PATH,
            milliseconds=1700000000123, random_value=0.126))

    def test_candidate_requires_all_present_identities_and_cookies_to_agree(self):
        bad = [ok({"error": "ok", "profile": {"heybox_id": UID}}),
               ok({"error": "ok", "pkey": PKEY, "account_detail": {"userid": "bad"}}),
               ok({"error": "ok", "pkey": PKEY, "profile": {"heybox_id": UID},
                   "account_detail": {"userid": "999"}}),
               (confirmed(), ["user_heybox_id=999; Path=/; Secure"]),
               (confirmed(), ["user_pkey=synthetic-other; Path=/; Secure"])]
        for reply in bad:
            with self.subTest(reply=bad.index(reply)), offline([responses()[0], reply]) as handler:
                with self.assertRaises(auth.WebAuthError):
                    self.session().login()
                self.assertEqual(len(handler.calls), 2)

    def test_binding_and_original_identity_must_match(self):
        with offline([responses()[0], confirmed()]) as handler:
            with self.assertRaisesRegex(auth.WebAuthError, "no candidate"):
                self.session().login(expected_identity="999")
            self.assertEqual(len(handler.calls), 2)
        for result in ({"user": {"userid": "999"}}, {"user": {"userid": UID}},
                       {"account_detail": {"userid": UID}, "profile": {"heybox_id": "999"}}, {}):
            with offline([responses()[0], confirmed(), ok(result)]):
                with self.assertRaises(auth.WebAuthError) as error:
                    self.session().login()
                self.assertEqual(error.exception.code, "web_identity_unverified")

    def test_unrestorable_fresh_cookie_dependency(self):
        replies = [(responses()[0], ["challenge_marker=synthetic-marker; Path=/; Secure"]),
                   confirmed(), ok({"profile": {"heybox_id": UID}}), {"status": "login"}]
        with offline(replies) as handler:
            with self.assertRaises(auth.WebAuthError) as error:
                self.session().login()
        self.assertEqual(error.exception.code, "web_context_unrestorable")
        self.assertIn("challenge_marker", handler.calls[2].get_header("Cookie"))
        self.assertNotIn("challenge_marker", handler.calls[3].get_header("Cookie"))

    def test_terminal_unknown_risk_structure_network_and_dates(self):
        bad = [ok({"error": "unobserved-expired-enum"}), ok({"error": {}}),
               {"status": "lack_token"}, {"status": "show_captcha"},
               {"status": "need_google_check"}, {"status": []}, [], b"{broken",
               b"{\"status\":\"ok\",\"status\":\"ok\"}", b"x" * (auth._MAX_RESPONSE + 1),
               OSError("synthetic-secret-url")]
        for reply in bad:
            with self.subTest(type=type(reply).__name__), offline([responses()[0], reply]):
                with self.assertRaises(auth.WebAuthError) as error:
                    self.session().login()
                self.assertNotIn("synthetic-secret-url", str(error.exception))
        with offline([ok({"qr_url": QR, "expire": "2000-01-01T00:00:00Z"})]) as handler:
            with self.assertRaises(auth.WebAuthError) as error:
                self.session().login()
            self.assertEqual(error.exception.code, "web_challenge_expired")
            self.assertEqual(len(handler.calls), 1)

    def test_single_use_budget_deadline_and_cancel(self):
        with offline([responses()[0], confirmed(), responses()[4]]) as handler:
            session = self.session(max_requests=3)
            with self.assertRaises(auth.WebAuthError) as error:
                session.login()
            self.assertEqual(error.exception.code, "web_budget_exhausted")
            self.assertEqual(len(handler.calls), 3)
            with self.assertRaises(auth.WebAuthError):
                session.login()
        for code in ("web_cancelled", "web_deadline_exceeded"):
            with offline() as handler:
                session = self.session(cancelled=lambda: code == "web_cancelled")
                if code == "web_deadline_exceeded":
                    session.deadline = 0
                with self.assertRaises(auth.WebAuthError) as error:
                    session.login()
                self.assertEqual(error.exception.code, code)
                self.assertFalse(handler.calls)

    def test_deadline_and_cancel_at_each_verification_boundary(self):
        for boundary in (3, 4):
            for condition in ("cancel", "deadline"):
                stopped = [False]
                session = None
                def hook(request, index):
                    if index == boundary:
                        stopped[0] = True
                        if condition == "deadline":
                            session.deadline = 0
                with offline([responses()[0], confirmed(), responses()[4], responses()[4]], hook) as handler:
                    session = self.session(cancelled=lambda: stopped[0] and condition == "cancel")
                    with self.assertRaises(auth.WebAuthError) as error:
                        session.login()
                    self.assertEqual(error.exception.code, "web_cancelled" if condition == "cancel"
                                     else "web_deadline_exceeded")
                    self.assertEqual(len(handler.calls), boundary)

    def test_bad_challenges_and_redirects_are_never_fetched(self):
        for url in (QR + "&qr=duplicate", "file:///private?qr=x", "https://example.invalid/no-token"):
            with offline([ok({"qr_url": url})]) as handler:
                with self.assertRaises(auth.WebAuthError):
                    self.session().login()
                self.assertEqual(len(handler.calls), 1)
        for destination in ("https://evil.invalid/", auth.API + auth.IDENTITY_PATH):
            with self.assertRaises(auth.WebAuthError):
                auth._NoRedirect().redirect_request(None, None, 302, "", {}, destination)

    def test_secrets_do_not_appear_in_repr(self):
        for value in (context(), auth.QrChallenge(QR, "synthetic-challenge-only", 1),
                      auth.CandidateWebSession(PKEY, UID), auth.VerifiedWebSession(PKEY, UID, context())):
            for secret in (PKEY, RISK, QR, "synthetic-challenge-only", UID):
                self.assertNotIn(secret, repr(value))


if __name__ == "__main__":
    unittest.main()
