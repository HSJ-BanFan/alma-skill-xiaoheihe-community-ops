from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(os.environ.get("XHH_TEST_SKILL_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0, str(ROOT / "tests"))

import verify_skill_docs


class SkillDocsTest(unittest.TestCase):
    def test_packaged_tree_has_resolvable_links_and_frontmatter(self):
        report = verify_skill_docs.check(ROOT)
        self.assertEqual(report["broken_links"], [])
        self.assertEqual(report["missing_frontmatter"], [])
        self.assertEqual(report["unlinked_references"], [])
        self.assertEqual(report["forbidden_matches"], [])
        self.assertEqual(report["missing_code_paths"], [])
        self.assertGreater(report["documents"], 5)

    def test_forbidden_literals_and_missing_code_paths_fail_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "scripts").mkdir()
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "Leak C:/Users/alice, /home/bob/work, alma-meme, XHH_RUN_SCOPE, localhost:8899, "
                "and nonexistent `scripts/does_not_exist.py`.\n",
                encoding="utf-8")
            report = verify_skill_docs.check(root)
            self.assertFalse(report["ok"])
            rules = {item["rule"] for item in report["forbidden_matches"]}
            self.assertTrue({"local_windows_path", "local_posix_home", "stale_repo_name",
                             "removed_env_var", "removed_java_signer_port"}.issubset(rules),
                            report["forbidden_matches"])
            self.assertIn({"file": "SKILL.md", "target": "scripts/does_not_exist.py"},
                          report["missing_code_paths"])

    def test_historical_task_prohibition_is_not_a_live_repository_rule(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "根 AGENTS.md 因常设禁令仍缺失。\n", encoding="utf-8")
            report = verify_skill_docs.check(root)
            self.assertFalse(report["ok"])
            self.assertIn("stale_task_prohibition",
                          {item["rule"] for item in report["forbidden_matches"]})
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "历史任务曾包含常设禁令；当前范围以本次授权为准。\n", encoding="utf-8")
            self.assertTrue(verify_skill_docs.check(root)["ok"])

    def test_removed_app_session_reader_claim_is_forbidden(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "Web 会话直接读取网站正文，App 会话读取原生正文。\n", encoding="utf-8")
            report = verify_skill_docs.check(root)
            self.assertFalse(report["ok"])
            self.assertIn("removed_app_session_reader",
                          {item["rule"] for item in report["forbidden_matches"]})
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "旧 App 会话字段被忽略，正文由 Web 或公开 HTML reader 提供。\n",
                encoding="utf-8")
            self.assertTrue(verify_skill_docs.check(root)["ok"])

    def test_deleting_a_referenced_file_breaks_the_check(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "references").mkdir()
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "[rules](references/rules.md)\n", encoding="utf-8")
            target = root / "references/rules.md"
            target.write_text("# rules\n", encoding="utf-8")
            self.assertTrue(verify_skill_docs.check(root)["ok"])
            target.unlink()
            report = verify_skill_docs.check(root)
            self.assertFalse(report["ok"])
            self.assertIn({"file": "SKILL.md", "target": "references/rules.md"},
                          report["broken_links"])

    def test_pseudo_links_in_code_are_ignored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "```markdown\n[missing](missing.md)\n```\n\nInline `[gone](gone.md)` too.\n",
                encoding="utf-8")
            report = verify_skill_docs.check(root)
            self.assertTrue(report["ok"], report)

    def test_parent_audit_directory_does_not_hide_packaged_documents(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / ".audit" / "copied-skill"
            root.mkdir(parents=True)
            (root / "SKILL.md").write_text(
                "---\nname: fixture\ndescription: fixture skill\n---\n"
                "[guide](guide.md)\n", encoding="utf-8")
            (root / "guide.md").write_text("# guide\n", encoding="utf-8")
            (root / ".audit").mkdir()
            (root / ".audit/private-notes.md").write_text("[missing](missing.md)\n", encoding="utf-8")
            report = verify_skill_docs.check(root)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["documents"], 2)


if __name__ == "__main__":
    unittest.main()
