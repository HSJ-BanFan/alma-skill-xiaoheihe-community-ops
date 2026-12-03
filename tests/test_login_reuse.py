"""Public login discovery and reuse, with synthetic state and blocked traffic."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get("XHH_TEST_SKILL_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "scripts"))
import xhh
from xhh_sdk import accounts, cli
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhAuthError, XhhConfigError
from xhh_sdk.transport import Transport


class LoginReuseTests(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        self.directory = Path(self.context.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.data = self.directory / "synthetic state with spaces"
        self.home = self.directory / "synthetic home"
        self.context.enter_context(patch.object(Path, "home", return_value=self.home))
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith("XHH_") and key != "PYTHONPATH"}
        self.context.enter_context(patch.dict(os.environ, environment, clear=True))
        self.context.enter_context(patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")))
        self.context.enter_context(patch.object(
            Transport, "signed_request", side_effect=AssertionError("platform traffic forbidden")))
        self.context.enter_context(patch.object(accounts, "_store_backend", return_value=None))
        self.context.enter_context(patch.object(
            accounts, "_dpapi", side_effect=lambda value, decrypt=False: value))
        self.context.enter_context(patch.object(accounts, "_restrict_directory", return_value=None))
        self.context.enter_context(patch.object(
            accounts.AccountStore, "_locked", new=lambda self: contextlib.nullcontext()))

    def invoke(self, *arguments, sdk=False, explicit=True):
        output = io.StringIO()
        prefix = ["--data-dir", str(self.data)] if explicit else []
        with contextlib.redirect_stdout(output):
            code = (cli.main if sdk else xhh.main)([*prefix, *arguments])
        return code, json.loads(output.getvalue())

    def seed(self, protocol="web"):
        self.invoke("account", "add", "Fixture")
        store = accounts.AccountStore(self.data)
        store.save_login("Fixture", pkey="synthetic-private-session", identity="12345678",
                         expected_revision=store.get("Fixture").revision, protocol_mode=protocol)
        return store

    def test_cold_start_discovery_drives_account_listing_without_guessing(self):
        code, result = self.invoke("describe")
        self.assertEqual(code, 0)
        guidance = result["data"]["authentication"]
        self.assertEqual(guidance["discover_argv"], ["account", "list"])
        self.assertEqual(guidance["data_dir"]["path"], str(self.data.absolute()))
        self.assertEqual(guidance["session_valid"], "not_checked")
        self.assertFalse(guidance["data_dir"]["scans_other_directories"])
        self.assertFalse(self.data.exists())
        code, listed = self.invoke(*guidance["discover_argv"])
        self.assertEqual(code, 0)
        self.assertEqual(listed["accounts"], [])
        self.assertEqual(listed["data_dir"], str(self.data.absolute()))
        self.assertEqual(listed["session_valid"], "not_checked")
        self.assertIn("account add", listed["next"])
        self.assertFalse(self.data.exists())

    def test_discovery_shows_chosen_directory_and_preserves_precedence(self):
        with patch.dict(os.environ, {"XHH_DATA_DIR": str(self.directory / "environment state")}):
            _, explicit = self.invoke("describe")
            _, inherited = self.invoke("describe", explicit=False)
        _, default = self.invoke("describe", explicit=False)
        self.assertEqual(explicit["data"]["authentication"]["data_dir"]["path"], str(self.data))
        self.assertEqual(inherited["data"]["authentication"]["data_dir"]["path"],
                         str(self.directory / "environment state"))
        self.assertEqual(default["data"]["authentication"]["data_dir"]["path"],
                         str(self.home / ".xiaoheihe-tools"))
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_sdk_and_tool_explicit_roots_share_accounts_and_keep_distinct_defaults(self):
        self.seed()
        _, tool = self.invoke("account", "list")
        _, sdk = self.invoke("account", "list", sdk=True)
        self.assertEqual(tool, sdk)
        self.assertEqual(tool["accounts"][0]["alias"], "Fixture")
        self.assertIn("account status", tool["next"])
        with patch.dict(os.environ, {"XHH_DATA_DIR": str(self.data)}):
            _, default_sdk = self.invoke("account", "list", sdk=True, explicit=False)
        self.assertEqual(default_sdk["accounts"], [])
        self.assertEqual(default_sdk["data_dir"], str(self.home / ".xhh_sdk"))

    def test_saved_web_reuses_restore_login_and_explicit_app_remains_missing(self):
        store = self.seed()
        before = (self.data / "accounts.json").read_bytes()
        with patch.object(Transport, "signed_request", return_value={"result": {"heybox_id": "12345678"}}) as request:
            code, result = self.invoke("--account", "Fixture", "account-info")
        self.assertEqual(code, 0)
        self.assertTrue(result["ok"])
        request.assert_called_once_with("/account/restore_login")
        _, status = self.invoke("account", "status", "Fixture")
        self.assertEqual(status["data_dir"], str(self.data))
        self.assertEqual(status["session_valid"], "not_checked")
        self.assertFalse(status["api_identity_verified"])
        code, missing = self.invoke("--account", "Fixture", "--protocol", "app", "account-info")
        self.assertEqual(code, 1)
        self.assertEqual(missing["error"]["code"], "app_session_missing")
        self.assertFalse(missing["error"]["retry_allowed"])
        self.assertIn("account login Fixture --method sms --confirm", missing["error"]["fix"])
        self.assertIn("account login --help", missing["error"]["fix"])
        self.assertEqual(store.get_config("Fixture").protocol_mode, "web")
        self.assertEqual((self.data / "accounts.json").read_bytes(), before)
        self.assertNotIn("synthetic-private-session", json.dumps(status))

    def test_missing_web_and_both_sessions_give_confirmed_login_outlines(self):
        self.seed("app")
        code, missing = self.invoke("--account", "Fixture", "--protocol", "web", "account-info")
        self.assertEqual(code, 1)
        self.assertEqual(missing["error"]["code"], "web_session_missing")
        self.assertIn("account login Fixture --method creator --confirm", missing["error"]["fix"])
        self.invoke("account", "logout", "Fixture", "--all-sessions", "--confirm")
        code, empty = self.invoke("--account", "Fixture", "account-info")
        self.assertEqual(code, 1)
        self.assertEqual(empty["error"]["code"], "session_missing")
        self.assertIn("--method sms --confirm", empty["error"]["fix"])
        self.assertIn("--method creator --confirm", empty["error"]["fix"])

    def test_expired_stub_does_not_change_session_or_try_app(self):
        self.seed()
        before = (self.data / "accounts.json").read_bytes()
        with patch.object(Transport, "signed_request", side_effect=XhhAuthError("synthetic expired")) as request:
            code, expired = self.invoke("--account", "Fixture", "account-info")
        self.assertEqual(code, 1)
        self.assertEqual(expired["error"]["code"], "web_session_expired")
        self.assertFalse(expired["error"]["retry_allowed"])
        request.assert_called_once_with("/account/restore_login")
        self.assertEqual((self.data / "accounts.json").read_bytes(), before)

    def test_unavailable_store_is_a_failure_not_an_empty_list_or_login_prompt(self):
        with patch.object(accounts, "_store_backend", side_effect=XhhConfigError("synthetic vault unavailable")):
            code, result = self.invoke("account", "list")
        self.assertEqual(code, 1)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"]["code"], "configuration_error")
        self.assertNotIn("accounts", result)
        self.assertFalse(self.data.exists())

    def test_legacy_config_and_environment_sources_do_not_import_managed_state(self):
        config = XhhConfig(pkey="synthetic-private-session", heybox_id="12345678", protocol_mode="web")
        path = config.save(self.directory / "private config.json")
        for selector in (("--config", str(path)), ("--env",)):
            with self.subTest(selector=selector), patch.dict(os.environ, {
                    "XHH_PKEY": config.pkey, "XHH_HEYBOX_ID": config.heybox_id, "XHH_PROTOCOL_MODE": "web"}), \
                    patch.object(Transport, "signed_request", return_value={"result": {"heybox_id": "12345678"}}):
                code, result = self.invoke(*selector, "account-info")
                self.assertEqual(code, 0)
                self.assertTrue(result["ok"])
                self.assertFalse((self.data / "accounts.json").exists())
                self.assertEqual(accounts.AccountStore(self.data).list(), [])


if __name__ == "__main__":
    unittest.main()
