"""Repeatable offline CLI/SDK login and fresh-process recovery, without a real vault.

Run with a test interpreter from any cwd. --installed exercises the wheel's package.
Only this runner injects offline HTTP and a synthetic backend; product has no bypass flag.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from unittest.mock import patch
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def modules(installed):
    if installed:
        import xiaoheihe_tools.xhh_sdk.accounts
        import xiaoheihe_tools.xhh_sdk.qr_display
        import xiaoheihe_tools.xhh_sdk.cli
        for name, module in list(sys.modules.items()):
            if name.startswith("xiaoheihe_tools.xhh_sdk"):
                sys.modules[name.replace("xiaoheihe_tools.", "", 1)] = module
        from xiaoheihe_tools import xhh
    else:
        sys.path.insert(0, str(ROOT / "scripts"))
        import xhh
    sys.path.insert(0, str(ROOT / "tests"))
    from test_web_auth import offline, context, responses, UID, PKEY
    from test_web_context import synthetic_store
    from xhh_sdk import accounts, WebAuthSession, WebAuthContext, XhhClient, XhhConfig
    return xhh, accounts, offline, context, responses, UID, PKEY, synthetic_store, WebAuthSession, WebAuthContext, XhhClient, XhhConfig


def child(args):
    (xhh, accounts, offline, context, responses, uid, pkey, synthetic_store,
     WebAuthSession, WebAuthContext, XhhClient, XhhConfig) = modules(args.installed)
    root = Path(args.root)
    data = root / "synthetic-state"
    def forbid(event, arguments):
        if event in {"socket.connect", "socket.getaddrinfo", "subprocess.Popen"}:
            raise AssertionError("real network and helper processes forbidden")
    sys.addaudithook(forbid)
    with synthetic_store(data) as store, patch("webbrowser.open", side_effect=AssertionError("browser forbidden")):
        if args.phase in {"cli-login", "sdk-login"}:
            if args.phase == "cli-login":
                store.add("Synthetic", identity=uid)
                store.save_login("Synthetic", pkey="synthetic-app-session-only", identity=uid,
                    expected_revision=store.get("Synthetic").revision, protocol_mode="app")
                store.set_risk_token("Synthetic", "synthetic-app-risk-only")
            private = root / "private-context.json"
            private.write_text(json.dumps(context().to_dict()))
            private.chmod(0o600)
            with offline() as handler:
                if args.phase == "cli-login":
                    output = io.StringIO()
                    error = io.StringIO()
                    command = ["--data-dir", str(data), "account", "login", "Synthetic",
                               "--method", "web-qr", "--web-context", str(private), "--confirm"]
                    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                        if args.installed:
                            code = xhh.main(command)
                        else:
                            with patch.object(sys, "argv", [str(ROOT / "scripts/xhh.py"), *command]):
                                try:
                                    runpy.run_path(str(ROOT / "scripts/xhh.py"), run_name="__main__")
                                except SystemExit as exit:
                                    code = exit.code
                    assert code == 0, output.getvalue()
                    assert json.loads(output.getvalue())["candidate_persisted"]
                    image = Path(error.getvalue().split("QR image: ")[1].splitlines()[0])
                    assert not image.exists() and not image.parent.exists()
                    for secret in (pkey, context().risk_token, "synthetic-challenge-only"):
                        assert secret not in output.getvalue() + error.getvalue()
                else:
                    current = store.get("Synthetic")
                    session = WebAuthSession(WebAuthContext(current.session_contexts["web"]))
                    result = session.login(expected_identity=current.identity)
                    session.check_active()
                    store.save_login("Synthetic", pkey=result.pkey, identity=result.identity,
                        expected_revision=current.revision, protocol_mode="web", web_context=result.context,
                        observation=accounts.VerifiedLoginObservation(uid, "web", "web-qr"))
                assert len(handler.calls) == 6
        else:
            config = store.get_config("Synthetic", protocol="web")
            assert config.web_context == context() and config.pkey == pkey
            assert config.risk_token == context().risk_token
            app = store.get_config("Synthetic", protocol="app")
            assert app.pkey == "synthetic-app-session-only" and app.risk_token == "synthetic-app-risk-only"
            assert store.get("Synthetic").risk_token == "synthetic-app-risk-only"
            saved = root / "private-sdk-config.json"
            config.save(saved)
            config = XhhConfig.from_file(saved)
            with offline([responses()[4]]) as handler:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), handler)
                with patch.object(urllib.request, "urlopen", side_effect=opener.open):
                    assert XhhClient(config).account_info()["profile"]["heybox_id"] == uid
                assert len(handler.calls) == 1
                request = handler.calls[0]
                assert context().public.device_id in request.full_url
                assert "_rnd=" not in request.full_url
                assert context().risk_token in request.get_header("Cookie")
                assert "synthetic-app-risk-only" not in request.get_header("Cookie")
        assert not (root / "unused-default-state").exists()
    print(json.dumps({"ok": True, "phase": args.phase, "installed": args.installed,
                      "real_authentication": False, "native_vault": False, "real_account_access": False}))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--installed", action="store_true")
    parser.add_argument("--phase", choices=["cli-login", "sdk-login", "restore"])
    parser.add_argument("--root")
    args = parser.parse_args()
    if args.phase:
        child(args)
        return
    with tempfile.TemporaryDirectory(prefix="xhh-web-qr-offline-") as folder:
        root = Path(folder)
        environment = {k: v for k, v in os.environ.items() if not k.startswith("XHH_") and k != "PYTHONPATH"}
        environment.update(XHH_DATA_DIR=str(root / "unused-default-state"),
                           PYTHONDONTWRITEBYTECODE="1", TEMP=folder, TMP=folder)
        reports = []
        for phase in ("cli-login", "restore", "sdk-login", "restore"):
            command = [sys.executable, "-I", "-B", "-X", "utf8"]
            if not args.installed:
                command.append("-S")
            command += [str(Path(__file__).resolve()), "--phase", phase, "--root", folder]
            if args.installed:
                command.append("--installed")
            result = subprocess.run(command, cwd=folder, env=environment, capture_output=True,
                                    text=True, encoding="utf-8", timeout=60)
            assert result.returncode == 0, result.stdout + result.stderr
            reports.append(json.loads(result.stdout))
        assert not (root / "unused-default-state").exists()
        print(json.dumps({"ok": True, "new_process_phases": reports, "outside_cwd": True,
                          "zero_install_site_disabled": not args.installed}))


if __name__ == "__main__":
    main()
