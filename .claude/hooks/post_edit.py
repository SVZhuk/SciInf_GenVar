"""PostToolUse hook: check only the file that was just edited.

Dash rule (shared with scripts/check.py), then for Python files ruff format, ruff check --fix
(never removing unused imports, which may be used by the next edit) and pyright for app/ files.
Reads the hook payload on stdin; exit 2 sends stderr back to the agent.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]
NOTE = "Found em/en dash(es); reword with a colon, comma, period or parentheses."


def load_check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check", ROOT / "scripts" / "check.py")
    if spec is None or spec.loader is None:
        raise ImportError("scripts/check.py not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dash_hits(path: Path, rel: str) -> list[str]:
    check = load_check()
    if path.suffix not in check.DASH_SUFFIXES and path.name not in check.DASH_NAMES:
        return []
    text = path.read_text(encoding="utf-8", errors="ignore")
    return [
        f"{rel}:{no}: {line.strip()[:100]}"
        for no, line in enumerate(text.splitlines(), 1)
        if check.DASHES.search(line)
    ]


def run(args: list[str]) -> str:
    proc = subprocess.run(
        ["poetry", "run", *args], cwd=ROOT, capture_output=True, text=True, check=False
    )
    return "" if proc.returncode == 0 else (proc.stdout + proc.stderr).strip()


def main() -> int:
    payload = json.loads(sys.stdin.read() or "{}")
    raw = str(payload.get("tool_input", {}).get("file_path", ""))
    path = Path(raw).resolve() if raw else None
    if path is None or not path.is_file() or not path.is_relative_to(ROOT):
        return 0
    rel = path.relative_to(ROOT).as_posix()
    errors: list[str] = []
    hits = dash_hits(path, rel)
    if hits:
        errors.append("\n".join([*hits, NOTE]))
    if path.suffix == ".py":
        ruff = ["ruff", "check", "--fix", "--unfixable", "F401", "--force-exclude", "-q"]
        errors.append(run(["ruff", "format", "-q", "--force-exclude", rel]))
        errors.append(run([*ruff, "--output-format", "concise", rel]))
        if rel.startswith("app/"):
            errors.append(run(["pyright", rel]))
    message = "\n".join(error for error in errors if error)
    if not message:
        return 0
    sys.stderr.write(message + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
