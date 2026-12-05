import base64
import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import xhh
from browser import Browser
from observations import Store
from paging import ReadLimit, decode_resume
from xhh_sdk import accounts, cli, login
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import (
    XhhAPIError,
    XhhCaptchaError,
    XhhConfigError,
    XhhIdentityUnboundError,
    XhhRateLimitError,
    XhhSessionExpiredError,
    XhhSessionMissingError,
    XhhTransportError,
)
from xhh_sdk.transport import Transport


class ClientFixture:
    def __init__(self, protocol, handler):
        self.config = XhhConfig(pkey=protocol + "-pkey", heybox_id="101",
                                protocol_mode=protocol)
        self.transport = self
        self.handler = handler
        self.calls = []

    def signed_request(self, path, query=None):
        self.calls.append((path, query))
        return self.handler(path, query, self.config.protocol_mode)

    def _open(self, request):
        query = {
            key: values[-1] for key, values in
            parse_qs(urlsplit(request.full_url).query).items()
        }
        self.calls.append(("/bbs/app/link/tree", query))
        return json.dumps(self.handler("/bbs/app/link/tree", query,
                                      self.config.protocol_mode)).encode()

    @staticmethod
    def _decode(body):
        return json.loads(body)

    @staticmethod
    def _checked_response(path, data):
        return data


class AccountSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        backend = patch.object(accounts, "_store_backend", return_value=None)
        backend.start()
        self.addCleanup(backend.stop)
        self.dpapi = patch.object(accounts, "_dpapi",
                                  side_effect=lambda value, decrypt=False: value)
        self.restrict = patch.object(accounts, "_restrict_directory", return_value=None)
        self.locked = patch.object(
            accounts.AccountStore,
            "_locked",
            new=lambda self: contextlib.nullcontext(),
        )
        self.dpapi.start()
        self.restrict.start()
        self.locked.start()

    def tearDown(self):
        self.locked.stop()
        self.restrict.stop()
        self.dpapi.stop()
        self.temp.cleanup()











    def test_default_selection_fails_when_no_session_exists(self):
        store = accounts.AccountStore(self.root)
        store.add("unbound", identity="101")

        with self.assertRaises(accounts.XhhSessionMissingError) as raised:
            store.get_config("unbound")
        self.assertEqual(raised.exception.code, "session_missing")
        self.assertFalse(raised.exception.retry_allowed)


    def test_auto_reader_uses_public_html_for_an_unbound_account(self):
        store = accounts.AccountStore(self.root)
        store.add("unbound", identity="101")
        created = []

        class PublicClient:
            def __init__(self, config):
                self.config = config
                self.transport = self

            def signed_request(self, path, query=None):
                raise AssertionError("signed reader was called")

        def factory(config):
            created.append(config)
            return PublicClient(config)

        output = io.StringIO()
        with patch(
                "browser.read_http",
                return_value=b"<article><p>public body</p></article>"), \
                contextlib.redirect_stdout(output):
            code = xhh.main(
                [
                    "--account", "unbound",
                    "--data-dir", str(self.root),
                    "post", "123", "--reader", "auto", "--requests", "1",
                ],
                client_factory=factory,
            )
        value = json.loads(output.getvalue())

        self.assertEqual(code, 0)
        self.assertEqual(value["data"]["body"]["text"], "public body")
        self.assertEqual(value["data"]["source"]["reader"], "html")
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].extra["public_reader"])
        self.assertEqual(created[0].heybox_id, "101")


