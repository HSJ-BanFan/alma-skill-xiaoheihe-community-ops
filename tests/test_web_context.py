"""Synthetic protected-store and configuration recovery behavior."""
import contextlib
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from xhh_sdk import accounts
from xhh_sdk.client import XhhClient
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError
from xhh_sdk.transport import Transport
from test_web_auth import context, PKEY, UID, RISK
from xhh_sdk.web_context import WebSessionContext


class SyntheticBackend:
    protection = "synthetic-test-stub"

    def __init__(self, root):
        self.path = root / "synthetic-vault.json"

    def read(self):
        return self.path.read_text() if self.path.exists() else None

    def write(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.write_text(value)
        self.path.chmod(0o600)


@contextlib.contextmanager
def synthetic_store(root):
    with patch.object(accounts, "_store_backend", side_effect=SyntheticBackend), patch.object(
            accounts.AccountStore, "_locked", new=lambda _: contextlib.nullcontext()), patch.object(
            accounts, "_dpapi", side_effect=AssertionError("native vault forbidden")), patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")):
        yield accounts.AccountStore(root)


class WebContextTests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.dict(os.environ, {k: v for k, v in os.environ.items()
            if not k.startswith("XHH_") and k != "PYTHONPATH"}, clear=True))
        self.store = self.stack.enter_context(synthetic_store(self.root))
        self.store.add("Synthetic", identity=UID)
        self.save("app", "synthetic-app-session-only")
        self.store.set_risk_token("Synthetic", "synthetic-app-risk-only")

    def save(self, protocol, pkey, **options):
        return self.store.save_login("Synthetic", pkey=pkey, identity=UID,
            expected_revision=self.store.get("Synthetic").revision, protocol_mode=protocol, **options)

    def test_context_and_observation_saved_atomically_and_restored(self):
        self.save("web", PKEY, web_context=context(), observation=accounts.VerifiedLoginObservation(
            identity=UID, protocol="web", method="web-qr"))
        document = json.loads(self.store.backend.read())
        self.assertEqual(document["schema_version"], 4)
        web = self.store.get_config("Synthetic", protocol="web")
        app = self.store.get_config("Synthetic", protocol="app")
        self.assertEqual(web.web_context, context())
        self.assertEqual(web.risk_token, RISK)
        self.assertEqual(app.risk_token, "synthetic-app-risk-only")
        self.assertEqual(app.pkey, "synthetic-app-session-only")
        self.assertIsNone(app.web_context)
        requests = []
        with patch.object(Transport, "_open", side_effect=lambda req: (
                requests.append(req) or json.dumps({"status": "ok", "result": {"profile": {"heybox_id": UID}}}).encode())):
            self.assertEqual(XhhClient(web).account_info()["profile"]["heybox_id"], UID)
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(requests[0].full_url).query)
        self.assertEqual(params["device_id"], [context().public.device_id])
        self.assertEqual(params["x_app"], ["heybox_website"])
        self.assertNotIn("_rnd", params)
        self.assertIn(RISK, requests[0].get_header("Cookie"))
        self.assertNotIn("synthetic-app-risk-only", requests[0].get_header("Cookie"))

    def test_app_save_preserves_context_and_old_web_method_clears_it(self):
        self.save("web", PKEY, web_context=context())
        self.save("app", "synthetic-new-app-session")
        self.assertEqual(self.store.get_config("Synthetic", protocol="web").web_context, context())
        self.save("web", "synthetic-legacy-web-session")
        self.assertIsNone(self.store.get_config("Synthetic", protocol="web").web_context)
        self.save("web", PKEY, web_context=context())
        self.store.logout("Synthetic", protocol="web")
        self.assertFalse(self.store.get("Synthetic").session_contexts)

    def test_revision_binding_protocol_and_backend_failures_preserve_bytes(self):
        before = self.store.backend.read()
        args = dict(pkey=PKEY, identity=UID, expected_revision=self.store.get("Synthetic").revision,
                    protocol_mode="web", web_context=context())
        for wrong in ({"expected_revision": "0" * 32}, {"identity": "999"}, {"protocol_mode": "app"},
                      {"observation": accounts.VerifiedLoginObservation(UID, "app", "sms")}):
            with self.assertRaises(XhhConfigError):
                self.store.save_login("Synthetic", **{**args, **wrong})
            self.assertEqual(self.store.backend.read(), before)
        with patch.object(SyntheticBackend, "write", side_effect=XhhConfigError("synthetic backend unavailable")):
            with self.assertRaises(XhhConfigError):
                self.store.save_login("Synthetic", **args)
        self.assertEqual(self.store.backend.read(), before)

    def test_explicit_config_round_trip_keeps_context(self):
        config = XhhConfig(PKEY, UID, protocol_mode="web", web_context=context())
        path = self.root / "private-config.json"
        config.save(path)
        restored = XhhConfig.from_file(path)
        self.assertEqual(restored.web_context, context())
        self.assertEqual(restored.cookie_web, config.cookie_web)
        self.assertNotIn(PKEY, repr(restored))
        self.assertNotIn("synthetic-web-risk-only", repr(restored))

    def test_schema_1_2_3_compatibility_and_unknown_context_rejected(self):
        base = json.loads(self.store.backend.read())
        for version in (1, 2, 3):
            document = json.loads(json.dumps(base))
            document["schema_version"] = version
            value = document["accounts"]["synthetic"]["value"]
            if version == 1:
                value["pkey"] = value.pop("sessions")["app"]
            self.store.backend.write(json.dumps(document))
            self.assertEqual(self.store.get_config("Synthetic").pkey, "synthetic-app-session-only")
        self.store.backend.write(json.dumps(base))
        self.save("web", PKEY, web_context=context())
        document = json.loads(self.store.backend.read())
        value = document["accounts"]["synthetic"]["value"]["session_contexts"]["web"]
        value["cookies"] = {"challenge_marker": "synthetic-marker"}
        self.store.backend.write(json.dumps(document))
        with self.assertRaises(XhhConfigError):
            self.store.get("Synthetic")

    def test_private_context_rejects_sizes_fields_and_permissions(self):
        path = self.root / "private-context.json"
        path.write_text(json.dumps(context().to_dict()))
        path.chmod(0o600)
        self.assertEqual(WebSessionContext.from_file(path), context())
        for raw in ("x" * 65537, '{"schema_version":1,"schema_version":1}', "[]"):
            path.write_text(raw)
            with self.assertRaises(XhhConfigError):
                WebSessionContext.from_file(path)
        if os.name == "posix":
            path.write_text(json.dumps(context().to_dict()))
            path.chmod(0o644)
            with self.assertRaises(XhhConfigError):
                WebSessionContext.from_file(path)


if __name__ == "__main__":
    unittest.main()
