#!/usr/bin/env python3
"""Validate Agent Skills spec compliance for every folder under skills/."""

from __future__ import annotations

import re
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def parse_frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---\n"):
        raise ValueError("Missing starting YAML frontmatter '---'")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise ValueError("Missing closing YAML frontmatter '---'")
    fields: dict[str, str] = {}
    for line in text[4:end].splitlines():
        if not line.strip() or line.startswith((" ", "\t", "#")):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            fields[key.strip()] = val.strip().strip('"').strip("'")
    return fields


def validate_skill_dir(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"{skill_dir.name}: missing SKILL.md"]

    text = skill_md.read_text(encoding="utf-8")
    try:
        fm = parse_frontmatter(text)
    except ValueError as exc:
        return [f"{skill_dir.name}: {exc}"]

    name = fm.get("name", "")
    desc = fm.get("description", "")
    compat = fm.get("compatibility", "")

    if not name:
        errors.append(f"{skill_dir.name}: missing 'name' field")
    elif len(name) > 64 or not NAME_RE.match(name):
        errors.append(f"{skill_dir.name}: invalid name '{name}'")
    elif name != skill_dir.name:
        errors.append(f"{skill_dir.name}: frontmatter name '{name}' != directory name")

    if not desc:
        errors.append(f"{skill_dir.name}: missing 'description' field")
    elif len(desc) > 1024:
        errors.append(f"{skill_dir.name}: description exceeds 1024 chars ({len(desc)})")

    if compat and len(compat) > 500:
        errors.append(f"{skill_dir.name}: compatibility exceeds 500 chars ({len(compat)})")

    return errors


def main() -> int:
    root = Path(__file__).resolve().parent
    skill_dirs = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    if not skill_dirs:
        print("No skill directories found.", file=sys.stderr)
        return 1

    all_errors: list[str] = []
    for d in skill_dirs:
        errs = validate_skill_dir(d)
        if errs:
            all_errors.extend(errs)
        else:
            print(f"OK: {d.name}")

    if all_errors:
        for err in all_errors:
            print(f"FAIL: {err}", file=sys.stderr)
        return 1
    print(f"Validated {len(skill_dirs)} skill(s) successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