class ErrorContractTests(unittest.TestCase):
    def test_captcha_has_stable_code_and_stop_instruction(self):
        with self.assertRaises(XhhCaptchaError) as raised:
            Transport._check_status({"status": "show_captcha"})
        error = raised.exception
        public = error.public()
        self.assertEqual(public["code"], "captcha_required")
        self.assertFalse(public["retry_allowed"])
        self.assertTrue(public["cooldown_required"])
        self.assertIsNone(public["retry_after_seconds"])
        self.assertIn("stop", error.fix.lower())


    def test_public_error_keeps_debug_type_without_replacing_stable_code(self):
        error = XhhConfigError("invalid configuration")
        public = error.public()
        self.assertEqual(public["code"], "configuration_error")
        self.assertEqual(public["type"], "XhhConfigError")

    def test_unexpected_errors_use_a_stable_public_code(self):
        public = xhh.public_error(ValueError("invalid fixture value"))
        self.assertEqual(public["code"], "internal_error")
        self.assertEqual(public["type"], "ValueError")
        self.assertFalse(public["retry_allowed"])



    def test_platform_429_uses_the_same_cooldown_contract(self):
        with self.assertRaises(XhhRateLimitError) as raised:
            Transport._check_status({"status": "HTTP_429"})
        public = raised.exception.public()
        self.assertEqual(public["code"], "rate_limited")
        self.assertTrue(public["cooldown_required"])
        self.assertIsNone(public["retry_after_seconds"])


    def test_account_errors_are_structured_and_identity_is_specific(self):
        arguments = SimpleNamespace(
            account=None,
            config=None,
            env=False,
            account_action="status",
        )
        output = io.StringIO()
        with patch.object(
                cli,
                "_account_store",
                side_effect=XhhConfigError("invalid Web context", code="web_context_required"),
        ), contextlib.redirect_stdout(output):
            code = cli._manage_account(arguments)

        value = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(value["error"]["code"], "web_context_required")
        with self.assertRaises(XhhIdentityUnboundError):
            accounts._identity("")



    def test_account_preflight_errors_are_structured(self):
        output = io.StringIO()
        errors = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary, \
                contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(errors):
            code = cli.main([
                "--data-dir",
                temporary,
                "account",
                "login",
                "demo",
                "--method",
                "creator",
            ])

        value = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(errors.getvalue(), "")
        self.assertFalse(value["ok"])
        self.assertEqual(value["command"], "account")
        self.assertEqual(value["error"]["code"], "confirmation_required")


