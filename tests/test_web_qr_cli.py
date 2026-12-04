"""Actual CLI dispatch, private PNG lifetime and independent decoder controls."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import xhh
from xhh_sdk import cli, web_auth as auth
from xhh_sdk.qr_display import QrDisplay, png_bytes
from test_web_auth import context, offline, responses, confirmed, ok, QR, UID, PKEY, RISK
from test_web_context import synthetic_store


class WebQrCLITests(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.data = self.root / "synthetic-data"
        self.store = self.stack.enter_context(synthetic_store(self.data))
        self.store.add("Synthetic", identity=UID)
        self.store.save_login("Synthetic", pkey="synthetic-old-web", identity=UID,
            expected_revision=self.store.get("Synthetic").revision, protocol_mode="web")
        self.private = self.root / "context.json"
        self.private.write_text(json.dumps(context().to_dict()))
        self.private.chmod(0o600)
        self.stack.enter_context(patch.dict(os.environ, {k: v for k, v in os.environ.items()
            if not k.startswith("XHH_") and k != "PYTHONPATH"}, clear=True))
        self.stack.enter_context(patch("webbrowser.open", side_effect=AssertionError("browser forbidden")))

    def invoke(self, extra=(), *, sdk=False, with_context=True):
        args = ["--data-dir", str(self.data), "account", "login", "Synthetic", "--method", "web-qr", "--confirm"]
        if with_context:
            args += ["--web-context", str(self.private)]
        output, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = (cli.main if sdk else xhh.main)(args + list(extra))
        return code, output.getvalue(), error.getvalue()

    def test_both_cli_dispatchers_save_and_reuse_context_without_browser(self):
        for sdk in (False, True):
            with offline() as handler:
                code, output, error = self.invoke(sdk=sdk)
            self.assertEqual(code, 0, output)
            self.assertEqual(len(handler.calls), 6)
            result = json.loads(output)
            self.assertTrue(result["candidate_persisted"])
            self.assertEqual(self.store.get_config("Synthetic", protocol="web").web_context, context())
            for secret in (PKEY, RISK, QR, "synthetic-challenge-only"):
                self.assertNotIn(secret, output + error)
            path = Path(error.split("QR image: ")[1].splitlines()[0])
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())
        with offline():
            self.assertEqual(self.invoke(with_context=False)[0], 0)

    def test_failure_branches_preserve_previous_record_and_clean_image(self):
        failures = [ok({"error": "unobserved"}), {"status": "show_captcha"},
                    ok({"error": "ok", "pkey": PKEY, "profile": {"heybox_id": "999"}}),
                    OSError("synthetic-secret-url"), KeyboardInterrupt()]
        for reply in failures:
            with self.subTest(reply=type(reply).__name__), offline([responses()[0], reply]):
                before = self.store.backend.read()
                code, output, error = self.invoke()
                self.assertEqual(code, 1)
                self.assertEqual(self.store.backend.read(), before)
                path = Path(error.split("QR image: ")[1].splitlines()[0])
                self.assertFalse(path.exists())
                self.assertNotIn("synthetic-secret-url", output + error)

    def test_both_verification_failures_budget_and_revision_keep_the_record(self):
        cases = [([responses()[0], confirmed(), {"status": "login"}], ()),
                 ([responses()[0], confirmed(), responses()[4], {"status": "login"}], ()),
                 ([responses()[0], confirmed(), responses()[4], ok({"profile": {"heybox_id": "999"}})], ()),
                 ([responses()[0], confirmed(), responses()[4]], ("--max-requests", "3"))]
        for replies, extra in cases:
            before = self.store.backend.read()
            with offline(replies):
                code, output, error = self.invoke(extra)
            self.assertEqual(code, 1, output)
            self.assertEqual(self.store.backend.read(), before)
            path = Path(error.split("QR image: ")[1].splitlines()[0])
            self.assertFalse(path.exists())
        concurrent = []
        def mutate(request, index):
            if index == 6:
                self.store.configure("Synthetic", {"timeout": 29})
                concurrent.append(self.store.backend.read())
        with offline(hook=mutate):
            code, output, _ = self.invoke()
        self.assertEqual(code, 1, output)
        self.assertEqual(self.store.backend.read(), concurrent[0])

    def test_missing_context_and_method_protocol_conflict_make_zero_requests(self):
        with offline() as handler:
            self.assertEqual(self.invoke(with_context=False)[0], 1)
            self.assertFalse(handler.calls)
        output = io.StringIO()
        with offline() as handler, contextlib.redirect_stdout(output):
            code = cli.main(["--data-dir", str(self.data), "--protocol", "app", "account", "login",
                             "Synthetic", "--method", "web-qr", "--web-context", str(self.private), "--confirm"])
        self.assertEqual(code, 1)
        self.assertFalse(handler.calls)

    def test_independent_png_decode_special_and_long_content(self):
        import zxingcpp
        from PIL import Image
        for content in (QR, "https://example.invalid/scan?qr=特殊字符%26%3D+&value=\"test\"",
                        "https://example.invalid/scan?qr=" + "synthetic-long-" * 120):
            image = Image.open(io.BytesIO(png_bytes(content)))
            barcode = zxingcpp.read_barcode(image)
            self.assertIsNotNone(barcode)
            self.assertEqual(barcode.bytes, content.encode("utf-8"))

    def test_encoder_fixed_source_and_license_are_packaged(self):
        sdk = Path(cli.__file__).parent
        source = json.loads((sdk / "QRCODE_SOURCE.json").read_text())
        self.assertEqual(source["commit"], "720f62bddb7226106071d4728c292cb1df519ceb")
        self.assertEqual(hashlib.sha256((sdk / "qrcodegen.py").read_bytes()).hexdigest(), source["vendored_sha256"])
        self.assertIn("Copyright (c) Project Nayuki", (sdk / source["license_file"]).read_text())

    def test_private_image_permissions_cleanup_and_unrelated_files_survive(self):
        with QrDisplay(stream=io.StringIO()) as display:
            display.show(auth.QrChallenge(QR, "synthetic-challenge-only", 1))
            path, directory = display.path, display.directory
            self.assertTrue(path.is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            unrelated = directory / "caller-file.txt"
            unrelated.write_text("synthetic caller file")
        self.assertFalse(path.exists())
        self.assertEqual(unrelated.read_text(), "synthetic caller file")
        unrelated.unlink()
        directory.rmdir()
        with self.assertRaises(RuntimeError):
            with QrDisplay(stream=io.StringIO()) as display:
                display.show(auth.QrChallenge(QR, "synthetic-challenge-only", 1))
                path = display.path
                raise RuntimeError("synthetic callback failure")
        self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
