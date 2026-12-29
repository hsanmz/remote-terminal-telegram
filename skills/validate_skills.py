#!/usr/bin/env python3
"""Validate Agent Skills spec compliance & packaging hygiene under skills/.

Checks performed for every skill directory:
- Required SKILL.md exists and is valid UTF-8.
- Valid YAML frontmatter block (supports LF and CRLF, rejects duplicate keys).
- Required fields: `name`, `description`.
- Naming rules: lowercase alphanumeric + single hyphens, <= 64 chars, matches folder.
- Length limits: description <= 1024 chars, compatibility <= 500 chars.
- Optional `metadata` block validates as string-to-string mapping.
- All relative Markdown links resolve to existing files inside the skill directory
  (no broken links, no path traversal outside the package root).
- Referenced scripts/*.py exist and compile cleanly with zero syntax errors.
- No forbidden stray files (.env, state.json, *.log, *.pyc, __pycache__, backups/).

Usage:
    python3 skills/validate_skills.py
    python3 skills/validate_skills.py --dir path/to/skills
"""

from __future__ import annotations

import argparse
import py_compile
import re
import sys
import tempfile
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#?\s]+)(?:[?#][^)]*)?\)")
SCRIPT_REF_RE = re.compile(r"(?<![A-Za-z0-9_/-])(scripts/[A-Za-z0-9_.-]+\.py)\b")
FORBIDDEN_NAMES = {".env", "state.json"}
FORBIDDEN_DIRS = {"__pycache__", "backups", ".pytest_cache", ".venv", "venv"}
FORBIDDEN_SUFFIXES = (".pyc", ".log", ".key", ".pem")
STANDARD_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}


def _unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val