class ReaderAndBudgetTests(unittest.TestCase):
    def test_platform_filters_round_trip_through_snapshot_arguments(self):
        default = xhh.parser().parse_args(["feed", "7214"])
        default_request = xhh.browser.request_arguments(default)
        default_round_trip = xhh.parser().parse_args(default_request)
        self.assertNotIn("--platform-filter", default_request)
        self.assertEqual(default_round_trip.platform_filters, [])

        filtered = xhh.parser().parse_args([
            "search", "fixture",
            "--platform-filter", "filter_value=27",
            "--platform-filter", "scope=all",
            "--platform-filter", "token=a=b",
        ])
        filtered_request = xhh.browser.request_arguments(filtered)
        filtered_round_trip = xhh.parser().parse_args(filtered_request)
        self.assertEqual(
            filtered_request.count("--platform-filter"),
            3,
        )
        self.assertIn("filter_value=27", filtered_request)
        self.assertIn("scope=all", filtered_request)
        self.assertIn("token=a=b", filtered_request)
        self.assertEqual(
            filtered_round_trip.platform_filters,
            [
                ("filter_value", "27"),
                ("scope", "all"),
                ("token", "a=b"),
            ],
        )






    def test_explicit_html_is_a_credential_free_public_get(self):
        client = ClientFixture(
            "web",
            lambda path, query, protocol: self.fail("signed reader was called"),
        )
        client.config.pkey = "must-not-leak"
        seen = {}
        request_type = urllib.request.Request

        def capture_request(url, *, headers, method):
            request = request_type(url, headers=headers, method=method)
            seen["request"] = request
            return request

        with patch("browser.urllib.request.Request", side_effect=capture_request), \
                patch("browser.read_http", return_value=b"<article><p>public body</p></article>"):
            data, scope = Browser(client).execute(
                xhh.parser().parse_args(["post", "123", "--reader", "html"]))

        self.assertEqual(seen["request"].get_header("Cookie"), None)
        self.assertEqual(seen["request"].get_method(), "GET")
        self.assertFalse(any(header.casefold() == "cookie"
                             for header in seen["request"].headers))
        self.assertEqual(data["source"]["reader"], "html")
        self.assertEqual(data["source"]["protocol"], "public")
        self.assertFalse(data["source"]["credentials_sent"])
        self.assertEqual(data["body"]["text"], "public body")
        self.assertEqual(scope["status"], "complete")
        self.assertEqual(client.calls, [])

    def test_explicit_html_cli_does_not_require_an_account_or_signer(self):
        created = []

        def factory(config):
            created.append(config)
            return ClientFixture(
                "web",
                lambda path, query, protocol: self.fail(
                    "signed reader was called"),
            )

        output = io.StringIO()
        with patch("browser.read_http",
                   return_value=b"<article><p>public body</p></article>"), \
                contextlib.redirect_stdout(output):
            code = xhh.main(
                ["post", "123", "--reader", "html", "--requests", "1"],
                client_factory=factory,
            )
        value = json.loads(output.getvalue())

        self.assertEqual(code, 0)
        self.assertTrue(value["ok"])
        self.assertEqual(value["data"]["body"]["text"], "public body")
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].extra["public_reader"])

    def test_auto_cli_falls_back_to_public_html_without_an_account(self):
        created = []

        class PublicClient:
            def __init__(self, config):
                self.config = config
                self.transport = self

            def signed_request(self, path, query=None):
                raise AssertionError("signed reader was called")

        def factory(config):
            created.append(config)
            return PublicClient(config)

        output = io.StringIO()
        with tempfile.TemporaryDirectory() as temporary:
            empty_data_dir = Path(temporary) / "never-created"
            with patch("browser.read_http",
                       return_value=b"<article><p>public body</p></article>"), \
                    patch("account_defaults.AccountStore",
                          side_effect=AssertionError("anonymous read accessed account backend")), \
                    contextlib.redirect_stdout(output):
                code = xhh.main(
                    ["--data-dir", str(empty_data_dir), "post", "123",
                     "--reader", "auto", "--requests", "1"],
                    client_factory=factory,
                )
            self.assertFalse(empty_data_dir.exists())
        value = json.loads(output.getvalue())

        self.assertEqual(code, 0, value)
        self.assertEqual(value["data"]["body"]["text"], "public body")
        self.assertEqual(value["data"]["source"]["reader"], "html")
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].extra["public_reader"])


    def test_auto_works_with_a_web_only_client_set(self):
        web = ClientFixture(
            "web",
            lambda path, query, protocol: {
                "result": {
                    "link": {"id": "123", "text": "web body", "is_full_text": 1},
                    "comments": [],
                },
            },
        )
        data, scope = Browser(web, clients={"web": web}).execute(
            xhh.parser().parse_args(["post", "123", "--reader", "auto"]))

        self.assertEqual([attempt["reader"] for attempt in data["reader_attempts"]],
                         ["website"])
        self.assertEqual(data["source"]["reader"], "website")
        self.assertEqual(scope["status"], "complete")









    def test_mid_page_limit_resumes_at_the_same_upstream_position(self):
        def handler(path, query, protocol):
            return {
                "result": {
                    "comments": [
                        {"comment": [
                            {"commentid": str(index), "text": str(index)}
                        ]}
                        for index in range(1, 6)
                    ],
                    "total_page": 1,
                },
            }

        client = ClientFixture("web", handler)
        first, first_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "comments", "123", "--limit", "2",
            ]))
        self.assertEqual([item["id"] for item in first["items"]], ["1", "2"])
        self.assertEqual(first_scope["status"], "partial")
        self.assertIsNotNone(first_scope["resume"])
        token = decode_resume(first_scope["resume"], "comments", "101")
        self.assertEqual(token["position"], 1)
        self.assertEqual(token["item_window"],
                         {"position": 1,
                          "consumed": ["comment:1", "comment:2"]})

        second, second_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "comments", "123", "--limit", "2",
                "--resume", first_scope["resume"],
            ]))
        self.assertEqual([item["id"] for item in second["items"]], ["3", "4"])
        self.assertEqual([call[1]["page"] for call in client.calls], ["1", "1"])
        self.assertEqual(second_scope["status"], "partial")

    def test_replies_limit_resumes_with_a_null_initial_cursor(self):
        def handler(path, query, protocol):
            return {
                "result": {
                    "comments": [
                        {"commentid": str(index), "text": str(index)}
                        for index in range(1, 6)
                    ],
                    "has_more": True,
                    "lastval": "next-page",
                },
            }

        client = ClientFixture("web", handler)
        first, first_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "replies", "123", "--post-id", "456", "--limit", "2",
            ]))
        self.assertEqual([item["id"] for item in first["items"]],
                         ["1", "2"])
        self.assertEqual(first_scope["status"], "partial")
        token = decode_resume(first_scope["resume"], "replies", "101")
        self.assertIsNone(token["position"])
        self.assertEqual(token["item_window"], {
            "position": None,
            "consumed": ["comment:1", "comment:2"],
        })

        second, second_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "replies", "123", "--post-id", "456", "--limit", "2",
                "--resume", first_scope["resume"],
            ]))
        self.assertEqual([item["id"] for item in second["items"]],
                         ["3", "4"])
        self.assertEqual(second_scope["status"], "partial")
        self.assertEqual(
            [call[1].get("lastval") for call in client.calls],
            [None, None],
        )

    def test_item_budget_has_a_stable_public_code(self):
        error = ReadLimit("item_budget")
        self.assertEqual(error.code, "item_budget_exhausted")
        self.assertEqual(error.public()["code"], "item_budget_exhausted")

    def test_thread_limit_resumes_at_the_same_comment_page(self):
        case = self

        class ThreadFixture(ClientFixture):
            def __init__(self):
                def handler(path, query, protocol):
                    case.assertEqual(path, "/bbs/app/link/tree")
                    records = [
                        {"commentid": "9", "text": "root", "child_num": 4,
                         "has_more": 0},
                        *[{"commentid": str(index), "text": "reply",
                           "replyid": "9"} for index in range(10, 14)],
                    ]
                    return {
                        "result": {
                            "comments": [{"comment": records}],
                            "total_page": 1,
                        },
                    }

                super().__init__("web", handler)

        client = ThreadFixture()
        first, first_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "thread", "123", "9", "--around", "11", "--limit", "2",
            ]))
        self.assertEqual([item["id"] for item in first["items"]],
                         ["9", "10"])
        self.assertEqual(first_scope["status"], "partial")
        self.assertEqual(first_scope["budget"]["items_used"], 2)
        self.assertIsNotNone(first_scope["resume"])

        second, second_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "thread", "123", "9", "--around", "11", "--limit", "2",
                "--resume", first_scope["resume"],
            ]))
        self.assertEqual([item["id"] for item in second["items"]],
                         ["9", "11"])
        self.assertEqual([call[1]["page"] for call in client.calls],
                         ["1", "1"])
        self.assertEqual(second_scope["status"], "partial")
        self.assertEqual(second_scope["budget"]["items_used"], 2)

    def test_thread_snapshot_resume_counts_only_new_items(self):
        class ThreadFixture(ClientFixture):
            def __init__(self):
                def handler(path, query, protocol):
                    records = [
                        {"commentid": "9", "text": "root", "child_num": 4,
                         "has_more": 0},
                        *[{"commentid": str(index), "text": "reply",
                           "replyid": "9"} for index in range(10, 14)],
                    ]
                    return {
                        "result": {
                            "comments": [{"comment": records}],
                            "total_page": 1,
                        },
                    }

                super().__init__("web", handler)

        client = ThreadFixture()
        first, first_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "thread", "123", "9", "--around", "11", "--limit", "2",
            ]))
        second, second_scope = Browser(client).execute(
            xhh.parser().parse_args([
                "thread", "123", "9", "--around", "11", "--limit", "2",
                "--resume", first_scope["resume"],
            ]),
            prior_data=first,
        )

        self.assertEqual([item["id"] for item in first["items"]],
                         ["9", "10"])
        self.assertEqual([item["id"] for item in second["items"]],
                         ["9", "10", "11", "12"])
        self.assertEqual(second_scope["budget"]["items_used"], 2)
        self.assertNotEqual(second_scope["resume"], first_scope["resume"])
        second_token = decode_resume(
            second_scope["resume"], "thread", "101")
        self.assertIn("comment:11",
                      second_token["item_window"]["consumed"])

    def test_thread_limit_one_cannot_resume_without_dropping_remainder(self):
        class ThreadFixture(ClientFixture):
            def __init__(self):
                def handler(path, query, protocol):
                    records = [
                        {"commentid": "9", "text": "root", "child_num": 1,
                         "has_more": 0},
                        {"commentid": "10", "text": "reply", "replyid": "9"},
                    ]
                    return {
                        "result": {
                            "comments": [{"comment": records}],
                            "total_page": 1,
                        },
                    }

                super().__init__("web", handler)

        data, scope = Browser(ThreadFixture()).execute(
            xhh.parser().parse_args([
                "thread", "123", "9", "--around", "10", "--limit", "1",
            ]))

        self.assertEqual([item["id"] for item in data["items"]], ["9"])
        self.assertEqual(scope["status"], "failed")
        self.assertEqual(scope["error"]["code"], "unsafe_item_continuation")
        self.assertIsNone(scope["resume"])


