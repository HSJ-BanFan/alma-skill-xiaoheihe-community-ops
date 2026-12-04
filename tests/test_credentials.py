"""Behavioral vault contracts. Native acceptance is verify_credentials.py."""
from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import multiprocessing
from pathlib import Path
import shlex
import stat
import subprocess
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get("XHH_TEST_SKILL_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "scripts"))
import xhh
from xhh_sdk import accounts, credential_store as vault
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError

SECRET = "fixture-$('quoted')-\\\"-private"
RISK_TOKEN = "fixture-$()-risk"


class SecurityCLI:
    """Models the public security CLI boundary, including its command limit."""

    def __init__(self):
        self.items = {}
        self.calls = []
        self.read_error = None
        self.write_error = False
        self.drop_write = False
        self.failure = None

    def run(self, arguments, **options):
        self.calls.append((arguments, options))
        if self.failure:
            raise self.failure
        assert arguments[0] == "/usr/bin/security"
        assert options["shell"] is False and options["timeout"] == 30
        assert not any(key.startswith("XHH_") or key == "PYTHONPATH" for key in options["env"])
        assert SECRET not in " ".join(arguments)
        if arguments[1:] == ["-i"]:
            command = options["input"]
            assert len(command) < 4096 and command.count("\n") == 1
            words = shlex.split(command)
            assert words[:3] == ["add-generic-password", "-U", "-a"]
            assert words[4:7] == ["-s", vault.SERVICE, "-w"]
            if self.write_error:
                return SimpleNamespace(returncode=1, stdout=SECRET, stderr=SECRET)
            if not self.drop_write:
                self.items[words[3]] = words[7]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        assert arguments[4:6] == ["-s", vault.SERVICE]
        scope = arguments[3]
        if arguments[1] == "delete-generic-password":
            self.items.pop(scope, None)
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        assert arguments[1] == "find-generic-password" and arguments[-1] == "-w"
        code = self.read_error if self.read_error is not None else (0 if scope in self.items else 44)
        return SimpleNamespace(returncode=code, stdout=self.items.get(scope, "") + "\n",
                               stderr=SECRET if code else "")


class SecretService:
    priority = 5

    def __init__(self):
        self.items = {}
        self.read_error = False
        self.write_error = False
        self.drop_write = False
        self.collection_locked = False
        self.item_locked = False
        self.collection_missing = False
        self.connection = SimpleNamespace(close=lambda: None)

    def get_password(self, service, scope):
        assert service == vault.SERVICE
        self.get_preferred_collection()
        self.unlock(SimpleNamespace(is_locked=lambda: self.item_locked))
        if self.read_error:
            raise RuntimeError(SECRET)
        return self.items.get(scope)

    def set_password(self, service, scope, value):
        assert service == vault.SERVICE
        self.get_preferred_collection()
        if self.write_error:
            raise RuntimeError(SECRET)
        if not self.drop_write:
            self.items[scope] = value


class CredentialTests(unittest.TestCase):
    def setUp(self):
        self.context = contextlib.ExitStack()
        self.addCleanup(self.context.close)
        self.folder = Path(self.context.enter_context(tempfile.TemporaryDirectory()))
        self.root = self.folder / "state with spaces"

    @contextlib.contextmanager
    def route(self, platform):
        system = SecurityCLI() if platform == "darwin" else SecretService()
        module = ModuleType("keyring.backends.SecretService")

        class FixtureKeyring(SecretService):
            def __init__(self):
                self.__dict__ = system.__dict__

        module.Keyring = FixtureKeyring
        storage = ModuleType("secretstorage")
        storage.dbus_init = lambda: system.connection

        def collection(connection, path):
            assert path == "/org/freedesktop/secrets/aliases/default"
            if system.collection_missing:
                raise RuntimeError(SECRET)
            return SimpleNamespace(connection=connection,
                                   is_locked=lambda: system.collection_locked)

        storage.Collection = collection
        with patch.object(sys, "platform", platform), \
                patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=fixture",
                                        "XHH_PKEY": SECRET, "PYTHON_KEYRING_BACKEND": ""}), \
                patch.dict(sys.modules, {"keyring.backends.SecretService": module, "secretstorage": storage}), \
                patch.object(vault.subprocess, "run", side_effect=system.run if platform == "darwin" else AssertionError("Linux invoked security CLI")), \
                patch.object(accounts, "posix_lock", new=lambda root: contextlib.nullcontext()):
            yield accounts.AccountStore(self.root), system

    def assert_private_error(self, operation, guidance=True):
        with self.assertRaises(XhhConfigError) as caught:
            operation()
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertIsNone(caught.exception.__cause__)
        if guidance:
            self.assertIn("--env", str(caught.exception))
            self.assertIn("0600", str(caught.exception))
        self.assertFalse(self.root.exists())

    def grow(self, store):
        document = json.loads(store.backend.read())
        prototype = document["accounts"]["fixture"]
        for index in range(20):
            sealed = json.loads(json.dumps(prototype))
            sealed["value"]["alias"] = "volume" + str(index)
            sealed["value"]["sessions"] = {"web": "synthetic-volume-" + "x" * 2048}
            document["accounts"]["volume" + str(index)] = sealed
        store.backend.write(json.dumps(document))

    def seed(self, store):
        store.add("Fixture", identity="101")
        for protocol in ("web",):
            store.save_login("fixture", pkey=SECRET, identity="101",
                             expected_revision=store.get("fixture").revision,
                             protocol_mode=protocol)
        store.set_risk_token("fixture", RISK_TOKEN)
        store.configure("fixture", {"protocol_mode": "web"})

    def test_mac_and_linux_profile_sessions_revisions_and_public_redaction(self):
        for platform, protection in (("darwin", "macos-keychain"), ("linux", "linux-secretservice")):
            with self.subTest(platform=platform), self.route(platform) as (store, _):
                self.seed(store)
                store.add("other")
                self.assertEqual(len(store.list()), 2)
                self.assertEqual(store.get_config("FIXTURE").pkey, SECRET)
                self.assertEqual(store.get_config("fixture").protocol_mode, "web")
                self.assertEqual(store.get_config("fixture").risk_token, RISK_TOKEN)
                status = store.status("fixture")
                self.assertEqual(status["storage"], protection)
                self.assertNotIn(SECRET, json.dumps(status))
                revision = store.get("fixture").revision
                store.configure("fixture", {"timeout": 14})
                self.assertNotEqual(revision, store.get("fixture").revision)
                self.assertEqual(store.get("fixture").sessions, {"web": SECRET})
                with self.assertRaises(XhhConfigError):
                    store.save_login("fixture", pkey=SECRET, identity="101", expected_revision=revision)
                store.remove("other")
                self.assertEqual([item["alias"] for item in store.list()], ["Fixture"])
                self.assertFalse(self.root.exists())

    def test_failed_and_silent_writes_reject_success_and_preserve_old_record(self):
        for platform in ("darwin", "linux"):
            for failure in ("write_error", "drop_write"):
                with self.subTest(platform=platform, failure=failure), self.route(platform) as (store, system):
                    self.seed(store)
                    revision = store.get("fixture").revision
                    setattr(system, failure, True)
                    self.assert_private_error(lambda: store.configure("fixture", {"timeout": 14}))
                    setattr(system, failure, False)
                    self.assertEqual(store.get("fixture").revision, revision)
                    self.assertEqual(store.get_config("fixture").protocol_mode, "web")

    def test_locked_and_unavailable_reads_are_not_missing_accounts(self):
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), self.route(platform) as (store, system):
                self.seed(store)
                system.read_error = 36 if platform == "darwin" else True
                self.assert_private_error(store.list)
                system.read_error = None if platform == "darwin" else False
                self.assertEqual(store.get_config("fixture").pkey, SECRET)

    def test_malformed_vault_documents_and_protection_mismatch_do_not_reset(self):
        for platform in ("darwin", "linux"):
            for value in ("not-json", "[]", '{"schema_version":2,"schema_version":2,"accounts":{}}',
                          '{"schema_version":2,"accounts":{"fixture":{"protection":"plaintext","value":{}}}}',
                          '{"schema_version":true,"accounts":{}}'):
                with self.subTest(platform=platform, shape=value[:12]), self.route(platform) as (store, _):
                    store.backend.write(value)
                    self.assert_private_error(lambda: store.add("new"), guidance=False)
                    self.assertEqual(store.backend.read(), value)


    def test_keychain_large_documents_use_bounded_commands_and_clean_old_chunks(self):
        with self.route("darwin") as (store, system):
            body = json.dumps({"text": "中文$()'" * 1800})
            store.backend.write(body)
            self.assertEqual(store.backend.read(), body)
            manifest = json.loads(store.backend._get(store.backend.scope))
            self.assertGreater(manifest["chunks"], 1)
            self.assertEqual(len(system.items), manifest["chunks"] + 1)
            self.assertTrue(all(len(options.get("input") or "") < 4096 for _, options in system.calls))

    def test_keychain_missing_corrupt_and_tampered_chunks_fail_closed(self):
        for mutation in ("missing", "invalid-base64", "digest"):
            with self.subTest(mutation=mutation), self.route("darwin") as (store, system):
                self.seed(store)
                manifest = json.loads(store.backend._get(store.backend.scope))
                scope = store.backend._chunk_scope(manifest, 0)
                if mutation == "missing":
                    del system.items[scope]
                else:
                    value = "!invalid!" if mutation == "invalid-base64" else base64.b64encode(b"different").decode()
                    system.items[scope] = base64.b64encode(value.encode()).decode()
                self.assert_private_error(store.list, guidance=False)

    def test_keychain_chunk_and_manifest_failures_keep_a_consistent_document(self):
        for failure in ("chunk", "manifest", "uncertain_manifest"):
            with self.subTest(failure=failure), self.route("darwin") as (store, system):
                self.seed(store)
                self.grow(store)
                old = store.backend.read()
                put = store.backend._put
                calls = 0

                def failing_put(scope, value):
                    nonlocal calls
                    calls += 1
                    if failure == "chunk" and calls == 2 or failure == "manifest" and scope == store.backend.scope:
                        raise vault._unavailable("Fixture write failure")
                    put(scope, value)
                    if failure == "uncertain_manifest" and scope == store.backend.scope:
                        raise vault._unavailable("Fixture readback failure")

                with patch.object(store.backend, "_put", side_effect=failing_put):
                    self.assert_private_error(lambda: store.configure("fixture", {"timeout": 14}))
                if failure == "uncertain_manifest":
                    self.assertEqual(store.get("fixture").config["timeout"], 14)
                else:
                    self.assertEqual(store.backend.read(), old)
                self.assertEqual(store.get_config("fixture").pkey, SECRET)
                self.assertFalse(self.root.exists())

    def test_keychain_duplicate_manifest_and_noncanonical_chunk_length_rejected(self):
        with self.route("darwin") as (store, system):
            self.seed(store)
            manifest = store.backend._get(store.backend.scope)
            system.items[store.backend.scope] = base64.b64encode(
                manifest.replace('"version": 1', '"version": 1, "version": 1').encode()).decode()
            self.assert_private_error(store.list, guidance=False)
        with self.route("darwin") as (store, system):
            self.seed(store)
            self.grow(store)
            manifest = json.loads(store.backend._get(store.backend.scope))
            first = store.backend._chunk_scope(manifest, 0)
            second = store.backend._chunk_scope(manifest, 1)
            one = store.backend._get(first)
            two = store.backend._get(second)
            system.items[first] = base64.b64encode(one[:-4].encode()).decode()
            system.items[second] = base64.b64encode((one[-4:] + two).encode()).decode()
            self.assert_private_error(store.list, guidance=False)

    def test_keychain_bad_manifest_and_native_output_fail_closed(self):
        for value in ("!not-base64!", base64.b64encode(b"{}").decode(),
                      base64.b64encode(b'{"version":1,"revision":"x","chunks":999999,"sha256":"x"}').decode()):
            with self.subTest(shape=value[:8]), self.route("darwin") as (store, system):
                system.items[store.backend.scope] = value
                self.assert_private_error(store.list, guidance=False)

    def test_security_missing_executable_timeout_and_errors_are_secret_safe(self):
        for failure in (FileNotFoundError(SECRET), subprocess.TimeoutExpired([SECRET], 30, output=SECRET),
                        subprocess.CalledProcessError(1, [SECRET], stderr=SECRET)):
            with self.subTest(error=type(failure).__name__), self.route("darwin") as (store, system):
                system.failure = failure
                self.assert_private_error(store.list)

    def test_linux_missing_dependency_has_actionable_explicit_fallback(self):
        with patch.object(sys, "platform", "linux"), \
                patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=fixture", "PYTHON_KEYRING_BACKEND": ""}), \
                patch.dict(sys.modules, {"keyring.backends.SecretService": None, "secretstorage": None}):
            self.assert_private_error(lambda: accounts.AccountStore(self.root))

    def test_linux_headless_without_bus_rejects_before_import_or_write(self):
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {}, clear=True):
            self.assert_private_error(lambda: accounts.AccountStore(self.root))

    def test_linux_headless_with_bus_uses_unlocked_secret_service_without_display(self):
        with patch.dict(os.environ, {}, clear=True), self.route("linux") as (store, _):
            self.assertNotIn("DISPLAY", os.environ)
            self.seed(store)
            self.assertEqual(store.get_config("fixture").pkey, SECRET)

    def test_linux_rejects_plaintext_fail_null_chainer_and_arbitrary_overrides(self):
        for backend in ("keyrings.alt.file.PlaintextKeyring", "keyring.backends.fail.Keyring",
                        "keyring.backends.null.Keyring", "keyring.backends.chainer.ChainerBackend", "custom.Keyring"):
            with self.subTest(backend=backend), patch.object(sys, "platform", "linux"), \
                    patch.dict(os.environ, {"PYTHON_KEYRING_BACKEND": backend}):
                self.assert_private_error(lambda: accounts.AccountStore(self.root))

    def test_linux_priority_failure_and_nonpositive_backend_do_not_fall_back(self):
        module = ModuleType("keyring.backends.SecretService")
        storage = ModuleType("secretstorage")
        for priority in (0, -1, property(lambda self: (_ for _ in ()).throw(RuntimeError(SECRET)))):
            module.Keyring = type("UnavailableKeyring", (), {"priority": priority})
            with patch.object(sys, "platform", "linux"), \
                    patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=fixture", "PYTHON_KEYRING_BACKEND": ""}), \
                    patch.dict(sys.modules, {"keyring.backends.SecretService": module, "secretstorage": storage}):
                self.assert_private_error(lambda: accounts.AccountStore(self.root))

    def test_linux_locked_collection_item_and_missing_collection_never_prompt(self):
        for state in ("collection_locked", "item_locked", "collection_missing"):
            with self.subTest(state=state), self.route("linux") as (store, system):
                self.seed(store)
                setattr(system, state, True)
                self.assert_private_error(store.list)
                self.assert_private_error(lambda: store.add("new"))
                setattr(system, state, False)
                self.assertEqual(store.get_config("fixture").pkey, SECRET)

    def test_linux_keyring_property_overrides_rejected_before_backend_use(self):
        for name in ("KEYRING_PROPERTY_PREFERRED_COLLECTION", "KEYRING_PROPERTY_SCHEME",
                     "KEYRING_PROPERTY_SET_PASSWORD"):
            with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {name: SECRET}):
                self.assert_private_error(lambda: accounts.AccountStore(self.root))

    def test_linux_nonstring_secret_is_corrupt_and_not_reset(self):
        with self.route("linux") as (store, system):
            system.items[store.backend.scope] = {"credential": SECRET}
            self.assert_private_error(store.list, guidance=False)

    def test_unknown_os_and_windows_selection_boundaries(self):
        with patch.object(sys, "platform", "freebsd"):
            self.assert_private_error(lambda: accounts.AccountStore(self.root))
        with patch.object(sys, "platform", "win32"):
            self.assertIsNone(vault.store_backend(self.root))

    def test_namespaces_follow_canonical_root_without_exposing_local_paths(self):
        first = vault.KeychainStore(self.root)
        equivalent = vault.KeychainStore(self.root / ".." / self.root.name)
        other = vault.KeychainStore(self.folder / "other")
        self.assertEqual(first.scope, equivalent.scope)
        self.assertNotEqual(first.scope, other.scope)
        self.assertRegex(first.scope, r"^[0-9a-f]{64}$")
        self.assertNotIn(str(self.root), first.scope)

    def test_explicit_env_and_config_bypass_managed_backends(self):
        config_path = self.folder / "explicit.json"
        XhhConfig(pkey=SECRET, heybox_id="101", protocol_mode="web").save(config_path)
        with patch.object(accounts, "_store_backend", side_effect=AssertionError("implicit fallback")), \
                patch.dict(os.environ, {"XHH_PKEY": SECRET, "XHH_HEYBOX_ID": "101", "XHH_PROTOCOL_MODE": "web"}):
            for selector in (["--env"], ["--config", str(config_path)]):
                args = xhh.parser().parse_args([*selector, "drafts"])
                self.assertEqual(xhh.load_config(args).pkey, SECRET)
        self.assertFalse(self.root.exists())

    def test_managed_failure_cli_is_json_and_does_not_implicitly_use_env(self):
        output = io.StringIO()
        with patch.object(sys, "platform", "linux"), patch.dict(os.environ, {"DBUS_SESSION_BUS_ADDRESS": "", "XHH_PKEY": SECRET}), \
                contextlib.redirect_stdout(output):
            code = xhh.main(["--data-dir", str(self.root), "account", "add", "fixture"])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        self.assertNotIn(SECRET, output.getvalue())
        self.assertIn("0600", output.getvalue())
        self.assertFalse(self.root.exists())


