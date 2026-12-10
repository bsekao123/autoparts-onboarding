#!/usr/bin/env python3
"""Inject the 5 most recent operational lessons from .agents/lessons/*.md."""

from pathlib import Path
import sys

sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    lessons_dir = repo_root / ".agents" / "lessons"
    if not lessons_dir.is_dir():
        print("[lessons] No .agents/lessons directory found.")
        return 0

    lesson_files = sorted(
        (p for p in lessons_dir.glob("*.md") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )[:5]

    if not lesson_files:
        print("[lessons] No lesson files found.")
        return 0

    print("=== Recent Engineering Lessons (Top 5) ===")
    for path in lesson_files:
        content = path.read_text(encoding="utf-8-sig").lstrip("\ufeff").strip()
        print(f"\n--- {path.name} ---")
        if content:
            print(content)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
