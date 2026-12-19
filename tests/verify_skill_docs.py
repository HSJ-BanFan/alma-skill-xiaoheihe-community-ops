from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

FENCE = re.compile(r"```.*?```", re.S)
INLINE_CODE = re.compile(r"`[^`\n]*`")
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)")
CODE_PATH = re.compile(r"`((?:scripts|tests)/[A-Za-z0-9_./-]+\.py)(?::[^`]*)?`")
FORBIDDEN_PATTERNS = (
    ("local_windows_path", re.compile(r"[A-Za-z]:[/\\](?:Users|02_Dev|Workbenches)[/\\]")),
    ("local_posix_home", re.compile(r"(?:^|[\s(`\"'])/(?:Users|home)/[A-Za-z0-9._-]+/")),
    ("stale_repo_name", re.compile(r"alma-meme")),
    ("removed_env_var", re.compile(r"\bXHH_RUN_SCOPE\b")),
    ("removed_java_signer_port", re.compile(r"(?:localhost|127\.0\.0\.1):8899|\b8899\b")),
    ("removed_app_session_reader", re.compile(r"App\s*会话(?:直接)?读取原生正文")),
    ("stale_task_prohibition", re.compile(
        r"(?:^|[。]\s*)根\s+`?AGENTS\.md`?\s*因常设禁令仍缺失", re.M)),
)


def markdown_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.md")
                  if ".git" not in path.relative_to(root).parts and ".audit" not in path.relative_to(root).parts)


def visible_text(text: str) -> str:
    return INLINE_CODE.sub("", FENCE.sub("", text))


def local_link_targets(text: str) -> list[str]:
    targets = []
    for raw in LINK.findall(visible_text(text)):
        parts = urlsplit(raw)
        if parts.scheme or raw.startswith(("#", "//", "<")):
            continue
        target = unquote(raw.split("#", 1)[0])
        if target:
            targets.append(target)
    return targets


def code_path_targets(text: str) -> list[str]:
    targets = []
    for match in CODE_PATH.findall(FENCE.sub("", text)):
        if "*" not in match:
            targets.append(match)
    return targets


def frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    values = {}
    for line in text[3:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            values[key.strip()] = value.strip()
    return values


def check(root: Path) -> dict:
    root = root.resolve()
    broken = []
    forbidden_matches = []
    missing_code_paths = []
    has_repo_code = (root / "scripts").is_dir() or (root / "tests").is_dir()
    for document in markdown_files(root):
        rel = document.relative_to(root).as_posix()
        text = document.read_text(encoding="utf-8")
        for target in local_link_targets(text):
            resolved = (document.parent / target).resolve()
            if not resolved.exists():
                broken.append({"file": rel, "target": target})
        for name, pattern in FORBIDDEN_PATTERNS:
            match = pattern.search(text)
            if match:
                forbidden_matches.append({"file": rel, "rule": name, "match": match.group(0).strip()})
        if has_repo_code:
            for target in code_path_targets(text):
                if not (root / target).is_file():
                    missing_code_paths.append({"file": rel, "target": target})
    skill = root / "SKILL.md"
    metadata = frontmatter(skill) if skill.is_file() else {}
    missing_frontmatter = [name for name in ("name", "description") if not metadata.get(name)]
    linked_from_skill = set()
    if skill.is_file():
        linked_from_skill = {unquote(target) for target in
                             local_link_targets(skill.read_text(encoding="utf-8"))}
    references = sorted((root / "references").glob("*.md")) if (root / "references").is_dir() else []
    unlinked_references = [path.relative_to(root).as_posix() for path in references
                           if path.relative_to(root).as_posix() not in linked_from_skill]
    return {"documents": len(markdown_files(root)), "broken_links": broken,
            "missing_frontmatter": missing_frontmatter,
            "unlinked_references": unlinked_references,
            "forbidden_matches": forbidden_matches,
            "missing_code_paths": missing_code_paths,
            "ok": (not broken and not missing_frontmatter and not unlinked_references
                   and not forbidden_matches and not missing_code_paths)}


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = Path(argv[0]) if argv else Path(__file__).resolve().parents[1]
    report = check(root)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