def parse_frontmatter(text: str) -> tuple[dict[str, str], dict[str, str], str]:
    """Parse top-level YAML frontmatter scalars + string metadata map + markdown body."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.startswith("---\n"):
        raise ValueError("Missing starting YAML frontmatter '---'")
    end = normalized.find("\n---\n", 4)
    if end == -1 and normalized.endswith("\n---"):
        end = len(normalized) - 4
        body = ""
    elif end == -1:
        raise ValueError("Missing closing YAML frontmatter '---'")
    else:
        body = normalized[end + 5 :]

    fm_lines = normalized[4:end].splitlines()
    fields: dict[str, str] = {}
    metadata: dict[str, str] = {}
    in_metadata = False

    for lineno, line in enumerate(fm_lines, start=2):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if line.startswith((" ", "\t")):
            if not in_metadata:
                raise ValueError(f"Line {lineno}: unexpected indented line outside 'metadata:' block")
            if ":" not in stripped:
                raise ValueError(f"Line {lineno}: invalid metadata entry '{stripped}'")
            mk, mv = stripped.split(":", 1)
            mk = mk.strip()
            mv_raw = mv.strip()
            if not mk or not mv_raw:
                raise ValueError(f"Line {lineno}: metadata entry must have non-empty string key and value")
            if mv_raw.startswith(("[", "{")) or mv_raw in ("|", ">"):
                raise ValueError(f"Line {lineno}: metadata value for '{mk}' must be a scalar string")
            if mv_raw.lower() in ("true", "false", "null", "~") or re.fullmatch(r"-?\d+(?:\.\d+)?", mv_raw):
                raise ValueError(f"Line {lineno}: metadata value for '{mk}' must be quoted as a string")
            if mk in metadata:
                raise ValueError(f"Line {lineno}: duplicate metadata key '{mk}'")
            metadata[mk] = _unquote(mv_raw)
            continue

        in_metadata = False
        if ":" not in line:
            raise ValueError(f"Line {lineno}: invalid frontmatter line '{stripped}'")
        key, val = line.split(":", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Line {lineno}: empty frontmatter key")
        if key in fields:
            raise ValueError(f"Line {lineno}: duplicate frontmatter key '{key}'")
        if key == "metadata":
            if val.strip():
                raise ValueError(f"Line {lineno}: 'metadata' must be a YAML mapping of string keys to string values")
            fields[key] = ""
            in_metadata = True
            continue
        fields[key] = _unquote(val)

    return fields, metadata, body


def _check_markdown_links(skill_dir: Path, md_path: Path, text: str) -> list[str]:
    errors: list[str] = []
    skill_root = skill_dir.resolve()
    for m in MD_LINK_RE.finditer(text):
        target = m.group(1)
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        resolved = (md_path.parent / target).resolve()
        try:
            resolved.relative_to(skill_root)
        except ValueError:
            errors.append(f"{skill_dir.name}: link '{target}' in {md_path.name} escapes skill root")
            continue
        if not resolved.exists():
            errors.append(f"{skill_dir.name}: broken relative link '{target}' in {md_path.name}")
    return errors


def _check_packaging_hygiene(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    for path in skill_dir.rglob("*"):
        rel = path.relative_to(skill_dir)
        if any(part in FORBIDDEN_DIRS for part in rel.parts):
            errors.append(f"{skill_dir.name}: forbidden directory artifact '{rel}'")
            continue
        if path.is_file():
            if path.name in FORBIDDEN_NAMES or path.name.endswith(FORBIDDEN_SUFFIXES):
                errors.append(f"{skill_dir.name}: forbidden file artifact '{rel}'")
    return errors


def validate_skill_dir(skill_dir: Path) -> list[str]:
    errors: list[str] = []
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return [f"{skill_dir.name}: missing SKILL.md"]

    try:
        text = skill_md.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return [f"{skill_dir.name}: SKILL.md is not valid UTF-8 ({exc})"]

    try:
        fm, _metadata, body = parse_frontmatter(text)
    except ValueError as exc:
        return [f"{skill_dir.name}: {exc}"]

    unknown_keys = sorted(set(fm.keys()) - STANDARD_KEYS)
    if unknown_keys:
        errors.append(f"{skill_dir.name}: non-standard top-level frontmatter key(s): {', '.join(unknown_keys)}")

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

    if not body.strip():
        errors.append(f"{skill_dir.name}: SKILL.md body instructions are empty")

    # Validate relative links and script references across SKILL.md and references/*.md.
    for md_file in sorted(skill_dir.rglob("*.md")):
        md_text = md_file.read_text(encoding="utf-8")
        errors.extend(_check_markdown_links(skill_dir, md_file, md_text))
        for match in SCRIPT_REF_RE.finditer(md_text):
            rel_script = match.group(1)
            if not (skill_dir / rel_script).is_file():
                errors.append(f"{skill_dir.name}: referenced script missing in {md_file.name}: '{rel_script}'")

    # Syntax-check Python helper scripts using an isolated temp dir (no stray .pyc).
    with tempfile.TemporaryDirectory() as tmpdir:
        for idx, py_file in enumerate(sorted(skill_dir.rglob("*.py"))):
            cfile = Path(tmpdir) / f"{idx}_{py_file.stem}.pyc"
            try:
                py_compile.compile(str(py_file), doraise=True, cfile=str(cfile))
            except py_compile.PyCompileError as exc:
                errors.append(f"{skill_dir.name}: Python syntax error in {py_file.relative_to(skill_dir)}: {exc}")

    # Packaging hygiene check.
    errors.extend(_check_packaging_hygiene(skill_dir))

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate Agent Skills packages.")
    parser.add_argument(
        "--dir",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="Directory containing skill folders (default: skills/).",
    )
    args = parser.parse_args()

    root = args.dir.resolve()
    if not root.is_dir():
        print(f"FAIL: skills directory not found: {root}", file=sys.stderr)
        return 1

    skill_dirs = sorted(
        p for p in root.iterdir()
        if p.is_dir() and not p.name.startswith(".") and p.name not in FORBIDDEN_DIRS
    )
    if not skill_dirs:
        print(f"FAIL: no skill directories found in {root}", file=sys.stderr)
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