def _hold_posix_lock(root, ready, release):
    with vault.posix_lock(Path(root)):
        ready.set()
        release.wait(10)


@unittest.skipUnless(os.name == "posix", "requires real POSIX filesystem and flock")
class PosixCredentialTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.root = self.folder / "private"

    def test_native_lock_writes_only_private_metadata(self):
        with vault.posix_lock(self.root):
            self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((self.root / "accounts.lock").stat().st_mode), 0o600)
        self.assertEqual([path.name for path in self.root.iterdir()], ["accounts.lock"])

    def test_lock_serializes_processes_and_releases_after_errors(self):
        context = multiprocessing.get_context("spawn")
        ready, release = context.Event(), context.Event()
        process = context.Process(target=_hold_posix_lock, args=(str(self.root), ready, release))
        process.start()
        try:
            self.assertTrue(ready.wait(10), "lock holder did not start")
            with patch.object(vault.time, "monotonic", side_effect=[0, 31]):
                with self.assertRaisesRegex(XhhConfigError, "busy"), vault.posix_lock(self.root):
                    pass
        finally:
            release.set()
            process.join(10)
            if process.is_alive():
                process.terminate()
                process.join()
        self.assertEqual(process.exitcode, 0)
        with self.assertRaisesRegex(ValueError, "fixture"), vault.posix_lock(self.root):
            raise ValueError("fixture")
        with vault.posix_lock(self.root):
            pass

    def test_lock_rejects_insecure_root_symlink_hardlink_and_existing_file_store(self):
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o755)
        with self.assertRaises(XhhConfigError), vault.posix_lock(self.root):
            pass
        self.root.chmod(0o700)
        lock = self.root / "accounts.lock"
        target = self.folder / "target"
        target.write_text("metadata")
        target.chmod(0o600)
        lock.symlink_to(target)
        with self.assertRaises(OSError), vault.posix_lock(self.root):
            pass
        lock.unlink()
        os.link(target, lock)
        with self.assertRaises(XhhConfigError), vault.posix_lock(self.root):
            pass
        lock.unlink()
        (self.root / "accounts.json").write_text("existing file")
        with self.assertRaises(XhhConfigError), vault.posix_lock(self.root):
            pass

    def test_config_requires_private_regular_owned_file_and_rejects_symlink(self):
        config = self.folder / "explicit.json"
        XhhConfig(pkey=SECRET, heybox_id="101").save(config)
        self.assertEqual(XhhConfig.from_file(config).pkey, SECRET)
        config.chmod(0o644)
        with self.assertRaises(XhhConfigError):
            XhhConfig.from_file(config)
        config.chmod(0o600)
        link = self.folder / "link"
        link.symlink_to(config)
        with self.assertRaises(XhhConfigError):
            XhhConfig.from_file(link)
        with patch.object(os, "getuid", return_value=config.stat().st_uid + 1):
            with self.assertRaises(XhhConfigError):
                XhhConfig.from_file(config)
        fifo = self.folder / "fifo"
        os.mkfifo(fifo, mode=0o600)
        with self.assertRaises(XhhConfigError):
            XhhConfig.from_file(fifo)

    def test_explicit_config_save_is_atomic_and_never_follows_symlinks(self):
        target = self.folder / "explicit.json"
        XhhConfig(pkey=SECRET, heybox_id="101").save(target)
        original = target.read_bytes()
        with patch("xhh_sdk.config.os.replace", side_effect=OSError(SECRET)):
            with self.assertRaises(XhhConfigError) as caught:
                XhhConfig(pkey="changed-fixture", heybox_id="101").save(target)
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(list(self.folder.iterdir()), [target])
        link = self.folder / "linked.json"
        link.symlink_to(target)
        with self.assertRaises(XhhConfigError):
            XhhConfig(pkey="changed-fixture", heybox_id="101").save(link)
        self.assertEqual(target.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
