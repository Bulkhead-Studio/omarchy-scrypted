#!/usr/bin/env python3
"""Executable repository invariants & negative-control self-tests for omarchy-scrypted.

Aligned with Bulkhead-Studio/agent-os v2: zero external gate bloat, deterministic checks
for docs/links, syntax & unused imports, privacy, QML UI safety, Python + QML tests,
and Omarchy manifest validation.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)")
REQUIRED_DOCS = ("README.md", "AGENTS.md", "CLAUDE.md", "DECISIONS.md", "SECURITY.md", "LICENSE", "assets/icon.svg")
FORBIDDEN_SHADOW_DIRS = frozenset({"docs", "specs", "notes"})
FORBIDDEN_TASK_DOCS = frozenset({"todo.md", "followups.md", "prd.md", "progress.md"})
AGENTS_MAX_LINES = 40
AGENTS_MAX_BYTES = 4096


def run_cmd(
    argv: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        cwd=str(cwd) if cwd else None,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def tracked_files(root: Path) -> list[str]:
    if (root / ".git").exists():
        res = run_cmd(["git", "-C", str(root), "ls-files", "-coz", "--exclude-standard"])
        if res.returncode == 0:
            return sorted(p for p in res.stdout.split("\0") if p)
    return sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.parts
    )


def check_syntax_and_imports(root: Path) -> tuple[str, str]:
    errors: list[str] = []
    counts = {"sh": 0, "py": 0, "json": 0}
    for rel in tracked_files(root):
        p = root / rel
        if not p.is_file() or p.is_symlink():
            continue
        if rel.endswith(".sh"):
            counts["sh"] += 1
            r = run_cmd(["bash", "-n", str(p)])
            if r.returncode != 0:
                errors.append(f"{rel}: {(r.stderr or r.stdout).strip()}")
        elif rel.endswith(".py"):
            counts["py"] += 1
            src = p.read_text(encoding="utf-8", errors="replace")
            try:
                tree = ast.parse(src, filename=rel)
            except SyntaxError as exc:
                errors.append(f"{rel}:{exc.lineno}: {exc.msg}")
                continue
            # Catch unused top-level imports even when ruff is absent.
            imported: dict[str, int] = {}
            used: set[str] = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        local = alias.asname or alias.name.split(".", 1)[0]
                        imported[local] = node.lineno
                elif isinstance(node, ast.ImportFrom):
                    if node.module == "__future__":
                        continue
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        local = alias.asname or alias.name
                        imported[local] = node.lineno
            for node in ast.walk(tree):
                if isinstance(node, ast.Name):
                    used.add(node.id)
                elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    used.add(node.value.id)
            for name, lineno in imported.items():
                if name not in used and not name.startswith("_"):
                    errors.append(f"{rel}:{lineno}: unused import '{name}'")
        elif rel.endswith(".json"):
            counts["json"] += 1
            try:
                json.loads(p.read_text(encoding="utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                errors.append(f"{rel}: {exc}")

    if not errors and shutil.which("ruff"):
        r = run_cmd(["ruff", "check", str(root)])
        if r.returncode != 0:
            errors.append((r.stdout or r.stderr).strip().splitlines()[0])

    if errors:
        return "fail", "; ".join(errors[:5])
    return "pass", f"syntax & imports ok ({counts['sh']} .sh, {counts['py']} .py, {counts['json']} .json)"


def check_docs(root: Path) -> tuple[str, str]:
    errors: list[str] = []
    for req in REQUIRED_DOCS:
        if not (root / req).is_file():
            errors.append(f"missing {req}")
    for child in root.iterdir():
        low = child.name.lower()
        if child.is_dir() and low in FORBIDDEN_SHADOW_DIRS:
            errors.append(f"forbidden shadow dir '{child.name}/'")
        if child.is_file() and low in FORBIDDEN_TASK_DOCS:
            errors.append(f"forbidden root task doc '{child.name}'")

    agents = root / "AGENTS.md"
    if agents.is_file():
        raw = agents.read_bytes()
        lines = raw.decode("utf-8", errors="replace").splitlines()
        if len(lines) > AGENTS_MAX_LINES:
            errors.append(f"AGENTS.md has {len(lines)} lines (> {AGENTS_MAX_LINES})")
        if len(raw) > AGENTS_MAX_BYTES:
            errors.append(f"AGENTS.md is {len(raw)} bytes (> {AGENTS_MAX_BYTES})")

    claude = root / "CLAUDE.md"
    if claude.is_file() and claude.read_text(encoding="utf-8").strip() != "@AGENTS.md":
        errors.append("CLAUDE.md must contain exact '@AGENTS.md'")

    readme = root / "README.md"
    if readme.is_file():
        rtext = readme.read_text(encoding="utf-8")
        if "assets/omarchy-scrypted-banner.svg" not in rtext:
            errors.append("README.md missing hero banner SVG")
        if rtext.count("img.shields.io/badge/") < 3:
            errors.append("README.md missing badge strip")

    md_count = 0
    for rel in tracked_files(root):
        if not rel.endswith(".md"):
            continue
        md = root / rel
        if not md.is_file():
            continue
        md_count += 1
        text = md.read_text(encoding="utf-8", errors="replace")
        for m in LINK_RE.finditer(text):
            target = m.group(1)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if not (md.parent / target).resolve().exists():
                errors.append(f"{rel}: broken link -> {target}")

    if errors:
        return "fail", "; ".join(errors[:5])
    return "pass", f"docs ok ({md_count} .md, AGENTS.md <= {AGENTS_MAX_LINES}L, links valid)"


def check_private(root: Path) -> tuple[str, str]:
    gate = root / "scripts" / "check-private.sh"
    if not gate.is_file():
        return "fail", "missing scripts/check-private.sh"
    r = run_cmd(["bash", str(gate), "--root", str(root)])
    if r.returncode != 0:
        return "fail", (r.stdout + "\n" + r.stderr).strip()
    return "pass", r.stdout.strip()


def check_ui_safety(root: Path) -> tuple[str, str]:
    qml_files = [
        root / rel
        for rel in tracked_files(root)
        if rel.endswith(".qml") and not rel.startswith("tests/")
    ]
    errors: list[str] = []
    for qml in qml_files:
        text = qml.read_text(encoding="utf-8", errors="replace")
        if "Text {" in text and "component PlainText: Text {" not in text and "textFormat: Text.PlainText" not in text:
            errors.append(f"{qml.name}: raw Text without Text.PlainText")
        if "Text.RichText" in text or "Text.StyledText" in text:
            errors.append(f"{qml.name}: forbidden rich text format")
        if qml.name == "BarWidget.qml" and re.search(r"\bid:\s*state\b", text):
            errors.append(f"{qml.name}: id 'state' collides with Item.state")
        if re.search(r"(?:scryptedOut|snapshotOut|pipOut)\.text\s*=", text):
            errors.append(f"{qml.name}: mutating read-only StdioCollector.text")
    if errors:
        return "fail", "; ".join(errors)
    return "pass", f"ui safety ok ({len(qml_files)} .qml)"


def check_controller(root: Path) -> tuple[str, str]:
    if not (root / "tests" / "test_scrypted.py").is_file():
        return "fail", "missing tests/test_scrypted.py"
    result = run_cmd([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=root)
    if result.returncode or "Ran 0 tests" in result.stderr or "skipped=" in result.stderr:
        return "fail", result.stderr.strip()
    return "pass", "python unit tests passed"


def check_qml_tests(root: Path) -> tuple[str, str]:
    runner = Path("/usr/lib/qt6/bin/qmltestrunner")
    if not runner.is_file():
        return "pass", "qmltestrunner unavailable (skipped outside Qt6 host)"
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    result = run_cmd([str(runner), "-input", "tests"], cwd=root, env=env)
    if result.returncode != 0 or re.search(r"\b0 passed\b", result.stdout):
        return "fail", (result.stdout + "\n" + result.stderr).strip()
    return "pass", "qmltestrunner passed"


def check_manifest(root: Path) -> tuple[str, str]:
    if not shutil.which("omarchy"):
        return "pass", "omarchy CLI unavailable (skipped outside Omarchy host)"
    result = run_cmd(["omarchy", "plugin", "validate", str(root)])
    if result.returncode != 0:
        return "fail", (result.stdout + "\n" + result.stderr).strip()
    return "pass", "omarchy plugin validate ok"


def selftest_controls(root: Path) -> tuple[str, str]:
    errors: list[str] = []
    priv = root / "scripts" / "check-private.sh"
    if priv.is_file():
        r = run_cmd(["bash", str(priv), "--self-test"])
        if r.returncode != 0:
            errors.append(f"check-private.sh --self-test failed: {(r.stderr or r.stdout).strip()}")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        (p / "bad.py").write_text("import os\nprint(1)\n", encoding="utf-8")
        if check_syntax_and_imports(p)[0] != "fail":
            errors.append("check_syntax_and_imports missed unused import")
        (p / "bad.py").unlink()
        (p / "broken.py").write_text("def broken(:\n    pass\n", encoding="utf-8")
        if check_syntax_and_imports(p)[0] != "fail":
            errors.append("check_syntax_and_imports missed syntax error")
        if check_controller(p)[0] != "fail":
            errors.append("check_controller passed without tests")
        if check_docs(p)[0] != "fail":
            errors.append("check_docs passed on empty dir")
        (p / "Bad.qml").write_text("Text { text: unsafe }\n", encoding="utf-8")
        if check_ui_safety(p)[0] != "fail":
            errors.append("check_ui_safety missed raw Text without PlainText")
        (p / "Bad.qml").unlink()
        (p / "BarWidget.qml").write_text("ScryptedState { id: state }\n", encoding="utf-8")
        if check_ui_safety(p)[0] != "fail":
            errors.append("check_ui_safety missed id: state collision")
    if errors:
        return "fail", "; ".join(errors)
    return "pass", "self-tests ok (private, syntax/imports, docs, ui-safety, controller)"


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify omarchy-scrypted executable invariants.")
    ap.add_argument("--root", default="", help="Repository root")
    ap.add_argument("--json", action="store_true", help="Emit JSON scorecard")
    ap.add_argument("--self-test", action="store_true", help="Run negative-control self-tests")
    ap.add_argument("--scope", action="append", default=[], help="Comma-separated/repeatable check IDs")
    args = ap.parse_args()

    root = Path(args.root).resolve() if args.root else Path(__file__).resolve().parent.parent
    suite: list[tuple[str, Callable[[Path], tuple[str, str]]]] = [
        ("syntax-imports", check_syntax_and_imports),
        ("docs", check_docs),
        ("private", check_private),
        ("ui-safety", check_ui_safety),
        ("controller", check_controller),
        ("qml-tests", check_qml_tests),
        ("manifest", check_manifest),
    ]
    if args.self_test:
        suite.append(("self-test:controls", selftest_controls))

    if args.scope:
        requested = [tok.strip() for raw in args.scope for tok in raw.split(",") if tok.strip()]
        if not requested:
            ap.error("--scope requires at least one non-empty check ID")
        available = {cid for cid, _ in suite}
        unknown = sorted(set(requested) - available)
        if unknown:
            ap.error(f"unknown --scope check ID(s): {', '.join(unknown)}")
        wanted = set(requested)
        suite = [item for item in suite if item[0] in wanted]

    results: list[dict[str, Any]] = []
    failed = False
    for cid, fn in suite:
        t0 = time.monotonic()
        status, detail = fn(root)
        if status == "fail":
            failed = True
        results.append(
            {
                "id": cid,
                "status": status,
                "duration_ms": int((time.monotonic() - t0) * 1000),
                "detail": detail,
            }
        )

    if args.json:
        print(json.dumps({"ok": not failed, "root": str(root), "checks": results}, indent=2))
    else:
        for r in results:
            print(f"[{r['status'].upper()}] {r['id']} ({r['duration_ms']}ms): {r['detail']}")
        if failed:
            print("check-invariants: FAILED", file=sys.stderr)
        else:
            print(f"check-invariants: OK ({len(results)} checks)")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
