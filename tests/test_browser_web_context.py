"""Website reader integration with synthetic protected Web contexts and HTTP."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import xhh
from browser import Browser
from paging import Budget
from test_web_context import synthetic_store
from xhh_sdk.client import XhhClient
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError
from xhh_sdk.transport import Transport
from xhh_sdk.web_context import WebPublicParams, WebSessionContext


class WebsiteWebContextTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        environment = {k: v for k, v in os.environ.items()
                       if not k.startswith("XHH_") and k != "PYTHONPATH"}
        self.stack.enter_context(patch.dict(os.environ, environment, clear=True))
        self.context = WebSessionContext(WebPublicParams(
            device_id="a" * 32, web_version="synthetic-web-77", x_os_type="Mac",
            user_agent="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
            origin="https://creator.xiaoheihe.cn"), risk_token="synthetic-web-risk-only")
        self.store = self.stack.enter_context(synthetic_store(self.root))
        self.store.add("Synthetic", identity="12345")
        self.store.set_risk_token("Synthetic", "synthetic-legacy-web-risk-only")
        self.store.save_login("Synthetic", pkey="synthetic-web-session-only", identity="12345",
                              expected_revision=self.store.get("Synthetic").revision,
                              protocol_mode="web", web_context=self.context)
        self.requests = []
        self.status = "ok"
        self.stack.enter_context(patch.object(Transport, "_open", side_effect=self.open))
        self.stack.enter_context(patch("paging.read_http", side_effect=self.read_http))
        self.stack.enter_context(patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")))
        self.stack.enter_context(patch("xhh_sdk.transport.sign_web_nonbrowser", return_value={
            "_time": "1700000000", "nonce": "synthetic-nonce", "hkey": "synthetic-hkey"}))

    def open(self, request):
        self.requests.append(request)
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        return json.dumps({"status": self.status, "result": {
            "link": {"id": "501", "userid": "202", "text": "synthetic article body"},
            "comments": [], "total_page": 1}}).encode()

    def read_http(self, request, timeout, **options):
        options["wire_counter"](1)
        return self.open(request)

    def run_cli(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = xhh.main(["--data-dir", str(self.root), "--account", "Synthetic",
                             "--protocol", "web", "post", "501", "--reader", "website"])
        return code, json.loads(output.getvalue()), output.getvalue()

    def test_post_cli_restores_device_headers_signature_and_independent_web_risk(self):
        code, value, output = self.run_cli()
        self.assertEqual(code, 0, value)
        self.assertEqual(value["data"]["body"]["text"], "synthetic article body")
        self.assertEqual(value["data"]["source"]["reader"], "website")
        self.assertEqual(len(self.requests), 1)
        request = self.requests[0]
        params = parse_qs(urlsplit(request.full_url).query)
        self.assertEqual(params["device_id"], [self.context.public.device_id])
        self.assertEqual(params["web_version"], [self.context.public.web_version])
        self.assertEqual(params["x_os_type"], ["Mac"])
        self.assertEqual(params["x_app"], ["heybox_website"])
        self.assertEqual(params["x_client_type"], ["weboutapp"])
        self.assertEqual(params["nonce"], ["synthetic-nonce"])
        self.assertNotIn("_rnd", params)
        self.assertEqual(request.get_header("Origin"), self.context.public.origin)
        self.assertEqual(request.get_header("Referer"), self.context.public.origin + "/")
        self.assertEqual(request.get_header("User-agent"), self.context.public.user_agent)
        cookie = request.get_header("Cookie")
        self.assertIn("pkey=synthetic-web-session-only", cookie)
        self.assertIn("user_pkey=synthetic-web-session-only", cookie)
        self.assertIn("x_xhh_tokenid=synthetic-web-risk-only", cookie)
        self.assertNotIn("synthetic-legacy-web-risk-only", cookie)
        self.assertNotIn("synthetic-web-session-only", output)
        self.assertNotIn("synthetic-web-risk-only", output)

    def test_website_selected_client_matches_transport_and_uses_one_budget_request(self):
        selected = XhhClient(self.store.get_config("Synthetic", protocol="web"))
        primary = XhhClient(XhhConfig(pkey="synthetic-other-web-only", heybox_id="999", protocol_mode="web"))
        query = {"link_id": "501", "page": "2", "limit": "10", "sort_filter": "time_desc"}
        budget = Budget(requests=2, seconds=10)
        reader = Browser(primary)
        reader.verified_client_ids.add(id(selected))
        raw, result, evidence = reader.website(query, budget, client=selected)
        selected.transport.signed_request("/bbs/app/link/tree", query=query)
        self.assertEqual(self.requests[0].full_url, self.requests[1].full_url)
        self.assertEqual(self.requests[0].headers, self.requests[1].headers)
        self.assertEqual(budget.used, 1)
        self.assertEqual(raw["result"], result)
        self.assertTrue(evidence["identity_verified"])
        self.assertEqual(evidence["session_revision"], selected.config.extra["session_revision"])
        self.assertEqual(evidence["reader"], "website")

    def test_saved_context_query_override_is_rejected_before_http(self):
        selected = XhhClient(self.store.get_config("Synthetic", protocol="web"))
        with self.assertRaises(XhhConfigError):
            Browser(selected).website({"link_id": "501", "device_id": "b" * 32}, Budget())
        self.assertEqual(self.requests, [])

    def test_contextless_public_reader_preserves_legacy_website_parameters(self):
        selected = XhhClient(xhh.public_reader_config())
        _, result, evidence = Browser(selected).website({"link_id": "501"}, Budget())
        params = parse_qs(urlsplit(self.requests[0].full_url).query)
        self.assertNotIn("device_id", params)
        self.assertEqual(params["web_version"], ["2.5"])
        self.assertEqual(params["x_client_type"], ["web"])
        self.assertEqual(params["x_app"], ["heybox_website"])
        self.assertIn("hkey", params)
        self.assertEqual(result["link"]["text"], "synthetic article body")
        self.assertEqual(evidence["reader"], "website")

    def test_post_cli_context_captcha_stops_without_other_readers(self):
        self.status = "show_captcha"
        code, value, _ = self.run_cli()
        self.assertEqual(code, 1)
        self.assertEqual(value["error"]["code"], "captcha_required")
        self.assertEqual(len(self.requests), 1)


if __name__ == "__main__":
    unittest.main()
