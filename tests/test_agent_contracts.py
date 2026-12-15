"""Executable contract and static regression tests replacing prose checklists."""
from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("XHH_TEST_SKILL_ROOT") or Path(__file__).resolve().parents[1])
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_commands
import creator_analytics
import interaction_history
import operations
import xhh
from xhh_sdk.config import XhhConfig
from xhh_sdk.exceptions import XhhConfigError


def _clean_env(data_dir: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("XHH_") and key != "PYTHONPATH"}
    env["XHH_DATA_DIR"] = str(data_dir)
    return env


def _is_sqlite_connect_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Attribute) and func.attr == "connect":
        if isinstance(func.value, ast.Name) and func.value.id == "sqlite3":
            return True
    return False


def _unclosed_sqlite_with_violations(directory: Path) -> list[str]:
    violations = []
    for py_file in sorted(directory.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.With):
                for item in node.items:
                    if _is_sqlite_connect_call(item.context_expr):
                        violations.append(f"{py_file.relative_to(ROOT).as_posix()}:{node.lineno}")
    return violations


class AgentContractTests(unittest.TestCase):
    def test_offline_commands_make_zero_state_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            isolated_data = temp / "must-not-exist"
            text_spec = temp / "text.json"
            text_spec.write_text(
                json.dumps({"content": "line1\nline2", "content_format": "text", "original": False}),
                encoding="utf-8")
            html_spec = temp / "html.json"
            html_spec.write_text(
                json.dumps({"content": "<p>ok</p>", "post_format": "article",
                            "content_format": "html", "original": False}),
                encoding="utf-8")
            compose_spec = temp / "compose.json"
            compose_spec.write_text(
                json.dumps({"kind": "post", "content": [{"type": "text", "text": "hello"}]}),
                encoding="utf-8")

            env = _clean_env(isolated_data)
            entry = str(ROOT / "scripts/xhh.py")
            invocations = [
                ["--help"],
                ["--protocol", "web", "doctor", "--offline"],
                ["describe"],
                ["describe", "--command", "compose"],
                ["emojis", "list", "--limit", "2", "--offset", "0"],
                ["emojis", "search", "无奈", "--usage", "reply", "--limit", "2"],
                ["--data-dir", str(isolated_data), "preview-post", str(text_spec)],
                ["--data-dir", str(isolated_data), "preview-post", str(html_spec)],
                ["--data-dir", str(isolated_data), "compose", str(compose_spec), "--dry-run"],
            ]
            for argv in invocations:
                result = subprocess.run(
                    [sys.executable, "-I", "-B", "-S", "-X", "utf8", entry, *argv],
                    cwd=temp, env=env, capture_output=True, text=True,
                    encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, (argv, result.stdout, result.stderr))
            self.assertFalse(isolated_data.exists(), "offline commands must not create data dir")

    def test_web_only_protocol_enforced(self):
        parser = xhh.parser()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as ctx:
            parser.parse_args(["--protocol", "app", "hot"])
        self.assertNotEqual(ctx.exception.code, 0)
        with self.assertRaises(XhhConfigError):
            XhhConfig(protocol_mode="app", pkey="k", heybox_id="1").validate()

    def test_describe_commands_match_parser_and_schemas_valid(self):
        from jsonschema import Draft202012Validator

        definitions = agent_commands.command_definitions()
        self.assertTrue(definitions)
        root = xhh.parser()
        global_dests = {"account", "config", "env", "protocol", "data_dir"}
        for item in definitions:
            Draft202012Validator.check_schema(item["input_schema"])
            Draft202012Validator.check_schema(item["output_schema"])
            for dest, meta in item["parameters"].items():
                if meta["global"]:
                    self.assertIn(dest, global_dests)
            current = root
            for token in item["argv"]:
                sub = next((a for a in current._actions if hasattr(a, "choices") and isinstance(a.choices, dict)), None)
                self.assertIsNotNone(sub, item["name"])
                assert sub is not None and isinstance(sub.choices, dict)
                self.assertIn(token, sub.choices, item["name"])
                current = sub.choices[token]
            # Every non-help parser flag on the command must appear in describe parameters & schema.
            parser_dests = {
                action.dest for action in current._actions
                if action.dest not in ("help", "handler", "command", "subcommand")
                and not action.dest.startswith("_")
            }
            schema_props = set(item["input_schema"].get("properties", {}))
            missing = parser_dests - set(item["parameters"])
            self.assertEqual(missing, set(), (item["name"], "missing from describe parameters:", missing))
            missing_schema = parser_dests - schema_props
            self.assertEqual(missing_schema, set(), (item["name"], "missing from input_schema:", missing_schema))

    def test_interaction_sqlite_pragmas_and_metadata_only_schema(self):
        forbidden_columns = {
            "text", "body", "content", "html", "image", "images", "media",
            "media_url", "raw_json", "raw_payload", "payload", "draft_text",
        }
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "operations.sqlite3"
            with interaction_history.database(db_path, write=True) as conn:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
                self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0].lower(), "wal")
                self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
                self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)
                self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
                tables = [row[0] for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'interaction_%'").fetchall()]
                self.assertTrue(tables)
                for table in tables:
                    cols = {row[1].lower() for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                    self.assertEqual(cols & forbidden_columns, set(), (table, cols & forbidden_columns))

    def test_readonly_store_inspection_makes_zero_writes_and_releases_handles(self):
        import sqlite3

        # 1. Missing data dir: read-only Journal.read must create zero files or directories.
        with tempfile.TemporaryDirectory() as temporary:
            missing_dir = Path(temporary) / "never-created"
            journal = operations.Journal(missing_dir)
            self.assertIsNone(journal.read("12345", "op-missing"))
            self.assertFalse(missing_dir.exists())

        # 2. Active WAL writer with an uncheckpointed committed frame:
        #    Journal.read must observe the uncheckpointed row, avoid mutating the main DB bytes,
        #    and release handles cleanly on both normal and error paths (Windows WinError 32 guard).
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary) / "wal-data"
            data_dir.mkdir()
            journal = operations.Journal(data_dir)
            # Initialize schema once, then hold an active WAL writer open with an uncheckpointed commit.
            with journal.connect() as init_conn:
                init_conn.execute("PRAGMA wal_autocheckpoint=0")
            writer = sqlite3.connect(journal.path, timeout=10)
            try:
                writer.execute("PRAGMA wal_autocheckpoint=0")
                writer.execute(
                    "INSERT INTO operations VALUES (?, ?, ?, ?, 'uncertain', NULL, 1.0)",
                    ("12345", "op-wal", "hash-wal", "reply"),
                )
                writer.commit()
                wal_path = Path(str(journal.path) + "-wal")
                self.assertTrue(wal_path.is_file() and wal_path.stat().st_size > 0,
                                "expected active uncheckpointed WAL file")
                before_db_bytes = journal.path.read_bytes()
                before_wal_bytes = wal_path.read_bytes()

                record = journal.read("12345", "op-wal")
                self.assertIsNotNone(record)
                assert record is not None
                self.assertEqual(record["status"], "uncertain")
                self.assertEqual(journal.path.read_bytes(), before_db_bytes)
                self.assertEqual(wal_path.read_bytes(), before_wal_bytes)

                # Verify error-path handle cleanup inside interaction_history.database().
                with self.assertRaises(RuntimeError):
                    with interaction_history.database(journal.path, write=False) as conn:
                        conn.execute("SELECT 1").fetchone()
                        raise RuntimeError("simulated reader failure")
            finally:
                writer.close()
        # Reaching here without PermissionError / WinError 32 confirms all SQLite handles closed.

    def test_scripts_do_not_use_unclosed_sqlite_with_context(self):
        # Python's `with sqlite3.connect(...)` commits/rolls back but does NOT close the connection,
        # leaking file handles on Windows (WinError 32). Require closing() or explicit close().
        violations = _unclosed_sqlite_with_violations(SCRIPTS)
        self.assertEqual(violations, [], f"Unclosed `with sqlite3.connect(...)` leaks handles on Windows: {violations}")

    def test_tests_do_not_use_unclosed_sqlite_with_context(self):
        # Apply the same Windows handle-closure contract to tests/ and verification helpers.
        violations = _unclosed_sqlite_with_violations(ROOT / "tests")
        self.assertEqual(violations, [], f"Unclosed `with sqlite3.connect(...)` leaks handles on Windows: {violations}")

    def test_tests_do_not_create_tempdirs_inside_repo_root(self):
        violations = []
        tests_dir = ROOT / "tests"
        for py_file in sorted(tests_dir.rglob("*.py")):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    is_tempdir = (
                        (isinstance(func, ast.Attribute) and func.attr == "TemporaryDirectory")
                        or (isinstance(func, ast.Name) and func.id == "TemporaryDirectory")
                    )
                    if is_tempdir:
                        for kw in node.keywords:
                            if kw.arg == "dir" and isinstance(kw.value, ast.Name) and kw.value.id == "ROOT":
                                violations.append(f"{py_file.relative_to(ROOT).as_posix()}:{node.lineno}")
        self.assertEqual(violations, [], f"Tests must not create temp directories under repo ROOT: {violations}")

    def test_creator_analytics_missing_counters_never_coerce_to_zero(self):
        for bad in (None, "", "-", "--", True, False, float("nan"), float("inf")):
            self.assertIsNone(creator_analytics.number(bad), repr(bad))
        self.assertEqual(creator_analytics.number(0), 0)
        self.assertEqual(creator_analytics.number("0"), 0)

    def test_reply_and_quick_draft_cli_safety_guards(self):
        parser = xhh.parser()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["reply", "1", "2", "3", "--text-file", "x.txt",
                               "--image-file", "a.png", "--operation-id", "op1", "--confirm"])
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(["quick-draft", "--title", "t", "--text", "x", "--public", "--dry-run"])


if __name__ == "__main__":
    unittest.main()
