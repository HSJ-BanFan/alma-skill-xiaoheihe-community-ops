"""Old protected account schemas retain verified Web sessions without login."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from test_web_context import synthetic_store
from test_web_auth import context, UID, PKEY
from xhh_sdk.exceptions import XhhConfigError
from xhh_sdk.config import XhhConfig
from dataclasses import fields
import xhh


class WebOnlyAccountCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.store = self.stack.enter_context(synthetic_store(self.root))
        self.record = {
            "alias": "Synthetic", "identity": UID, "revision": "a" * 32,
            "config": {"protocol_mode": "app", "timeout": 12, "java": {"ignored": True},
                       "signer_jar": None, "signer_bundle": "old", "signer_other": [], "imei": "old"},
            "sessions": {"app": {"obsolete": True}, "web": PKEY},
            "session_contexts": {"app": {"ignored": True}, "web": context().to_dict()},
            "risk_token": "synthetic-obsolete-app-risk",
            "verified_identity": {"identity": UID, "protocol": "web", "method": "web-qr",
                                  "verified_at": "2026-12-04T00:00:00+00:00"},
            "login_phone": {"obsolete": True}, "login_phones": "obsolete", "signer_jar": "obsolete",
        }

    def write(self, version, record=None):
        self.store.backend.write(json.dumps({"schema_version": version, "accounts": {"synthetic": {
            "protection": self.store.backend.protection, "value": record or self.record}}}))

    def test_runtime_defaults_and_config_surface_are_web_only(self):
        config = XhhConfig(pkey=PKEY, heybox_id=UID)
        config.validate()
        self.assertEqual(config.protocol_mode, "web")
        self.assertFalse({"java", "signer_jar", "signer_bundle", "imei", "device_info", "app_version"}
                         & {field.name for field in fields(config)})
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(xhh.main(["--data-dir", str(self.root), "describe"]), 0)
        self.assertEqual(set(json.loads(output.getvalue())["data"]["authentication"]["protocols"]), {"web"})

    def test_old_dual_sessions_preserve_web_context_without_writing_or_relogin(self):
        for version in (1, 2, 3, 4):
            with self.subTest(schema=version):
                self.write(version)
                before = self.store.backend.read()
                current = self.store.get("Synthetic")
                config = self.store.get_config("Synthetic")
                self.assertEqual(current.sessions, {"web": PKEY})
                self.assertEqual(current.revision, "a" * 32)
                self.assertEqual(current.verified_identity.method, "web-qr")
                self.assertEqual(config.protocol_mode, "web")
                self.assertEqual(config.pkey, PKEY)
                self.assertEqual(config.web_context, context())
                self.assertEqual(config.risk_token, context().risk_token)
                self.assertEqual(config.timeout, 12)
                self.assertNotIn("signer_jar", current.config)
                self.assertNotIn("login_phone", self.store.status("Synthetic"))
                args = xhh.parser().parse_args(["--data-dir", str(self.root), "post", "123"])
                selected = xhh.load_config(args)
                self.assertEqual(args.account, "Synthetic")
                self.assertTrue(selected.extra["account_selected"]["auto_selected"])
                self.assertEqual(selected.pkey, PKEY)
                self.assertEqual(selected.web_context, context())
                self.assertEqual(self.store.backend.read(), before)
                self.store.configure("Synthetic", {"timeout": 13})
                migrated = self.store.get_config("Synthetic")
                self.assertEqual(migrated.pkey, PKEY)
                self.assertEqual(migrated.web_context, context())
                saved = json.loads(self.store.backend.read())["accounts"]["synthetic"]["value"]
                self.assertEqual(saved["sessions"], {"web": PKEY})
                self.assertEqual(saved.get("login_phones", []), [])

    def test_flat_legacy_web_cookie_is_kept_and_app_cookie_is_never_converted(self):
        for mode in ("web", "app"):
            row = {"alias": "Synthetic", "identity": UID, "revision": "b" * 32,
                   "config": {"protocol_mode": mode, "java": "old"}, "pkey": PKEY}
            self.write(1, row)
            if mode == "web":
                self.assertEqual(self.store.get_config("Synthetic").pkey, PKEY)
            else:
                self.assertEqual(self.store.get("Synthetic").sessions, {})
                with self.assertRaises(XhhConfigError): self.store.get_config("Synthetic")

    def test_obsolete_app_observation_is_ignored_but_corrupt_web_evidence_is_rejected(self):
        self.record["verified_identity"] = {"protocol": "app", "method": "sms", "phone": "obsolete"}
        self.write(4)
        self.assertIsNone(self.store.get("Synthetic").verified_identity)
        self.assertEqual(self.store.get_config("Synthetic").web_context, context())
        self.record["verified_identity"] = {"protocol": "web", "identity": "999"}
        self.write(4)
        before = self.store.backend.read()
        with self.assertRaises(XhhConfigError): self.store.get("Synthetic")
        self.assertEqual(self.store.backend.read(), before)

    def test_removed_cli_options_stop_before_network_or_store_access(self):
        for args in (["--protocol", "app", "post", "123"], ["signer", "inspect"],
                     ["games", "info", "123"], ["account", "status", "Synthetic", "--phone", "obsolete"],
                     ["account", "login", "Synthetic", "--method", "sms", "--confirm"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as exit:
                    xhh.main(["--data-dir", str(self.root), *args])
                self.assertEqual(exit.exception.code, 2)
