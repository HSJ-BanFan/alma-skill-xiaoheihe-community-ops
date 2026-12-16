"""Synthetic wire and CLI checks. No live publishing or visibility evidence."""
import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlencode, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import xhh
from messages import compose
from operations import Journal
from xhh_sdk.client import XhhClient
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhAPIError, XhhConfigError
from xhh_sdk.payload import Post
from xhh_sdk.transport import Transport
from xhh_sdk.web_signer import calc_rnd_v16, sign_web_request

POST_ROUTE = "/bbs/app/api/link/post"
COMMENT_ROUTE = "/bbs/app/comment/create"
QUAD = {"_time": "1700000000", "nonce": "synthetic-nonce", "hkey": "synthetic-hkey",
        "_rnd": "15:synthetic-existing-rnd", "version": "999.0.4"}
WEB_QUERY = {"os_type": "web", "app": "heybox", "x_client_type": "weboutapp",
             "x_client_version": "", "x_os_type": "Windows", "x_app": "heybox",
             "heybox_id": "101", "_time": QUAD["_time"], "nonce": QUAD["nonce"],
             "hkey": QUAD["hkey"], "version": QUAD["version"]}
PRIVATE = "SYNTHETIC_PRIVATE_UPSTREAM_9a8b"
BODY = "SYNTHETIC_PRIVATE_BODY_c7d6"


class Response:
    def __init__(self, value):
        self.body = json.dumps(value, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=None):
        return self.body


class WebPostContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="xhh-synthetic-post-")
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.config = XhhConfig(pkey="synthetic-session", heybox_id="101", protocol_mode="web")
        self.requests = []
        self.response = {"status": "ok", "result": {"link_id": "801"}}
        open_patch = patch("urllib.request.urlopen", side_effect=self.respond)
        self.addCleanup(open_patch.stop)
        open_patch.start()
        sign_patch = patch("xhh_sdk.transport.sign_web_request", return_value=QUAD)
        self.addCleanup(sign_patch.stop)
        self.sign = sign_patch.start()

    def respond(self, request, timeout=None):
        self.requests.append(request)
        if isinstance(self.response, Exception):
            raise self.response
        return Response(self.response)

    def assert_wire(self, request, path, method, query, payload=None):
        self.assertEqual(urlsplit(request.full_url).path, path)
        self.assertEqual(request.get_method(), method)
        self.assertEqual(parse_qs(urlsplit(request.full_url).query, keep_blank_values=True),
                         {key: [str(value)] for key, value in query.items()})
        is_web_post = path.rstrip("/") == POST_ROUTE and method == "POST"
        expected_encoder = {"quote_via": quote} if is_web_post else {}
        self.assertEqual(request.data,
                         urlencode(payload, **expected_encoder).encode("utf-8")
                         if payload is not None else None)
        self.assertEqual(request.get_header("Cookie"), self.config.cookie_web)
        self.assertEqual(request.get_header("Origin"), self.config.web_origin)
        self.assertEqual(request.get_header("Referer"), self.config.web_origin + "/")
        self.assertEqual(request.get_header("User-agent"), self.config.user_agent_web)
        expected_content_type = (
            "application/x-www-form-urlencoded;charset=UTF-8"
            if is_web_post else "application/x-www-form-urlencoded"
        )
        self.assertEqual(request.get_header("Content-type"),
                         expected_content_type if method == "POST" else None)

    def cli(self, data, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors), \
                patch("xhh.load_config", return_value=self.config), \
                patch.object(XhhClient, "account_info", return_value={"heybox_id": "101"}):
            code = xhh.main(["--data-dir", str(data), *args])
        self.assertEqual(errors.getvalue(), "")
        return code, json.loads(output.getvalue()), output.getvalue()

    def send(self, data, prepared):
        return self.cli(data, "send", "--prepared-json", json.dumps(prepared, ensure_ascii=False),
                        "--operation-id", "synthetic-boundary", "--confirm")

    def assert_closed_metadata(self, data, forbidden):
        operation = Journal(data).read("101", "synthetic-boundary")
        self.assertEqual(operation["status"], "uncertain")
        self.assertIsNone(operation["receipt"])
        self.assertNotIn("diagnostic", operation)
        self.assertEqual(operation["context"]["expected"]["emoji_ids"], ["cube:32"])
        with contextlib.closing(sqlite3.connect(data / "operations.sqlite3")) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual([row[1] for row in connection.execute("PRAGMA table_info(operations)")],
                             ["uid", "operation_id", "fingerprint", "kind", "status", "receipt", "updated_at"])
            self.assertEqual(connection.execute("SELECT status,receipt FROM operations").fetchall(),
                             [("uncertain", None)])
            dump = "\n".join(connection.iterdump())
        for sentinel in [BODY, PRIVATE, "diagnostic", *forbidden]:
            self.assertNotIn(sentinel, dump)

    def test_web_post_sends_existing_rnd_with_unchanged_create_and_edit_payload_bytes(self):
        client = XhhClient(self.config)
        for edit_id in (None, "801"):
            with self.subTest(edit_id=edit_id):
                post = Post(content="<p>native <span data-emoji=\"cube_笑cry\"></span></p>",
                            images=["https://example.invalid/synthetic-sticker.png"],
                            edit_link_id=edit_id, post_format="article", content_format="html")
                payload = post.build(protocol="web")
                self.assertEqual(payload["link_tag"], "11")
                self.assertEqual(payload.get("link_id"), edit_id)
                client.publish(post, upload_local=False)
                query = parse_qs(urlsplit(self.requests[-1].full_url).query)
                self.assertEqual(query.get("_rnd"), [QUAD["_rnd"]])
                self.assert_wire(self.requests[-1], POST_ROUTE, "POST", {**WEB_QUERY, "_rnd": QUAD["_rnd"]}, payload)
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.sign.call_count, 2)

    def test_normalized_post_route_includes_rnd_for_explicit_post(self):
        Transport(self.config).web_signed_request(POST_ROUTE + "/", method="POST")
        self.assert_wire(self.requests[-1], POST_ROUTE + "/", "POST", {**WEB_QUERY, "_rnd": QUAD["_rnd"]})

    def test_recognized_failure_preserves_sdk_status(self):
        for message in ("缺失参数", "发布功能暂不可用"):
            with self.subTest(message=message):
                self.response = {"status": "failed", "msg": message}
                with self.assertRaises(XhhAPIError) as caught:
                    Transport(self.config).web_signed_request(POST_ROUTE, payload={"draft": "1"})
                self.assertEqual(caught.exception.status, "failed")

    def test_recognized_failed_posts_report_fixed_cli_diagnostics_without_resending_or_persisting_text(self):
        for index, (message, token) in enumerate([
                ("缺失参数", "web_post_missing_parameter"),
                ("发布功能暂不可用", "web_post_publishing_unavailable")]):
            with self.subTest(message=message):
                data = self.folder / str(index)
                prepared = compose({"kind": "post", "content": [{"type": "text", "text": BODY},
                    {"type": "native_emoji", "id": "cube:32"}]}, data)
                self.response = {"status": "failed", "msg": message, "private": PRIVATE}
                before = len(self.requests)
                code, value, output = self.send(data, prepared)
                self.assertEqual(code, 1)
                self.assertFalse(value["ok"])
                self.assertEqual(value["error"], {"code": "write_uncertain", "retry_allowed": False,
                    "diagnostic": {"code": token, "path": POST_ROUTE, "status": "failed", "message": message}})
                self.assertEqual(value["data"]["operation"]["status"], "uncertain")
                self.assertIsNone(value["data"]["receipt"])
                for sentinel in (PRIVATE, BODY, "Traceback", "platform returned"):
                    self.assertNotIn(sentinel, output)
                self.assert_closed_metadata(data, [message, token])
                code, second, _ = self.send(data, prepared)
                self.assertEqual(code, 1)
                self.assertEqual(second["error"], {"code": "operation_pending_or_uncertain", "retry_allowed": False})
                self.assertEqual(len(self.requests) - before, 1)
                code, lookup, output = self.cli(data, "operation", "synthetic-boundary")
                self.assertEqual(code, 0)
                self.assertEqual(lookup["data"]["status"], "uncertain")
                self.assertNotIn("diagnostic", output)

    def test_unknown_or_arbitrary_failures_never_project_private_messages(self):
        forged = XhhAPIError(PRIVATE)
        forged.diagnostic = {"message": PRIVATE}
        failures = [{"status": "failed", "msg": PRIVATE, "body": BODY},
                    {"status": "other-" + PRIVATE, "msg": "缺失参数"},
                    {"status": "failed", "msg": "缺失参数 " + PRIVATE},
                    {"status": "failed", "msg": {"private": PRIVATE}},
                    {"status": "failed", "msg": [PRIVATE]}, RuntimeError(PRIVATE + BODY), forged]
        for index, failure in enumerate(failures):
            with self.subTest(index=index):
                data = self.folder / str(index)
                prepared = compose({"kind": "post", "content": [{"type": "text", "text": BODY},
                    {"type": "native_emoji", "id": "cube:32"}]}, data)
                self.response = failure
                before = len(self.requests)
                code, value, output = self.send(data, prepared)
                self.assertEqual(code, 1)
                self.assertEqual(value["error"], {"code": "write_uncertain", "retry_allowed": False})
                self.assertIsNone(value["data"]["receipt"])
                for sentinel in (PRIVATE, BODY, "Traceback", "diagnostic", "platform returned"):
                    self.assertNotIn(sentinel, output)
                self.assert_closed_metadata(data, [])
                self.assertEqual(self.send(data, prepared)[1]["error"]["code"], "operation_pending_or_uncertain")
                self.assertEqual(len(self.requests) - before, 1)

    def test_web_get_and_other_posts_keep_existing_wire_and_diagnostic_behavior(self):
        transport = Transport(self.config)
        for path, payload in [("/bbs/app/profile/post/limits", None), (POST_ROUTE, None),
                              (POST_ROUTE + "/", None),
                              ("/bbs/app/api/qcloud/cos/upload/info/v2", {"files": "[]"}),
                              ("/bbs/app/api/qcloud/cos/upload/token/v2", {"key": "synthetic"}),
                              ("/bbs/app/api/qcloud/cos/upload/callback/v2", {"key": "synthetic"})]:
            with self.subTest(path=path, payload=payload):
                method = "GET" if payload is None else "POST"
                upload = "/qcloud/cos/upload/" in path
                if upload:
                    transport.web_request(path, payload)
                else:
                    transport.signed_request(path, query={"h_src": ""}, payload=payload)
                query = WEB_QUERY if upload else {**WEB_QUERY, "h_src": ""}
                self.assert_wire(self.requests[-1], path, method, query, payload)
                self.response = {"status": "failed", "msg": "缺失参数"}
                with self.assertRaises(XhhAPIError) as caught:
                    transport.signed_request(path, payload=payload)
                self.assertIsNone(getattr(caught.exception, "diagnostic", None))
                self.response = {"status": "ok", "result": {"link_id": "801"}}

    def test_comment_create_uses_website_v16_wire_and_normalizes_form_payload(self):
        quad = {**QUAD, "nonce": "0123456789ABCDEF0123456789ABCDEF", "_rnd": "16:synthetic-rnd16"}
        self.sign.return_value = quad
        expected_query = {
            "app": "heybox", "os_type": "web", "x_app": "heybox_website",
            "x_client_type": "web", "client_type": "web", "web_version": "2.5",
            "x_os_type": "Windows", "heybox_id": "101", "h_src": "",
            "_time": quad["_time"], "nonce": quad["nonce"], "hkey": quad["hkey"],
            "version": quad["version"], "_rnd": quad["_rnd"],
        }
        cases = [
            ("comment", {"link_id": "501", "text": BODY, "imgs": "", "is_cy": "0"},
             {"link_id": "501", "text": BODY, "is_cy": "0", "root_id": "-1", "reply_id": "-1"}),
            ("reply", {"link_id": "501", "text": BODY, "imgs": "", "is_cy": "0",
                       "root_id": "601", "reply_id": "602"},
             {"link_id": "501", "text": BODY, "is_cy": "0", "root_id": "601", "reply_id": "602"}),
            ("image", {"link_id": "501", "text": BODY, "is_cy": "0",
                       "imgs": "https://imgheybox.max-c.com/comment.png"},
             {"link_id": "501", "text": BODY, "is_cy": "0", "root_id": "-1", "reply_id": "-1",
              "imgs": "https://imgheybox.max-c.com/comment.png"}),
            ("native", {"link_id": "501", "text": BODY, "imgs": "", "is_cy": "1"},
             {"link_id": "501", "text": BODY, "is_cy": "1", "root_id": "-1", "reply_id": "-1"}),
        ]
        for label, payload, expected_body in cases:
            with self.subTest(label=label):
                Transport(self.config).signed_request(COMMENT_ROUTE, query={"h_src": ""}, payload=payload)
                request = self.requests[-1]
                self.assertEqual(parse_qs(urlsplit(request.full_url).query, keep_blank_values=True),
                                 {key: [value] for key, value in expected_query.items()})
                self.assertEqual(parse_qs(request.data.decode("utf-8"), keep_blank_values=True),
                                 {key: [value] for key, value in expected_body.items()})
                self.assertEqual(request.get_header("Content-type"),
                                 "application/x-www-form-urlencoded;charset=UTF-8")
                self.assertEqual(request.get_header("Cookie"), self.config.cookie_web)
        self.response = {"status": "failed", "msg": "缺失参数"}
        with self.assertRaises(XhhAPIError) as caught:
            Transport(self.config).signed_request(COMMENT_ROUTE, payload={"text": BODY})
        self.assertIsNone(getattr(caught.exception, "diagnostic", None))

    def test_comment_create_with_web_context_keeps_device_fields_and_website_client(self):
        from test_web_auth import context as make_web_context

        ctx_config = XhhConfig(pkey="synthetic-session", heybox_id="101",
                               protocol_mode="web", web_context=make_web_context())
        quad = {**QUAD, "nonce": "0123456789ABCDEF0123456789ABCDEF", "_rnd": "16:synthetic-rnd16"}
        self.sign.return_value = quad
        Transport(ctx_config).signed_request(COMMENT_ROUTE, query={"h_src": ""},
                                             payload={"link_id": "501", "text": BODY, "is_cy": "0"})
        query = parse_qs(urlsplit(self.requests[-1].full_url).query)
        self.assertEqual(query["x_app"], ["heybox_website"])
        self.assertEqual(query["x_client_type"], ["web"])
        self.assertEqual(query["client_type"], ["web"])
        self.assertEqual(query["web_version"], ["synthetic-1"])
        self.assertEqual(query["device_id"], [ctx_config.web_context.public.device_id])
        self.assertEqual(query["x_os_type"], ["Windows"])



    def test_web_receipts_accept_top_or_nested_and_reject_invalid_or_conflicting_ids(self):
        client = XhhClient(self.config)
        post = Post(content="synthetic", content_format="text")
        for response in ({"status": "ok", "link_id": 801, "result": {}},
                         {"status": "success", "link_id": "801"},
                         {"status": "ok", "result": {"link_id": 801}},
                         {"status": "ok", "link_id": "801", "result": {"link_id": 801}},
                         {"status": "ok", "link_id": None, "result": {"link_id": "801"}},
                         {"status": "ok", "link_id": "801", "result": {"link_id": None}}):
            with self.subTest(response=response):
                self.response = response
                receipt = client.publish(post, upload_local=False)
                self.assertEqual(receipt["link_id"], "801")
                self.assertEqual(receipt["url"], "https://www.xiaoheihe.cn/app/bbs/link/801")
                self.assertTrue(receipt["draft"])
        invalid = [True, False, 0, -1, 1.5, "", "01", "801x", "9" * 31, [], {}]
        responses = [{"status": "ok", "result": {}},
                     {"status": "ok", "link_id": None, "result": {}},
                     {"status": "ok", "result": {"link_id": None}},
                     {"status": "ok", "link_id": None, "result": {"link_id": None}},
                     {"status": "ok", "link_id": "801", "result": {"link_id": "802"}}]
        for value in invalid:
            responses.extend([{"status": "ok", "link_id": value, "result": {}},
                              {"status": "ok", "link_id": value, "result": {"link_id": "801"}},
                              {"status": "ok", "link_id": "801", "result": {"link_id": value}}])
        for response in responses:
            with self.subTest(response=response):
                self.response = response
                with self.assertRaises(XhhAPIError):
                    client.publish(post, upload_local=False)

    def test_rnd_v16_signer_matches_creator_spa_vector_and_route_selection(self):
        iv = bytes(range(12))
        nonce = "0123456789ABCDEF0123456789ABCDEF"
        expected = ("16:AAECAwQFBgcICQoLfkeZnJZGfM4uTamv9hPslIwrekJzKpip3WoO7J-NyPi6TamAEDR6bw4jWpVVay"
                    "UzjOqyFv336KZW5MZw4vt5suz7fpELOxcmTBkuBTsZC0Bx7Kn-TjVGiLVjdw")
        self.assertEqual(calc_rnd_v16(1765363200, nonce, "/bbs/app/api/link/post", iv=iv), expected)
        self.assertEqual(calc_rnd_v16(1765363200, nonce, "/bbs/app/api/link/post/", iv=iv), expected)
        with self.assertRaises(ValueError):
            calc_rnd_v16(1765363200, "lowercase-not-hex", "/bbs/app/api/link/post", iv=iv)

        post_quad = sign_web_request("/bbs/app/api/link/post", timestamp=1765363200)
        self.assertRegex(post_quad["nonce"], r"^[0-9A-F]{32}$")
        self.assertTrue(post_quad["_rnd"].startswith("16:"))

        video_quad = sign_web_request("/bbs/app/api/video-link/post", timestamp=1765363200)
        self.assertRegex(video_quad["nonce"], r"^[0-9A-F]{32}$")
        self.assertTrue(video_quad["_rnd"].startswith("16:"))

        comment_quad = sign_web_request("/bbs/app/comment/create", timestamp=1765363200)
        self.assertRegex(comment_quad["nonce"], r"^[0-9A-F]{32}$")
        self.assertTrue(comment_quad["_rnd"].startswith("16:"))

        other_quad = sign_web_request("/bbs/app/link/tree", timestamp=1765363200)
        self.assertTrue(other_quad["_rnd"].startswith("15:"))

    def test_v16_rnd_sent_on_video_post_and_web_context_post(self):
        from test_web_auth import context as make_web_context

        with patch("xhh_sdk.transport.sign_web_request", side_effect=sign_web_request):
            Transport(self.config).web_signed_request("/bbs/app/api/video-link/post", method="POST")
        video_query = parse_qs(urlsplit(self.requests[-1].full_url).query)
        self.assertRegex(video_query["nonce"][0], r"^[0-9A-F]{32}$")
        self.assertTrue(video_query["_rnd"][0].startswith("16:"))

        ctx_config = XhhConfig(pkey="synthetic-session", heybox_id="101",
                               protocol_mode="web", web_context=make_web_context())
        Transport(ctx_config).web_signed_request(POST_ROUTE, method="POST")
        ctx_query = parse_qs(urlsplit(self.requests[-1].full_url).query)
        self.assertRegex(ctx_query["nonce"][0], r"^[0-9A-F]{32}$")
        self.assertTrue(ctx_query["_rnd"][0].startswith("16:"))


if __name__ == "__main__":
    unittest.main()
