"""Synthetic DX acceptance: no real credentials, requests, or platform writes."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import xhh
import slim_views
import quick_ops
from emoji_catalog import Catalog
from operations import Journal
from xhh_sdk.client import XhhClient
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError
from test_web_context import synthetic_store
from test_tools import PlatformFixture


def synthetic_reads():
    render_noise = {"avatar": "https://example.invalid/avatar.png", "avartar": "https://example.invalid/avatar.png",
                    "medals": [{"color": "#abcdff", "style": "background-image:synthetic", "url": "https://example.invalid/medal.png"} for _ in range(25)]}
    user = {"heybox_id": "101", "username": "Synthetic", "level": 9, **render_noise}
    post = {"linkid": "501", "title": "Synthetic title", "description": "Useful excerpt", "create_at": 123,
            "modify_at": 124, "click": 600, "up": 9, "down": 0, "comment_num": 7,
            "link_award_num": 2, "forward_num": 1, "is_favour": 0, "topics": [{"topic_id": "7214", "name": "Synthetic"}],
            "imgs": ["https://example.invalid/image.png"], "user": user, "h_src": "render-only"}
    inbox = {"message_id": "m1", "linkid": "501", "link_title": "Synthetic title", "topic_name": "Synthetic",
             "comment_a_id": "602", "root_comment_id": "601", "comment_a_text": "Incoming text",
             "comment_b_id": "601", "comment_b_text": "My text", "user_a": user, "user_b": user, "h_src": "tracking"}
    return {"account-info": {"user": user, "switch_config": {"synthetic_client_switch_" + str(i): "enabled" for i in range(430)},
                             "session_expire_at": 456, "need_refresh": False, "post_topic_limit": 5},
            "inbox": {"entries": [inbox for _ in range(5)], "message_unread_num": {"comment": 5}},
            "my-posts": {"post_links": [post for _ in range(5)], "status": "ok"},
            "my-comments": [{"comment": {"commentid": "603", "text": "Own text", "up": 2, "linkid": "501", "user": user},
                              "link": post}], "drafts": [post for _ in range(5)]}


def sizes():
    return {kind: {"raw_bytes": len(json.dumps(raw, ensure_ascii=False).encode("utf-8")),
                   "slim_bytes": len(json.dumps(slim_views.project(kind, raw), ensure_ascii=False).encode("utf-8"))}
            for kind, raw in synthetic_reads().items()}


class AgentDXTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="xhh-dx-synthetic-")))
        self.data = self.root / "synthetic-data"
        self.store = self.stack.enter_context(synthetic_store(self.data))
        self.stack.enter_context(patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                                      if not k.startswith("XHH_") and k != "PYTHONPATH"}, clear=True))

    def seed(self, alias="Synthetic", uid="101", *, session=True):
        self.store.add(alias, identity=uid)
        if session:
            self.store.save_login(alias, pkey="synthetic-local-session-only", identity=uid,
                                  expected_revision=self.store.get(alias).revision, protocol_mode="web")

    def invoke(self, *arguments, factory=XhhClient):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = xhh.main(["--data-dir", str(self.data), *arguments], client_factory=factory)
        return code, json.loads(output.getvalue())

    def test_size_reduction_and_projected_semantics(self):
        for kind, size in sizes().items():
            reduction = 1 - size["slim_bytes"] / size["raw_bytes"]
            self.assertGreaterEqual(reduction, .85 if kind == "account-info" else .60, (kind, size))
        raw = synthetic_reads()
        self.assertLess(sizes()["account-info"]["slim_bytes"], 800)
        self.assertEqual(slim_views.project("account-info", raw["account-info"])["uid"], "101")
        self.assertEqual(slim_views.project("inbox", raw["inbox"])["items"][0]["reply_target"],
                         {"link_id": "501", "reply_to_comment_id": "602"})
        self.assertEqual(slim_views.project("my-posts", raw["my-posts"])["items"][0]["metrics"],
                         {"views_click": 600, "up": 9, "down": 0, "comments": 7, "charges": 2, "forwards": 1, "is_favour": False})
        self.assertEqual(slim_views.project("my-comments", raw["my-comments"])["items"][0]["text"], "Own text")

    def test_all_five_cli_defaults_and_raw_preserve_the_original_objects(self):
        self.seed()
        for kind, raw in synthetic_reads().items():
            before = copy.deepcopy(raw)
            with self.subTest(kind=kind), patch.object(xhh, "read", return_value=(raw, {"identity_verified": True})), \
                    patch.object(xhh, "verify_identity"), patch.object(xhh, "capture_private", return_value={}):
                code, result = self.invoke(kind)
                self.assertEqual(code, 0, result)
                self.assertEqual(result["version"], 2)
                self.assertEqual(result["data"], slim_views.project(kind, raw))
                self.assertTrue(result["meta"]["account_selected"]["auto_selected"])
                code, result = self.invoke(kind, "--raw")
                self.assertEqual(code, 0, result)
                self.assertEqual(result["version"], 1)
                self.assertEqual(result["data"], before)
                self.assertEqual(raw, before)

    def test_single_account_loads_without_an_online_discovery_probe(self):
        self.seed()
        self.seed("Unbound", "202", session=False)
        with patch.object(XhhClient, "account_info", return_value={"heybox_id": "101", "username": "Synthetic"}) as request:
            code, result = self.invoke("account-info")
        self.assertEqual(code, 0, result)
        request.assert_called_once()
        self.assertEqual(result["meta"]["account_selected"]["alias"], "Synthetic")
        self.assertTrue(result["coverage"]["identity_verified"])

    def test_web_account_nested_level_and_provider_expiry_preserve_unknowns_and_raw(self):
        self.seed()
        raw = {"account_detail": {"userid": "101", "username": "Synthetic", "level_info": {"level": 6}},
               "expire_at": 1700000000, "need_refresh": True}
        before = copy.deepcopy(raw)
        with patch.object(xhh, "read", return_value=(raw, {"identity_verified": True})):
            code, result = self.invoke("account-info")
            self.assertEqual(code, 0)
            self.assertEqual(result["data"]["level"], 6)
            self.assertIsNone(result["data"]["session_expire_at"])
            self.assertEqual(result["data"]["provider_expire_at"]["value"], raw["expire_at"])
            self.assertEqual(result["data"]["provider_expire_at"]["source"], "/account/restore_login.expire_at")
            self.assertEqual(result["data"]["provider_expire_at"]["semantics"], "unverified")
            self.assertEqual(self.invoke("account-info", "--raw")[1]["data"], before)
        self.assertEqual(raw, before)
        zero = slim_views.project("account-info", {"account_detail": {"level_info": {"level": 0}},
                                                   "expire_at": 0, "session_expire_at": 0})
        self.assertEqual(zero["level"], 0)
        self.assertEqual(zero["session_expire_at"], 0)
        self.assertEqual(zero["provider_expire_at"]["value"], 0)
        missing = slim_views.project("account-info", {})
        self.assertIsNone(missing["level"])
        self.assertIsNone(missing["provider_expire_at"]["value"])
        self.assertEqual(slim_views.project("account-info", {"level": 0, "level_info": {"level": 6}})["level"], 0)

    def test_observed_inbox_timestamp_shape_preserves_source_zero_and_fraction(self):
        raw = {"timestamp": "1700000000.0000", "comment_a_id": "602", "linkid": "501"}
        before = copy.deepcopy(raw)
        item = slim_views.inbox(raw)
        self.assertEqual(item["created_at"], 1700000000)
        self.assertEqual(item["created_at_source"], "timestamp")
        self.assertEqual(item["created_at_unit"], "unverified")
        self.assertEqual(raw, before)
        for value, expected in (("0.0000", 0), ("1700000000.25", 1700000000.25),
                                 (None, None), ("NaN", None), ("Infinity", None), (-1, None), (True, None)):
            with self.subTest(value=value):
                self.assertEqual(slim_views.inbox({"timestamp": value})["created_at"], expected)
        item = slim_views.inbox({"create_at": 0, "timestamp": "123.0000"})
        self.assertEqual(item["created_at"], 0)
        self.assertEqual(item["created_at_source"], "create_at")

    def test_multiple_or_zero_accounts_fail_clearly_without_constructing_a_client(self):
        factory = Mock(side_effect=AssertionError("client forbidden"))
        code, result = self.invoke("account-info", factory=factory)
        self.assertEqual((code, result["error"]["code"], result["data"]["aliases"]), (1, "account_selection_required", []))
        self.assertFalse(self.data.exists())
        self.seed()
        self.seed("Second", "202")
        code, result = self.invoke("account-info", factory=factory)
        self.assertEqual(code, 1)
        self.assertEqual(result["data"]["authenticated_aliases"], ["Second", "Synthetic"])
        with patch.object(XhhClient, "account_info", return_value={"heybox_id": "202"}):
            self.assertEqual(self.invoke("--account", "Second", "account-info")[0], 0)
        factory.assert_not_called()

    def test_empty_public_reads_use_in_memory_web_context_and_do_not_write_state(self):
        for command in (["hot"], ["feed", "7214"], ["community", "list"], ["topics", "7214"], ["comments", "501"]):
            made = []
            def factory(config):
                made.append(config)
                return XhhClient(config)
            with self.subTest(command=command), patch.object(xhh.browser.Browser, "execute", return_value=({"items": []}, {"status": "complete"})):
                code, result = self.invoke(*command, factory=factory)
            self.assertEqual(code, 0, result)
            self.assertTrue(made[0].extra["public_reader"])
            self.assertEqual((made[0].heybox_id, made[0].protocol_mode), ("0", "web"))
            self.assertTrue(result["meta"]["account_selected"]["public_reader"])
            self.assertFalse(self.data.exists())
        self.assertEqual(self.invoke("emojis", "search", "doge")[0], 0)
        self.assertFalse(self.data.exists())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            self.invoke("--protocol", "app", "hot")
        self.assertEqual(error.exception.code, 2)

    def test_unauthed_record_does_not_silently_fall_back_to_public(self):
        self.seed(session=False)
        self.assertEqual(self.invoke("hot")[1]["error"]["code"], "account_selection_required")

    def test_optional_web_protocol_preserves_public_post_and_account_selection(self):
        for prefix in ([], ["--protocol", "web"]):
            args = xhh.parser().parse_args(["--data-dir", str(self.data), *prefix, "post", "501"])
            config = xhh.load_config(args)
            self.assertTrue(config.extra["public_reader"])
            self.assertEqual(config.protocol_mode, "web")
            self.assertFalse(self.data.exists())
        self.seed()
        for prefix in ([], ["--protocol", "web"]):
            args = xhh.parser().parse_args(["--data-dir", str(self.data), *prefix, "post", "501"])
            config = xhh.load_config(args)
            self.assertEqual(args.account, "Synthetic")
            self.assertTrue(config.extra["account_selected"]["auto_selected"])
            self.assertEqual(config.heybox_id, "101")

    def test_public_cli_runs_the_real_web_signer_against_synthetic_get_responses(self):
        from urllib.parse import urlsplit
        calls = []
        def response(request, timeout, **kwargs):
            calls.append((urlsplit(request.full_url).path, request.get_method()))
            self.assertIn("os_type=web", request.full_url)
            return json.dumps({"status": "ok", "result": {"links": [], "topics": [], "search_result": [],
                                                        "comments": [], "has_more": False}}).encode()
        with patch("paging.read_http", side_effect=response), patch("urllib.request.urlopen", side_effect=AssertionError("network forbidden")):
            for command in (["hot"], ["feed", "7214"], ["community", "list"], ["topics", "Synthetic"], ["comments", "501"]):
                code, result = self.invoke(*command)
                self.assertEqual(code, 0, result)
                self.assertFalse(self.data.exists())
        self.assertGreaterEqual(len(calls), 5)
        self.assertTrue(all(method == "GET" for _, method in calls))

    def test_reply_auto_id_is_stable_when_root_and_paging_are_supplied_later(self):
        self.seed()
        args = ("quick-reply", "501", "--to", "602", "--text", "hello", "--dry-run")
        first = self.invoke(*args)[1]
        later = self.invoke(*args, "--root", "601", "--page", "2")[1]
        self.assertEqual(first["data"]["operation_id"], later["data"]["operation_id"])

    def test_post_auto_reader_uses_the_single_account_and_preserves_selection_metadata(self):
        self.seed()
        args = xhh.parser().parse_args(["--data-dir", str(self.data), "post", "501"])
        config = xhh.load_config(args)
        self.assertEqual(args.account, "Synthetic")
        clients = xhh.load_clients(args, config, XhhClient)
        self.assertTrue(clients["web"].config.extra["account_selected"]["auto_selected"])
        from browser import query_key
        explicit = xhh.parser().parse_args(["--data-dir", str(self.data), "--account", "Synthetic", "post", "501"])
        self.assertEqual(query_key(args), query_key(explicit))

    def test_community_name_resolution_is_exact_unique_and_cached_within_the_command(self):
        client = Mock()
        client.topic_index.return_value = {"topics_list_v2": {"normal": [{"topic_id": "7214", "name": "Synthetic"}]}}
        self.assertEqual(quick_ops.topic_ids(["Synthetic", "Synthetic", "7214"], client=client), ["7214"])
        client.topic_index.assert_called_once()
        with self.assertRaises(XhhConfigError):
            quick_ops.topic_ids(["Synthetic"])
        client.topic_index.return_value["topics_list_v2"]["normal"].append({"topic_id": "7215", "name": "Synthetic"})
        with self.assertRaises(XhhConfigError):
            quick_ops.topic_ids(["Synthetic"], client=client)

    def test_inline_emoji_exact_matching_unknown_brackets_and_boundaries(self):
        catalog = Catalog()
        item = catalog.resolve_shortcode("[cube_捂脸哭]")
        self.assertIsNotNone(item)
        nodes = quick_ops.inline_nodes("a[cube_捂脸哭]b[unknown][cube_doge]", catalog)
        self.assertEqual(nodes[0], {"type": "text", "text": "a"})
        self.assertEqual(nodes[1], {"type": "native_emoji", "id": item["id"]})
        self.assertEqual(nodes[2], {"type": "text", "text": "b[unknown]"})
        self.assertEqual(quick_ops.inline_nodes("[unknown]", catalog), [{"type": "text", "text": "[unknown]"}])

    def test_quick_dry_runs_compile_derive_ids_and_never_construct_a_client_or_journal(self):
        self.seed()
        factory = Mock(side_effect=AssertionError("network client forbidden"))
        commands = [["quick-comment", "501", "--text", "a[cube_捂脸哭]b"],
                    ["quick-reply", "501", "--to", "602", "--text", "a[cube_doge]"],
                    ["quick-draft", "--title", "Synthetic", "--text", "a[cube_doge]", "--community", "7214",
                     "--preview-file", str(self.root / "draft.html")]]
        before = self.store.backend.read()
        for command in commands:
            with patch.object(quick_ops.messages, "send", side_effect=AssertionError("send forbidden")):
                code, result = self.invoke(*command, "--dry-run", factory=factory)
                code2, again = self.invoke(*command, "--dry-run", factory=factory)
            self.assertEqual((code, code2), (0, 0), result)
            self.assertEqual(result["data"]["operation_id"], again["data"]["operation_id"])
            self.assertTrue(result["data"]["operation_id"].startswith("quick-"))
            self.assertFalse(result["coverage"]["journal_reserved"])
            self.assertEqual(result["coverage"]["network"], "not_used")
        self.assertTrue((self.root / "draft.html").is_file())
        self.assertNotIn("<script", (self.root / "draft.html").read_text(encoding="utf-8"))
        self.assertEqual(self.store.backend.read(), before)
        self.assertEqual(list(self.data.glob("*.sqlite*")), [])
        factory.assert_not_called()

    def test_quick_image_draft_is_offline_and_ids_include_title_target_and_media(self):
        from PIL import Image
        self.seed()
        image = self.root / "image.png"
        Image.new("RGB", (4, 4), "red").save(image)
        args = ["quick-draft", "--title", "Synthetic", "--text", "hello", "--image", str(image), "--dry-run"]
        code, result = self.invoke(*args, factory=Mock(side_effect=AssertionError("network forbidden")))
        self.assertEqual(code, 0, result)
        self.assertEqual(result["data"]["prepared"]["spec"]["content"][-1]["type"], "image_sticker")
        different = list(args)
        different[2] = "Changed title"
        self.assertNotEqual(result["data"]["operation_id"], self.invoke(*different)[1]["data"]["operation_id"])
        Image.new("RGB", (4, 4), "blue").save(image)
        self.assertNotEqual(result["data"]["operation_id"], self.invoke(*args)[1]["data"]["operation_id"])
        one = self.invoke("quick-comment", "501", "--text", "hello", "--dry-run")[1]["data"]["operation_id"]
        two = self.invoke("quick-comment", "502", "--text", "hello", "--dry-run")[1]["data"]["operation_id"]
        self.assertNotEqual(one, two)

    def test_quick_confirmation_and_errors_precede_any_request(self):
        self.seed()
        factory = Mock(side_effect=AssertionError("network forbidden"))
        self.assertEqual(self.invoke("quick-comment", "501", "--text", "hello", factory=factory)[1]["error"]["code"], "confirmation_required")
        self.assertEqual(self.invoke("quick-comment", "501", "--text", "", "--dry-run", factory=factory)[0], 1)
        self.assertEqual(self.invoke("quick-comment", "501", "--text", "hello", "--operation-id", "bad/ID", "--dry-run", factory=factory)[0], 1)
        factory.assert_not_called()

    def test_quick_reply_reuses_guarded_sender_and_journal_without_resending(self):
        self.seed()
        fixture = PlatformFixture()
        with patch("urllib.request.urlopen", fixture), patch("paging.read_http", side_effect=lambda request, timeout, **kw: fixture(request, timeout).read()):
            args = ("quick-reply", "501", "--to", "602", "--text", "hello[cube_doge]", "--confirm")
            code, result = self.invoke(*args)
            self.assertEqual(code, 0, result)
            code, again = self.invoke(*args)
            self.assertEqual(code, 0, again)
            self.assertTrue(again["data"]["replayed"])
            self.assertEqual(len([call for call in fixture.calls if call[1] == "POST"]), 1)
            op = Journal(self.data).read("101", result["data"]["operation_id"])
            self.assertEqual(op["context"]["target"]["root_id"], "601")
            self.assertEqual(op["status"], "returned")
            self.assertEqual(self.invoke("quick-reply", "501", "--to", "999", "--text", "bad", "--confirm")[0], 1)
            self.assertEqual(len([call for call in fixture.calls if call[1] == "POST"]), 1)

    def test_quick_comment_uncertain_and_explicit_conflict_remain_closed(self):
        self.seed()
        fixture = PlatformFixture()
        fixture.fail_send = True
        with patch("urllib.request.urlopen", fixture), patch("paging.read_http", side_effect=lambda request, timeout, **kw: fixture(request, timeout).read()):
            args = ("quick-comment", "501", "--text", "hello[cube_doge]", "--operation-id", "synthetic-uncertain", "--confirm")
            self.assertEqual(self.invoke(*args)[1]["error"]["code"], "write_uncertain")
            self.assertEqual(self.invoke(*args)[1]["error"]["code"], "operation_pending_or_uncertain")
            self.assertEqual(self.invoke("quick-comment", "501", "--text", "different", "--operation-id", "synthetic-uncertain", "--confirm")[1]["error"]["code"], "operation_id_conflict")
            self.assertEqual(len([call for call in fixture.calls if call[1] == "POST"]), 1)

    def test_quick_draft_confirm_saves_only_a_draft_and_deduplicates(self):
        self.seed()
        def publish(client, post, *, confirm, upload_local):
            self.assertTrue(confirm)
            self.assertFalse(upload_local)
            self.assertTrue(post.draft)
            return {"link_id": "501", "url": "https://example.invalid/501", "draft": True,
                    "payload": post.build(protocol="web")}
        with patch.object(XhhClient, "account_info", return_value={"heybox_id": "101"}), patch.object(XhhClient, "publish", autospec=True, side_effect=publish) as sender:
            args = ("quick-draft", "--title", "Synthetic", "--text", "hello[cube_doge]", "--confirm")
            code, result = self.invoke(*args)
            self.assertEqual(code, 0, result)
            self.assertTrue(result["data"]["receipt"]["draft"])
            self.assertTrue(self.invoke(*args)[1]["data"]["replayed"])
            self.assertEqual(sender.call_count, 1)

    def test_skill_is_under_80_lines(self):
        self.assertLessEqual(len((ROOT / "SKILL.md").read_text(encoding="utf-8").splitlines()), 80)

    def test_discovery_allows_anonymous_reads_and_requires_one_true_quick_mode(self):
        from agent_commands import command_definitions
        from jsonschema import Draft202012Validator, ValidationError
        definitions = {command["name"]: command for command in command_definitions()}
        self.assertFalse(definitions["hot"]["requires_account"])
        self.assertTrue(definitions["account-info"]["requires_account"])
        schema = definitions["quick-comment"]["input_schema"]
        self.assertNotIn("default", schema["properties"]["dry_run"])
        validator = Draft202012Validator(schema)
        base = {"link_id": "501", "text": "hello"}
        validator.validate({**base, "dry_run": True})
        validator.validate({**base, "confirm": True})
        for mode in ({}, {"dry_run": False}, {"confirm": False}, {"confirm": True, "dry_run": True}):
            with self.assertRaises(ValidationError):
                validator.validate({**base, **mode})

    def test_draft_excerpts_render_typed_body_nodes_without_serialization_noise(self):
        body = [{"type": "html", "text": "<p>First[cube_doge]</p>"}, {"type": "img", "url": "https://example.invalid/image"},
                {"type": "text", "text": "Second"}]
        for value in (body, json.dumps(body)):
            result = slim_views.project("drafts", [{"id": "501", "text": value}])
            self.assertEqual(result["items"][0]["excerpt"], "First[cube_doge]\nSecond")


if __name__ == "__main__":
    unittest.main()
