from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(os.environ.get("XHH_TEST_SKILL_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "scripts"))
import creator_analytics as analytics
import xhh
from xhh_sdk.client import XhhClient
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhAPIError, XhhAuthError, XhhCaptchaError, XhhConfigError, XhhRateLimitError

NOW = datetime(2026, 12, 4, 12, tzinfo=analytics.SHANGHAI)


def trend(day, views=10, follows=-1):
    return {"timestamp": int((NOW.replace(hour=0) - timedelta(days=day)).timestamp()),
            "click": views, "award": 2, "comment": 1, "share": 1, "favour": 1,
            "battery": 3, "new_follow": follows}


def article(post_id="501", views=100):
    return {"link_id": int(post_id), "create_at": "1700000000", "click": views,
            "exposure_count": 400, "title": "synthetic title", "statistic_data": {
                "click": {"total": str(views)}, "award": {"total": 10}, "comment": {"total": 5},
                "share": {"total": 2}, "favour": {"total": 3}, "battery": {"total": 8},
                "new_follow": {"total": -2}, "award_rate": {"total": "10%"},
                "share_rate": {"total": "2.0%"}}}


class Response:
    def __init__(self, body):
        self.body = json.dumps(body).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args):
        return self.body


class Platform:
    def __init__(self):
        self.calls = []
        self.identity = "101"
        self.listing = {"status": "ok", "result": {"articles": [article()]}}
        self.posts = {"status": "ok", "post_links": [{"linkid": 501, "click": 80, "link_award_num": 9,
                      "comment_num": 4, "forward_num": 1, "create_at": "1700000000", "userid": 101}],
                      "user": {"userid": "101", "fan_num": 20, "follow_num": 4,
                               "awarded_num": 30, "be_favoured_post_num": 9, "username": "private fixture"}}
        self.details = {"501": {"status": "ok", "result": {"article": article(), "data_trends": [trend(1), trend(8, 5, 2), trend(0, 999)]}}}
        self.blocks = {}

    def __call__(self, request, timeout=None):
        path = urlsplit(request.full_url).path
        query = parse_qs(urlsplit(request.full_url).query)
        self.calls.append((path, request.get_method(), query))
        if request.get_method() != "GET" or request.data is not None:
            raise AssertionError("analytics attempted a write")
        if path in self.blocks:
            return Response({"status": self.blocks[path], "msg": "private fixture server message"})
        if path == "/account/restore_login":
            return Response({"status": "ok", "result": {"account_detail": {"userid": self.identity}}})
        if path == analytics.LIST_ROUTE:
            return Response(self.listing)
        if path == analytics.POSTS_ROUTE:
            return Response(self.posts)
        if path == analytics.DATA_ROUTE:
            return Response(self.details[query["link_id"][0]])
        raise AssertionError("unexpected route")


class CreatorAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.platform = Platform()
        self.config = XhhConfig(pkey="fixture-private-session", heybox_id="101", protocol_mode="web")

    def execute(self, *arguments):
        args = xhh.parser().parse_args(["creator-stats", *arguments])
        with patch("urllib.request.urlopen", self.platform):
            return analytics.execute(XhhClient(self.config), args, now=NOW)

    def test_signed_routes_and_parameters(self):
        signature = {"_time": "1700000000", "nonce": "fixture-nonce", "hkey": "fixture-signature"}
        with patch("xhh_sdk.transport.sign_web_request", return_value=signature) as signer:
            data, coverage = self.execute("--days", "7", "--limit", "1")
        paths = [call[0] for call in self.platform.calls]
        self.assertEqual(paths, ["/account/restore_login", analytics.LIST_ROUTE, analytics.POSTS_ROUTE, analytics.DATA_ROUTE])
        self.assertEqual([call.args[0] for call in signer.call_args_list], paths)
        for _, method, query in self.platform.calls:
            self.assertEqual(method, "GET")
            self.assertEqual(query["hkey"], [signature["hkey"]])
            self.assertEqual(query["os_type"], ["web"])
            self.assertEqual(query["heybox_id"], ["101"])
        self.assertEqual(self.platform.calls[1][2]["artilce_state"], ["all"])
        self.assertEqual(self.platform.calls[1][2]["sort_filter"], ["create_at"])
        self.assertEqual(self.platform.calls[2][2]["userid"], ["101"])
        self.assertEqual(self.platform.calls[3][2]["link_id"], ["501"])
        self.assertNotIn("days", self.platform.calls[3][2])
        self.assertEqual(coverage["requests"], 4)
        self.assertNotIn("raw", data)

    def test_normalizes_metrics_and_fractions(self):
        data, coverage = self.execute()
        item = data["ranking"]["items"][0]
        self.assertEqual(item["metrics"]["impressions"], 400)
        self.assertEqual(item["metrics"]["net_followers"], -2)
        self.assertEqual(item["rates"]["view_through_rate"], .25)
        self.assertEqual(item["rates"]["interaction_rate"], .2)
        self.assertEqual(item["platform_rates"]["award_rate"], .1)
        self.assertEqual(data["account_totals"], {"followers": 20, "following": 4, "likes": 30, "favourites": 9})
        self.assertEqual(data["sample_totals"]["batteries"], 8)
        self.assertFalse(coverage["full_history"])
        self.assertEqual(coverage["metric_posts"]["views"], 1)

    def test_period_windows_exclude_today_and_keep_negative_growth(self):
        data, _ = self.execute()
        period = data["period_comparison"]
        self.assertEqual(period["current"]["start"], "2026-11-27")
        self.assertEqual(period["current"]["totals"]["views"], 10)
        self.assertEqual(period["previous"]["totals"]["views"], 5)
        self.assertEqual(period["changes"]["views"], {"delta": 5, "relative_change": 1.0})
        self.assertEqual(period["current"]["sample_net_follower_trend"][0]["net_followers"], -1)
        self.assertIsNone(period["current"]["totals"]["impressions"])
        self.assertEqual(period["current"]["observed_days"], 1)

    def test_unknown_counters_and_zero_denominators(self):
        post = article(views=0)
        post["exposure_count"] = 0
        post["statistic_data"]["favour"]["total"] = "--"
        result = analytics.normalize_post(post)
        self.assertIsNone(result["metrics"]["favourites"])
        self.assertTrue(all(value is None for value in result["rates"].values()))
        for value in (None, True, "1.2万", "NaN", "Infinity", "--", {}, []):
            self.assertIsNone(analytics.number(value))
        self.assertEqual(analytics.number("0"), 0)

    def test_metric_sources_keep_platform_values_and_do_not_invent_unique_ctr(self):
        post = article(views=160)
        post["exposure_count"] = 100
        post["statistic_data"]["share_rate"] = {"total": "0.5 %"}
        post["statistic_data"]["click"]["total"] = "0"
        result = analytics.normalize_post(post, {"click": 999})
        self.assertEqual(result["metrics"]["views"], 0)
        provenance = result["metric_sources"]["views"]
        self.assertEqual(provenance["provider_value"], "0")
        self.assertEqual(provenance["route"], analytics.DATA_ROUTE)
        self.assertEqual(provenance["field"], "result.article.statistic_data.click.total")
        self.assertEqual(provenance["availability"], "observed")
        self.assertEqual(result["platform_rate_values"]["share_rate"], "0.5 %")
        self.assertEqual(result["platform_rates"]["share_rate"], .005)
        self.assertIsNone(result["rates"]["interaction_rate"])
        post["statistic_data"]["click"]["total"] = "160"
        self.assertEqual(analytics.normalize_post(post)["rates"]["view_through_rate"], 1.6)
        data, _ = self.execute()
        self.assertIn("not a platform unique CTR", data["metric_notes"]["rates"])

    def test_fallback_metric_sources_and_missing_values_are_distinct(self):
        self.platform.blocks[analytics.LIST_ROUTE] = "failed"
        data, _ = self.execute()
        item = data["ranking"]["items"][0]
        self.assertEqual(item["metric_sources"]["views"]["route"], analytics.POSTS_ROUTE)
        self.assertEqual(item["metric_sources"]["views"]["field"], "post_links[].click")
        self.assertEqual(item["metric_sources"]["views"]["provider_value"], 80)
        self.assertEqual(item["metric_sources"]["impressions"]["availability"], "missing")

    def test_comparison_warns_for_incomplete_days_without_zero_filling(self):
        self.platform.details["501"]["result"]["data_trends"] = [trend(day, 2) for day in range(1, 31)] + [trend(day, 1) for day in range(31, 44)]
        data, _ = self.execute("--days", "30")
        period = data["period_comparison"]
        self.assertEqual(period["previous"]["observed_days"], 13)
        self.assertEqual(period["previous"]["totals"]["views"], 13)
        completeness = period["previous"]["completeness"]
        self.assertEqual(completeness["dates"], "partial")
        self.assertEqual(completeness["missing_days"], 17)
        self.assertEqual(completeness["metrics"]["views"]["status"], "partial")
        self.assertEqual(period["change_completeness"]["views"], "partial")
        self.assertTrue(any("13/30" in warning and "previous" in warning for warning in period["warnings"]))
        self.assertEqual(period["changes"]["views"]["delta"], 47)

    def test_comparison_complete_dates_can_still_have_missing_metric_values(self):
        trends = [trend(day, 0) for day in range(1, 15)]
        self.platform.details["501"]["result"]["data_trends"] = trends
        data, _ = self.execute("--days", "7")
        comparison = data["period_comparison"]
        self.assertEqual(comparison["current"]["completeness"]["dates"], "complete")
        self.assertEqual(comparison["change_completeness"]["views"], "complete")
        self.assertEqual(comparison["current"]["totals"]["views"], 0)
        self.assertEqual(comparison["warnings"], [])
        trends[0]["click"] = None
        data, _ = self.execute("--days", "7")
        comparison = data["period_comparison"]
        completeness = comparison["current"]["completeness"]
        self.assertEqual(completeness["dates"], "complete")
        self.assertEqual(completeness["metrics"]["views"]["missing_values"], 1)
        self.assertEqual(comparison["change_completeness"]["views"], "partial")
        self.assertTrue(any("views" in warning for warning in comparison["warnings"]))
        self.assertEqual(completeness["metrics"]["impressions"]["status"], "missing")

    def test_comparison_union_of_days_does_not_claim_all_sample_posts_observed(self):
        items = [{"daily_trends": [{"date": (NOW.date() - timedelta(days=day)).isoformat(), "views": 1}
                                  for day in range(1, 8)]}, {"daily_trends": []}]
        comparison = analytics.compare_periods(items, 7, NOW)
        current = comparison["current"]
        self.assertEqual(current["observed_days"], 7)
        self.assertEqual(current["completeness"]["dates"], "partial")
        self.assertEqual(current["completeness"]["missing_post_days"], 7)
        self.assertEqual(current["totals"]["views"], 7)

    def test_creator_list_denied_uses_own_post_fallback(self):
        self.platform.blocks[analytics.LIST_ROUTE] = "failed"
        data, coverage = self.execute()
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["sample_totals"]["views"], 80)
        self.assertEqual(data["sample_totals"]["likes"], 9)
        self.assertIsNone(data["sample_totals"]["impressions"])
        self.assertIsNone(data["ranking"]["items"][0]["rates"]["interaction_rate"])
        self.assertEqual(coverage["requests"], 3)
        self.assertEqual(coverage["sources"][analytics.LIST_ROUTE]["unavailable"], 1)
        self.assertNotIn(analytics.DATA_ROUTE, [call[0] for call in self.platform.calls])

    def test_creator_detail_denied_preserves_list_counters(self):
        self.platform.blocks[analytics.DATA_ROUTE] = "failed"
        data, _ = self.execute()
        self.assertEqual(data["status"], "partial")
        self.assertEqual(data["sample_totals"]["views"], 100)
        self.assertEqual(data["ranking"]["items"][0]["daily_trends"], [])

    def test_empty_is_not_a_permission_claim(self):
        self.platform.listing["result"]["articles"] = []
        self.platform.posts["post_links"] = []
        data, coverage = self.execute()
        self.assertEqual(data["status"], "empty")
        self.assertEqual(data["ranking"]["items"], [])
        self.assertTrue(all(value is None for value in data["sample_totals"].values()))
        self.assertEqual(coverage["sources"][analytics.LIST_ROUTE]["unavailable"], 0)
        self.assertEqual(coverage["requests"], 3)

    def test_login_captcha_and_throttle_stop_without_fallback(self):
        for status, error in (("login", XhhAuthError), ("show_captcha", XhhCaptchaError), ("429", XhhRateLimitError)):
            with self.subTest(status=status):
                self.platform.calls.clear()
                self.platform.blocks[analytics.LIST_ROUTE] = status
                with self.assertRaises(error):
                    self.execute()
                self.assertEqual(len(self.platform.calls), 2)

    def test_restore_identity_mismatch_stops_before_analytics(self):
        self.platform.identity = "202"
        with self.assertRaisesRegex(Exception, "account_identity_not_verified"):
            self.execute()
        self.assertEqual(len(self.platform.calls), 1)

    def test_posts_identity_mismatch_stops_before_details(self):
        self.platform.posts["user"]["userid"] = "202"
        with self.assertRaises(XhhConfigError):
            self.execute()
        self.assertEqual(len(self.platform.calls), 3)

    def test_malformed_contracts_fail(self):
        mutations = [lambda: self.platform.listing["result"].update(articles={}),
                     lambda: self.platform.posts.update(post_links={}),
                     lambda: self.platform.details["501"]["result"]["article"].update(link_id=999),
                     lambda: self.platform.details["501"]["result"].update(data_trends=None),
                     lambda: self.platform.details["501"]["result"].update(data_trends=[trend(1), trend(1)])]
        for mutate in mutations:
            self.platform = Platform()
            mutate()
            with self.assertRaises(XhhAPIError) as caught:
                self.execute()
            self.assertEqual(caught.exception.code, "creator_response_invalid")

    def test_raw_removes_nested_identity_and_credentials(self):
        self.platform.details["501"]["result"]["nested"] = {"uid": 101, "Cookie": "fixture-private-session",
            "access_token": "private token", "email": "private email", "note": "fixture-private-session/101"}
        data, _ = self.execute("--raw")
        encoded = json.dumps(data)
        for value in ("private fixture", "fixture-private-session", "private token", "private email", '"101"', '"uid"', '"Cookie"'):
            self.assertNotIn(value, encoded)
        self.assertEqual(data["raw"][analytics.DATA_ROUTE][0]["result"]["nested"]["note"], "[REDACTED]/[REDACTED]")

    def test_maximum_limit_is_ten_gets_and_ranks_by_views(self):
        self.platform.listing["result"]["articles"] = [article(str(500+i), i*10) for i in range(1, 10)]
        self.platform.details = {str(500+i): {"status": "ok", "result": {"article": article(str(500+i), i*10), "data_trends": []}} for i in range(1, 10)}
        data, coverage = self.execute("--limit", "7")
        self.assertEqual(coverage["requests"], 10)
        self.assertEqual(len(self.platform.calls), 10)
        self.assertEqual([item["post_id"] for item in data["ranking"]["items"]], [str(i) for i in range(507, 500, -1)])

    def test_single_post_is_bounded_to_own_list(self):
        data, coverage = self.execute("--link-id", "501")
        self.assertEqual(len(data["ranking"]["items"]), 1)
        self.assertEqual(coverage["list_limit"], 100)
        self.platform.calls.clear()
        with self.assertRaises(XhhConfigError) as caught:
            self.execute("--link-id", "999")
        self.assertEqual(caught.exception.code, "post_not_in_recent_own_sample")
        self.assertEqual(len(self.platform.calls), 3)

    def test_duplicate_posts_do_not_repeat_detail_requests(self):
        self.platform.listing["result"]["articles"] *= 2
        data, coverage = self.execute()
        self.assertEqual(len(data["ranking"]["items"]), 1)
        self.assertEqual(coverage["requests"], 4)

    def test_cli_v2_raw_and_no_state_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            credential = root / "fixture.json"
            credential.write_text(json.dumps({"pkey": self.config.pkey, "heybox_id": "101", "protocol_mode": "web"}))
            credential.chmod(0o600)
            state = root / "never-created"
            output = io.StringIO()
            with patch("urllib.request.urlopen", self.platform), contextlib.redirect_stdout(output):
                code = xhh.main(["--config", str(credential), "--data-dir", str(state), "creator-stats", "--raw"])
            result = json.loads(output.getvalue())
            self.assertEqual(code, 0)
            self.assertEqual(result["version"], 2)
            self.assertEqual(result["kind"], "creator-stats")
            self.assertIn("raw", result["data"])
            self.assertFalse(state.exists())

    def test_describe_discovers_command_and_bounds(self):
        import agent_commands
        result = agent_commands.describe(command="creator-stats")
        command = result["commands"][0]
        self.assertTrue(command["requires_account"])
        self.assertEqual(command["parameters"]["raw"]["flags"], ["--raw"])
        self.assertEqual(command["input_schema"]["properties"]["limit"]["maximum"], 7)
        self.assertEqual(command["input_schema"]["properties"]["days"]["type"], "integer")
        for arguments in (("--limit", "8"), ("--days", "0"), ("--days", "91")):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                xhh.parser().parse_args(["creator-stats", *arguments])

    def test_invalid_web_config_is_rejected_without_network(self):
        self.config.heybox_id = "invalid"
        with self.assertRaises(XhhConfigError):
            self.execute()
        self.assertEqual(self.platform.calls, [])


if __name__ == "__main__":
    unittest.main()
