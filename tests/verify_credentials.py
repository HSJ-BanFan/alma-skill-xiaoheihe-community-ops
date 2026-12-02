"""Native synthetic vault acceptance through source and installed artifacts.

Run only in an unlocked, disposable user vault session. No platform login or
network requests are made; subprocess output and exceptions stay secret-safe.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import venv

ROOT = Path(__file__).resolve().parents[1]
SECRET = "synthetic-only-$('quotes')-\\\"-session"
RISK = "synthetic-only-risk-$()"
DEVICE = "synthetic-中文-$()'\\\"" * 500


def install_native_wheel(python, wheel, *, cwd, environment):
    result = subprocess.run([str(python), "-I", "-m", "pip", "install", "--no-index", "--no-deps",
                             "--ignore-installed", str(wheel)],
                            cwd=cwd, env=environment, capture_output=True, text=True,
                            encoding="utf-8", timeout=120, shell=False)
    assert result.returncode == 0, "native wheel installation failed"


def probe(style, action, root):
    if style == "source":
        sys.path.insert(0, str(ROOT / "scripts"))
        from xhh_sdk.accounts import AccountStore
        from xhh_sdk.credential_store import SERVICE
    else:
        import sysconfig
        import xiaoheihe_tools
        assert Path(xiaoheihe_tools.__file__).resolve().is_relative_to(
            Path(sysconfig.get_path("purelib")).resolve()), "native probe imported external package"
        from xiaoheihe_tools.xhh_sdk.accounts import AccountStore
        from xiaoheihe_tools.xhh_sdk.credential_store import SERVICE
    store = AccountStore(root)
    if action == "seed":
        store.add("fixture", identity="101")
        for mode in ("app", "web"):
            store.save_login("fixture", identity="101", pkey=SECRET,
                             protocol_mode=mode, expected_revision=store.get("fixture").revision)
        store.set_risk_token("fixture", RISK)
        store.configure("fixture", {"protocol_mode": "web", "device_info": DEVICE})
    if action in ("seed", "verify"):
        config = store.get_config("FIXTURE")
        assert config.pkey == SECRET and config.risk_token == RISK
        assert config.device_info == DEVICE and config.protocol_mode == "web"
        assert store.get_config("fixture", protocol="app").pkey == SECRET
        public = json.dumps(store.status("fixture"))
        assert SECRET not in public and RISK not in public and DEVICE not in public
        revision = store.get("fixture").revision
        store.configure("fixture", {"protocol_mode": "web"})
        assert store.get("fixture").revision != revision
        if os.name == "posix":
            assert sorted(path.name for path in root.iterdir()) == ["accounts.lock"]
        else:
            assert SECRET.encode() not in (root / "accounts.json").read_bytes()
        return
    assert action == "cleanup"
    for item in store.list():
        store.remove(item["alias"])
    assert store.list() == []
    if store.backend is not None:
        if sys.platform == "darwin":
            manifest = store.backend._manifest(store.backend._get(store.backend.scope))
            store.backend._delete_chunks(manifest)
            result = store.backend._run(["delete-generic-password", "-a", store.backend.scope, "-s", SERVICE])
            assert result.returncode == 0
        else:
            store.backend.keyring.delete_password(SERVICE, store.backend.scope)
        assert store.backend.read() is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", choices=("source", "installed"))
    parser.add_argument("--action", choices=("seed", "verify", "cleanup"))
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    stage = "arguments"
    try:
        if args.probe:
            stage = f"{args.probe}-{args.action}"
            probe(args.probe, args.action, args.root)
            print(json.dumps({"ok": True}))
            return 0
        sys.path.insert(0, str(ROOT / "tests"))
        from test_packaging import build_distributions, verify_wheel
        with tempfile.TemporaryDirectory(prefix="xhh-native-credentials-") as temporary:
            stage = "wheel-build"
            work = Path(temporary)
            build = work / "build"
            build.mkdir()
            wheel, _ = build_distributions(ROOT, build)
            verify_wheel(ROOT, wheel)
            installed = work / "installed"
            # Linux's optional keyring is explicitly installed in the parent CI
            # environment. Core no-dependency installs are checked by verify_portable.
            venv.EnvBuilder(with_pip=True, system_site_packages=True).create(installed)
            binary = installed / ("Scripts" if os.name == "nt" else "bin")
            python = binary / ("python.exe" if os.name == "nt" else "python")
            console = binary / ("xhh.exe" if os.name == "nt" else "xhh")
            environment = {key: value for key, value in os.environ.items()
                           if not key.startswith("XHH_") and key != "PYTHONPATH"}
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            unrelated = work / "unrelated cwd"
            unrelated.mkdir()

            def invoke(arguments):
                result = subprocess.run([str(arg) for arg in arguments], cwd=unrelated,
                                        env=environment, capture_output=True, text=True,
                                        encoding="utf-8", timeout=120, shell=False)
                assert result.returncode == 0, "native artifact command failed"
                assert SECRET not in result.stdout + result.stderr
                assert RISK not in result.stdout + result.stderr
                return result

            stage = "native-wheel-install"
            install_native_wheel(python, wheel, cwd=unrelated, environment=environment)
            root = work / "state with spaces"
            script = Path(__file__).resolve()
            source = [sys.executable, "-I", "-X", "utf8", ROOT / "scripts/xhh.py"]
            commands = [source, [console]]
            try:
                stage = "source-seed"
                invoke([sys.executable, "-I", "-X", "utf8", script, "--probe", "source",
                        "--action", "seed", "--root", root])
                stage = "installed-read"
                invoke([python, "-I", "-X", "utf8", script, "--probe", "installed",
                        "--action", "verify", "--root", root])
                stage = "cli-status"
                for command in commands:
                    status = json.loads(invoke([*command, "--data-dir", root,
                                               "account", "status", "fixture"]).stdout)
                    assert status["authenticated"] and status["session_valid"] == "not_checked"
                stage = "concurrent-adds"
                with ThreadPoolExecutor(max_workers=6) as pool:
                    futures = [pool.submit(invoke, [*commands[index % 2], "--data-dir", root,
                                                     "account", "add", f"concurrent-{index}"])
                               for index in range(6)]
                    for future in futures:
                        assert json.loads(future.result().stdout)["changed"]
                result = json.loads(invoke([console, "--data-dir", root, "account", "list"]).stdout)
                assert len(result["accounts"]) == 7, "concurrent account update lost"
            finally:
                invoke([python, "-I", "-X", "utf8", script, "--probe", "installed",
                        "--action", "cleanup", "--root", root])
            print(json.dumps({"ok": True, "os": sys.platform,
                              "backend": {"win32": "windows-dpapi", "darwin": "macos-keychain"}.get(
                                  sys.platform, "linux-secretservice"),
                              "native_vault": True, "installed_and_standalone": True,
                              "profile_sessions_and_revisions": True, "large_record": True,
                              "concurrent_updates": 6, "secret_safe_output": True,
                              "synthetic_vault_entries_removed": True, "live_social": "not_tested"}))
            return 0
    except Exception as error:
        # Never copy a raw vault or subprocess exception into evidence logs.
        print(json.dumps({"ok": False, "os": sys.platform,
                          "error": type(error).__name__, "stage": stage, "native_vault": "failed"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