class StopAndSnapshotProjectionTests(unittest.TestCase):
    class StopFixture(ClientFixture):
        def __init__(self, page_two_error):
            def handler(path, query, protocol):
                if int(query.get("page", "1")) == 2:
                    raise page_two_error()
                return {
                    "result": {
                        "comments": [
                            {"comment": [{"commentid": "1", "text": "first"}]}
                        ],
                        "total_page": 3,
                    },
                }

            super().__init__("web", handler)

        def account_info(self):
            self.calls.append(("/account/info", {}))
            return {"userid": self.config.heybox_id}

    def test_later_captcha_stops_without_resume_or_further_requests(self):
        client = self.StopFixture(
            lambda: XhhCaptchaError("platform requires captcha"))
        data, scope = Browser(client).execute(
            xhh.parser().parse_args([
                "comments", "123", "--pages", "3",
            ]))

        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(scope["status"], "blocked")
        self.assertEqual(scope["error"]["code"], "captcha_required")
        self.assertIsNone(scope["resume"])

    def test_later_rate_limit_stops_without_resume_or_further_requests(self):
        client = self.StopFixture(
            lambda: XhhRateLimitError("platform throttled the request"))
        data, scope = Browser(client).execute(
            xhh.parser().parse_args([
                "comments", "123", "--pages", "3",
            ]))

        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(scope["status"], "blocked")
        self.assertEqual(scope["error"]["code"], "rate_limited")
        self.assertIsNone(scope["resume"])

    def test_http_rate_limit_status_stops_without_resume(self):
        client = self.StopFixture(
            lambda: XhhAPIError("HTTP 429", status="HTTP_429"))
        data, scope = Browser(client).execute(
            xhh.parser().parse_args([
                "comments", "123", "--pages", "3",
            ]))

        self.assertEqual(len(client.calls), 2)
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(scope["status"], "blocked")
        self.assertEqual(scope["error"]["code"], "rate_limited")
        self.assertIsNone(scope["resume"])

    def test_snapshot_projects_blocked_stops_without_resume(self):
        cases = {
            "captcha": (
                lambda: XhhCaptchaError("platform requires captcha"),
                "captcha_required",
            ),
            "rate": (
                lambda: XhhRateLimitError("platform throttled the request"),
                "rate_limited",
            ),
        }
        for name, (factory, code_value) in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                client = self.StopFixture(factory)
                code, value = self.run_cli(
                    root,
                    ["comments", "123", "--pages", "3",
                     "--snapshot", "blocked"],
                    factory=lambda config: client,
                )

                self.assertEqual(code, 1)
                self.assertFalse(value["ok"])
                self.assertEqual(value["coverage"]["status"], "blocked")
                self.assertEqual(value["error"]["code"], code_value)
                self.assertIsNone(value["coverage"]["resume"])
                saved = Store(root).get("101", "blocked")
                self.assertEqual(saved["coverage"]["status"], "blocked")
                self.assertIsNone(saved["coverage"]["resume"])
                self.assertIsNone(saved["pending_response"])

    def test_first_page_block_clears_resume_on_an_existing_snapshot(self):
        class PartialFixture(ClientFixture):
            def account_info(self):
                self.calls.append(("/account/info", {}))
                return {"userid": self.config.heybox_id}

        class FirstPageBlockFixture(ClientFixture):
            def signed_request(self, path, query=None):
                self.calls.append((path, query))
                raise XhhCaptchaError("platform requires captcha")

            def account_info(self):
                self.calls.append(("/account/info", {}))
                return {"userid": self.config.heybox_id}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first_result = {
                "result": {
                    "comments": [
                        {"comment": [{"commentid": "1", "text": "first"}]}
                    ],
                    "total_page": 3,
                },
            }
            first = PartialFixture(
                "web",
                lambda path, query, protocol: first_result,
            )
            first_code, first_value = self.run_cli(
                root,
                ["comments", "123", "--pages", "1",
                 "--snapshot", "first-page-block"],
                factory=lambda config: first,
            )
            saved_before = Store(root).get("101", "first-page-block")
            second_code, second_value = self.run_cli(
                root,
                [
                    "comments", "123", "--pages", "3",
                    "--snapshot", "first-page-block",
                    "--resume", saved_before["coverage"]["resume"],
                ],
                factory=lambda config: FirstPageBlockFixture(
                    "web",
                    lambda *args: self.fail(
                        "a blocked first page must not parse a response"
                    ),
                ),
            )
            saved_after = Store(root).get("101", "first-page-block")

        self.assertEqual(first_code, 0, first_value)
        self.assertEqual(second_code, 1, second_value)
        self.assertEqual(second_value["error"]["code"], "captcha_required")
        self.assertEqual(second_value["coverage"]["status"], "blocked")
        self.assertIsNone(second_value["coverage"]["resume"])
        self.assertEqual(saved_after["data"], saved_before["data"])
        self.assertEqual(saved_after["coverage"]["status"], "blocked")
        self.assertIsNone(saved_after["coverage"]["resume"])
        self.assertIsNone(saved_after["pending_response"])
        self.assertGreater(saved_after["revision"], saved_before["revision"])

    def test_platform_block_does_not_retag_an_unrelated_snapshot(self):
        class BlockBeforePage(ClientFixture):
            def signed_request(self, path, query=None):
                self.calls.append((path, query))
                raise XhhCaptchaError("platform requires captcha")

            def account_info(self):
                self.calls.append(("/account/info", {}))
                return {"userid": self.config.heybox_id}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.StopFixture(
                lambda: self.fail("the first page must not fail")
            )
            first_code, first_value = self.run_cli(
                root,
                ["comments", "123", "--pages", "1",
                 "--snapshot", "unrelated-block"],
                factory=lambda config: first,
            )
            saved_before = Store(root).get("101", "unrelated-block")
            second_code, second_value = self.run_cli(
                root,
                ["comments", "456", "--pages", "1",
                 "--snapshot", "unrelated-block"],
                factory=lambda config: BlockBeforePage(
                    "web",
                    lambda *args: self.fail(
                        "a blocked first page must not parse a response"
                    ),
                ),
            )
            saved_after = Store(root).get("101", "unrelated-block")

        self.assertEqual(first_code, 0, first_value)
        self.assertEqual(second_code, 1, second_value)
        self.assertEqual(second_value["error"]["code"], "captcha_required")
        self.assertEqual(saved_after, saved_before)

    def test_retryable_platform_error_does_not_rewrite_existing_snapshot(self):
        class RetryableBeforePage(ClientFixture):
            def signed_request(self, path, query=None):
                self.calls.append((path, query))
                raise XhhAPIError(
                    "HTTP 503",
                    status="HTTP_503",
                    retry_allowed=True,
                )

            def account_info(self):
                self.calls.append(("/account/info", {}))
                return {"userid": self.config.heybox_id}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.StopFixture(
                lambda: self.fail("the first page must not fail")
            )
            first_code, first_value = self.run_cli(
                root,
                ["comments", "123", "--pages", "1",
                 "--snapshot", "retryable-error"],
                factory=lambda config: first,
            )
            saved_before = Store(root).get("101", "retryable-error")
            second_code, second_value = self.run_cli(
                root,
                [
                    "comments", "123", "--pages", "3",
                    "--snapshot", "retryable-error",
                    "--resume", saved_before["coverage"]["resume"],
                ],
                factory=lambda config: RetryableBeforePage(
                    "web",
                    lambda *args: self.fail(
                        "a failed first page must not parse a response"
                    ),
                ),
            )
            saved_after = Store(root).get("101", "retryable-error")

        self.assertEqual(first_code, 0, first_value)
        self.assertEqual(second_code, 1, second_value)
        self.assertTrue(second_value["error"]["retry_allowed"])
        self.assertEqual(saved_after, saved_before)

    def test_local_request_error_does_not_rewrite_existing_snapshot(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = self.StopFixture(
                lambda: self.fail("the first page must not fail")
            )
            first_code, first_value = self.run_cli(
                root,
                ["comments", "123", "--pages", "1",
                 "--snapshot", "local-error"],
                factory=lambda config: first,
            )
            saved_before = Store(root).get("101", "local-error")
            second_code, second_value = self.run_cli(
                root,
                [
                    "comments", "123", "--pages", "3", "--requests", "1",
                    "--snapshot", "local-error",
                    "--resume", saved_before["coverage"]["resume"],
                ],
                factory=lambda config: self.StopFixture(
                    lambda: self.fail("the local request check must fail first")
                ),
            )
            saved_after = Store(root).get("101", "local-error")

        self.assertEqual(first_code, 0, first_value)
        self.assertEqual(second_code, 1, second_value)
        self.assertEqual(second_value["error"]["code"], "configuration_error")
        self.assertEqual(saved_after, saved_before)

    def run_cli(self, root, arguments, *, factory):
        config = root / "fixture.json"
        config.write_text(json.dumps({
            "pkey": "fixture",
            "heybox_id": "101",
            "protocol_mode": "web",
        }), encoding="utf-8")
        config.chmod(0o600)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = xhh.main(
                ["--config", str(config), "--data-dir", str(root), *arguments],
                client_factory=factory,
            )
        return code, json.loads(output.getvalue())

    def test_legacy_budget_pending_replays_as_successful_partial(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root)
            coverage = {
                "completion": "more",
                "stop_reason": "page_budget",
                "resume": "legacy-budget-token",
            }
            store.save(
                "101", "legacy-budget", "query",
                {"items": [{"id": "1"}]},
                coverage,
                ["comments", "123"],
                pending_response={
                    "ok": False,
                    "data": {"items": [{"id": "1"}]},
                    "coverage": coverage,
                    "error": {
                        "code": "page_budget_exhausted",
                        "message": "page budget stopped the read",
                        "retry_allowed": True,
                    },
                },
            )
            code, value = self.run_cli(
                root,
                ["snapshot", "resume", "legacy-budget"],
                factory=lambda config: self.fail("pending replay must be offline"),
            )

        self.assertEqual(code, 0)
        self.assertTrue(value["ok"])
        self.assertEqual(value["coverage"]["status"], "partial")
        self.assertEqual(value["coverage"]["resume"], "legacy-budget-token")
        self.assertIsNone(value["error"])

    def test_legacy_captcha_pending_replays_without_resume(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root)
            coverage = {
                "completion": "more",
                "stop_reason": "platform_error",
                "resume": "unsafe-legacy-token",
                "error": {
                    "code": "platform_error",
                    "message": "captcha required",
                    "status": "show_captcha",
                    "retry_allowed": True,
                },
            }
            store.save(
                "101", "legacy-captcha", "query",
                {"items": [{"id": "1"}]},
                coverage,
                ["comments", "123"],
                pending_response={
                    "ok": False,
                    "data": {"items": [{"id": "1"}]},
                    "coverage": coverage,
                    "error": coverage["error"],
                },
            )
            code, value = self.run_cli(
                root,
                ["snapshot", "resume", "legacy-captcha"],
                factory=lambda config: self.fail("pending replay must be offline"),
            )

        self.assertEqual(code, 1)
        self.assertFalse(value["ok"])
        self.assertEqual(value["coverage"]["status"], "blocked")
        self.assertIsNone(value["coverage"]["resume"])
        self.assertEqual(value["error"]["code"], "captcha_required")

    def test_partial_pending_with_captcha_is_normalized_to_blocked(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            store = Store(root)
            coverage = {
                "status": "partial",
                "completion": "more",
                "stop_reason": "platform_error",
                "resume": "unsafe-partial-token",
                "error": {
                    "code": "captcha_required",
                    "message": "captcha required",
                    "retry_allowed": False,
                },
            }
            store.save(
                "101", "partial-captcha", "query",
                {"items": [{"id": "1"}]},
                coverage,
                ["comments", "123"],
                pending_response={
                    "ok": True,
                    "data": {"items": [{"id": "1"}]},
                    "coverage": coverage,
                    "error": coverage["error"],
                },
            )
            code, value = self.run_cli(
                root,
                ["snapshot", "resume", "partial-captcha"],
                factory=lambda config: self.fail(
                    "pending replay must be offline"),
            )

        self.assertEqual(code, 1)
        self.assertFalse(value["ok"])
        self.assertEqual(value["coverage"]["status"], "blocked")
        self.assertIsNone(value["coverage"]["resume"])
        self.assertEqual(value["error"]["code"], "captcha_required")

    def test_live_budget_stops_exit_zero_with_partial_coverage(self):
        class BudgetFixture(ClientFixture):
            def __init__(self, mode):
                self.mode = mode

                def handler(path, query, protocol):
                    page = int(query.get("page", "1"))
                    if self.mode == "time" and page == 2:
                        raise ReadLimit("time_budget")
                    count = 3 if self.mode == "item" else 1
                    return {
                        "result": {
                            "comments": [
                                {"comment": [{
                                    "commentid": str(page * 10 + index),
                                    "text": "comment",
                                }]}
                                for index in range(count)
                            ],
                            "total_page": 1 if self.mode == "item" else 2,
                        },
                    }

                super().__init__("web", handler)

        cases = {
            "page": ["comments", "123"],
            "request": [
                "comments", "123", "--pages", "2", "--requests", "1",
            ],
            "time": ["comments", "123", "--pages", "2"],
            "item": ["comments", "123", "--limit", "1"],
        }
        for mode, arguments in cases.items():
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temporary:
                code, value = self.run_cli(
                    Path(temporary),
                    arguments,
                    factory=lambda config, mode=mode: BudgetFixture(mode),
                )
                self.assertEqual(code, 0)
                self.assertTrue(value["ok"])
                self.assertEqual(value["coverage"]["status"], "partial")
                self.assertIsNotNone(value["coverage"]["resume"])
                self.assertIsNone(value["error"])


if __name__ == "__main__":
    unittest.main()
