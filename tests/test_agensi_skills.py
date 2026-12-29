"""Automated tests for Agensi.io skill packages, helper scripts, validator, and ZIP archives."""

from __future__ import annotations

import ast
import importlib.util
import json
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = REPO_ROOT / "skills"
DIST_DIR = REPO_ROOT / "dist"
VALIDATOR_PATH = SKILLS_DIR / "validate_skills.py"
NOISE_FILTER_PATH = SKILLS_DIR / "tui-cli-output-pipeline" / "scripts" / "cli_noise_filter.py"
ORPHAN_AUDIT_PATH = SKILLS_DIR / "telegram-tmux-orchestrator" / "scripts" / "orphan_audit.py"


def _load_module(name: str, path: Path):
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    finally:
        sys.dont_write_bytecode = prev


validator = _load_module("skills_validator", VALIDATOR_PATH)
noise_filter = _load_module("cli_noise_filter", NOISE_FILTER_PATH)
orphan_audit = _load_module("orphan_audit", ORPHAN_AUDIT_PATH)


# ---------------------------------------------------------------------------
# 1. Validator tests (valid + invalid cases)
# ---------------------------------------------------------------------------

def _make_valid_skill(base: Path, name: str = "demo-skill") -> Path:
    d = base / name
    (d / "references").mkdir(parents=True)
    (d / "scripts").mkdir(parents=True)
    (d / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (d / "scripts" / "helper.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (d / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (d / "SKILL.md").write_text(
        f"---\n"
        f"name: {name}\n"
        f"description: Demonstrates a valid standalone skill for unit tests.\n"
        f"license: MIT\n"
        f"compatibility: Python 3.11+\n"
        f"metadata:\n"
        f"  author: test-author\n"
        f'  version: "1.0.0"\n'
        f"---\n\n"
        f"# Demo Skill\n\n"
        f"See [guide](references/guide.md) and [helper](scripts/helper.py).\n",
        encoding="utf-8",
    )
    return d


def test_real_skills_pass_validator_cli():
    proc = subprocess.run(
        [sys.executable, "-B", str(VALIDATOR_PATH)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "OK: telegram-tmux-orchestrator" in proc.stdout
    assert "OK: tui-cli-output-pipeline" in proc.stdout
    for name in ("telegram-tmux-orchestrator", "tui-cli-output-pipeline"):
        assert (SKILLS_DIR / name / "LICENSE").is_file()


def test_validator_accepts_valid_skill_and_crlf(tmp_path: Path):
    d = _make_valid_skill(tmp_path, "valid-crlf")
    skill_md = d / "SKILL.md"
    skill_md.write_bytes(skill_md.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
    assert validator.validate_skill_dir(d) == []


def test_validator_rejects_missing_skill_md(tmp_path: Path):
    d = tmp_path / "empty-skill"
    d.mkdir()
    errs = validator.validate_skill_dir(d)
    assert any("missing SKILL.md" in e for e in errs)


def test_validator_rejects_invalid_frontmatter(tmp_path: Path):
    d = _make_valid_skill(tmp_path, "bad-fm")
    (d / "SKILL.md").write_text("# No frontmatter here\n", encoding="utf-8")
    assert any("Missing starting YAML frontmatter" in e for e in validator.validate_skill_dir(d))

    (d / "SKILL.md").write_text("---\nname: bad-fm\n---\n# Body\n", encoding="utf-8")
    assert any("missing 'description'" in e for e in validator.validate_skill_dir(d))

    (d / "SKILL.md").write_text(
        "---\nname: bad-fm\nname: bad-fm\ndescription: dup\n---\n# Body\n",
        encoding="utf-8",
    )
    assert any("duplicate frontmatter key" in e for e in validator.validate_skill_dir(d))

    (d / "SKILL.md").write_text(
        "---\nname: bad-fm\ndescription: ok\nmetadata:\n  tags: [a, b]\n---\n# Body\n",
        encoding="utf-8",
    )
    assert any("scalar string" in e for e in validator.validate_skill_dir(d))

    (d / "SKILL.md").write_text(
        '---\nname: bad-fm\ndescription: ok\nmetadata: "not-a-map"\n---\n# Body\n',
        encoding="utf-8",
    )
    assert any("must be a YAML mapping" in e for e in validator.validate_skill_dir(d))

    (d / "SKILL.md").write_text(
        "---\nname: bad-fm\ndescription: ok\nmetadata:\n  enabled: true\n---\n# Body\n",
        encoding="utf-8",
    )
    assert any("must be quoted as a string" in e for e in validator.validate_skill_dir(d))

    # Closing --- at EOF with no trailing newline parses cleanly and flags empty body.
    (d / "SKILL.md").write_text("---\nname: bad-fm\ndescription: ok\n---", encoding="utf-8")
    assert any("body instructions are empty" in e for e in validator.validate_skill_dir(d))


def test_validator_rejects_bad_name_and_mismatch(tmp_path: Path):
    d = _make_valid_skill(tmp_path, "mismatch-dir")
    text = (d / "SKILL.md").read_text(encoding="utf-8").replace("name: mismatch-dir", "name: other-name")
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    assert any("!= directory name" in e for e in validator.validate_skill_dir(d))

    d2 = _make_valid_skill(tmp_path, "bad--name")
    assert any("invalid name" in e for e in validator.validate_skill_dir(d2))


def test_validator_rejects_broken_reference_and_traversal(tmp_path: Path):
    d = _make_valid_skill(tmp_path, "broken-ref")
    skill_md = d / "SKILL.md"
    skill_md.write_text(
        skill_md.read_text(encoding="utf-8") + "\nSee [missing](references/nope.md) and [escape](../secret.md).\n",
        encoding="utf-8",
    )
    errs = validator.validate_skill_dir(d)
    assert any("broken relative link 'references/nope.md'" in e for e in errs)
    assert any("escapes skill root" in e for e in errs)


def test_validator_rejects_missing_script_in_refs_and_forbidden_files(tmp_path: Path):
    d = _make_valid_skill(tmp_path, "missing-script")
    (d / "references" / "guide.md").write_text("# Guide\nRun scripts/does_not_exist.py\n", encoding="utf-8")
    (d / ".env").write_text("SECRET=nope\n", encoding="utf-8")
    errs = validator.validate_skill_dir(d)
    assert any("referenced script missing in guide.md" in e for e in errs)
    assert any("forbidden file artifact '.env'" in e for e in errs)


def test_validator_cli_exit_code_nonzero_on_invalid(tmp_path: Path):
    _make_valid_skill(tmp_path, "good-skill")
    bad = tmp_path / "bad-skill"
    bad.mkdir()
    proc = subprocess.run(
        [sys.executable, "-B", str(VALIDATOR_PATH), "--dir", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "bad-skill: missing SKILL.md" in proc.stderr


# ---------------------------------------------------------------------------
# 2. cli_noise_filter.py tests (security, DoS, accuracy, determinism)
# ---------------------------------------------------------------------------

def test_noise_filter_static_security_guarantees():
    tree = ast.parse(NOISE_FILTER_PATH.read_text(encoding="utf-8"))
    imports = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    forbidden = {"subprocess", "socket", "urllib", "http", "requests", "httpx", "os", "shutil", "pathlib"}
    assert imports.isdisjoint(forbidden), f"Unexpected imports: {imports & forbidden}"


def test_noise_filter_strips_ansi_osc_dcs_c1_and_handles_unclosed():
    raw = (
        "\x1b[31mError: boom\x1b[0m\n"
        "\x1b]0;Window Title\x07Keep me\n"
        "\x1b]0;Title 8bit\x9cAfter 8bit ST\n"
        "\x9b32mGreen C1\x9b0m\n"
        "\x1b]0;Unclosed OSC\nReal line after OSC\n"
        "\x1bP1$rUnclosed DCS\nNext real line\n"
    )
    cleaned = noise_filter.clean_terminal_text(raw)
    assert "Error: boom" in cleaned
    assert "Keep me" in cleaned
    assert "After 8bit ST" in cleaned
    assert "Green C1" in cleaned
    assert "\x9b" not in cleaned
    assert "Real line after OSC" in cleaned
    assert "Next real line" in cleaned
    assert "Window Title" not in cleaned

    # Large unclosed DCS must run quickly (linear time, no ReDoS).
    start = time.monotonic()
    huge_dcs = "\x1bP" + ("A" * 200_000) + "\ntail line"
    cleaned_huge = noise_filter.clean_terminal_text(huge_dcs)
    elapsed = time.monotonic() - start
    assert elapsed < 1.0
    assert cleaned_huge.strip() == "tail line"


def test_noise_filter_preserves_bullets_hr_errors_and_handles_edge_cases():
    raw = (
        "Welcome to Ubuntu 24.04 LTS\n"
        "────────────────────────\n"
        "  ▄▄▄▄  CLI v1.0\n"
        "⠋\n"
        "◐ Loading...\n"
        "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n"
        "▸ Thought\n"
        "  internal reasoning should never leak\n"
        "- Updated parser.py\n"
        "---\n"
        "No bug not found in smoke check.\n"
        "Error: missing optional config\n"
    )
    res = noise_filter.filter_cli_output(raw)
    assert "- Updated parser.py" in res["body"]
    assert "---" in res["body"]
    assert "⠋" not in res["body"]
    assert "◐" not in res["body"]
    assert "Error: missing optional config" in res["body"]
    assert "internal reasoning" not in res["body"]
    assert "Welcome to Ubuntu" not in res["body"]
    assert res["waiting_approval"] is False
    assert res["state_hint"] == "error_detected"
    assert res["errors"] == ["Error: missing optional config"]

    # Prose containing "not found" must NOT falsely flag an error.
    prose = noise_filter.filter_cli_output("No bug not found in smoke check.")
    assert prose["errors"] == []
    assert prose["state_hint"] == "output_available"

    # Real approval prompt mentioning "not auto-approved" MUST trigger waiting_approval.
    real_prompt = noise_filter.filter_cli_output("Do you want to proceed? (note: not auto-approved)")
    assert real_prompt["waiting_approval"] is True
    assert real_prompt["state_hint"] == "waiting_approval"


def test_noise_filter_distinguishes_running_waiting_and_never_claims_completed():
    running = noise_filter.filter_cli_output("◐ Generating...\npartial text")
    assert running["state_hint"] == "running"

    waiting = noise_filter.filter_cli_output("Do you want to proceed?\n> 1. Allow once")
    assert waiting["waiting_approval"] is True
    assert waiting["state_hint"] == "waiting_approval"

    plain = noise_filter.filter_cli_output("All checks finished.")
    assert plain["state_hint"] == "output_available"
    assert plain["state_hint"] != "completed"

    empty = noise_filter.filter_cli_output("────────\n   \n")
    assert empty["state_hint"] == "empty"


def test_noise_filter_fingerprint_is_deterministic_and_collision_free():
    fp1 = noise_filter.semantic_fingerprint("success", "AGY", "Done", [])
    fp2 = noise_filter.semantic_fingerprint(" success ", "agy", "Done\n", [])
    assert fp1 == fp2
    assert len(fp1) == 16
    assert (
        noise_filter.semantic_fingerprint("a", "B|C", "D", [])
        != noise_filter.semantic_fingerprint("a", "B", "C|D", [])
    )


def test_noise_filter_cli_demo_json_stdin_and_oversized_rejection():
    demo = subprocess.run(
        [sys.executable, "-B", str(NOISE_FILTER_PATH), "--demo", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert demo.returncode == 0
    payload = json.loads(demo.stdout)
    assert payload["state_hint"] == "error_detected"
    assert payload["fingerprint"] == "eef52fb062202b1f"

    ok = subprocess.run(
        [sys.executable, "-B", str(NOISE_FILTER_PATH), "--json"],
        input="All checks passed.\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    assert json.loads(ok.stdout)["state_hint"] == "output_available"

    oversized = subprocess.run(
        [sys.executable, "-B", str(NOISE_FILTER_PATH), "--max-bytes", "32"],
        input=b"x" * 64,
        capture_output=True,
        check=False,
    )
    assert oversized.returncode == 2
    assert b"exceeds limit" in oversized.stderr


# ---------------------------------------------------------------------------
# 3. orphan_audit.py tests (read-only, ownership, error honesty, validation)
# ---------------------------------------------------------------------------

def test_orphan_audit_static_read_only_ast_guarantees():
    src = ORPHAN_AUDIT_PATH.read_text(encoding="utf-8")
    tree = ast.parse(src)
    imports = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert imports.isdisjoint({"socket", "urllib", "http", "requests", "httpx", "shutil", "os"})

    # Verify the ONLY subprocess.run call executes literal read-only `tmux list-sessions`.
    sub_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "subprocess"
    ]
    assert len(sub_calls) == 1
    assert sub_calls[0].func.attr == "run"
    cmd_arg = sub_calls[0].args[0]
    assert isinstance(cmd_arg, ast.List)
    cmd_literals = [elt.value for elt in cmd_arg.elts if isinstance(elt, ast.Constant)]
    assert cmd_literals == ["tmux", "list-sessions", "-F", "#{session_name}"]


def test_orphan_audit_prefix_isolation_schema_parity_and_invalid_bindings():
    topics = [
        {"topic_id": 101, "tmux_session": "tgorch_101", "topic_closed": True},
        {"topic_id": 102, "tmux_session": "tgorch_102", "topic_missing_suspected": True},
        {"topic_id": 103, "tmux_session": "tgorch_103", "suspected_missing": True, "topic_closed": "false"},
        {"topic_id": 103, "tmux_session": "tgorch_103"},  # duplicate
        {"topic_id": 104, "tmux_session": "other_104"},
        {"topic_id": "abc", "tmux_session": "tgorch_abc"},
        {"topic_id": True, "tmux_session": "tgorch_True"},
        "malformed-entry",
    ]
    live_sessions = ["tgorch_101", "tgorch_103", "tgorch_999", "personal_dev", "tmux-main", "other_104"]
    report = orphan_audit.audit(topics, live_sessions, "tgorch_", tmux_status="ok")
    assert report["owned_live_count"] == 3
    assert report["orphan_tmux_sessions"] == ["tgorch_999"]
    assert report["missing_tmux_topics"] == [{"topic_id": 102, "tmux_session": "tgorch_102"}]
    assert report["closed_topics"] == [{"topic_id": 101, "tmux_session": "tgorch_101"}]
    assert report["suspected_missing_topics"] == [
        {"topic_id": 102, "tmux_session": "tgorch_102"},
        {"topic_id": 103, "tmux_session": "tgorch_103"},
    ]
    assert len(report["invalid_bindings"]) == 5


def test_orphan_audit_tmux_command_and_failure_modes(monkeypatch):
    calls: list[list[str]] = []

    def fake_ok(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs.get("shell") is not True
        assert kwargs.get("timeout") == orphan_audit.TMUX_TIMEOUT_SECONDS
        return SimpleNamespace(returncode=0, stdout="tgorch_1\npersonal\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_ok)
    sessions, status, detail = orphan_audit.list_tmux_sessions()
    assert calls == [["tmux", "list-sessions", "-F", "#{session_name}"]]
    assert sessions == ["tgorch_1", "personal"]
    assert status == "ok" and detail == ""

    def fake_missing(cmd, **kwargs):
        raise FileNotFoundError("tmux")

    monkeypatch.setattr(subprocess, "run", fake_missing)
    assert orphan_audit.list_tmux_sessions()[1] == "unavailable"

    def fake_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.setattr(subprocess, "run", fake_timeout)
    assert orphan_audit.list_tmux_sessions()[1] == "error"

    def fake_no_server(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="no server running on /tmp/tmux-1000/default")

    monkeypatch.setattr(subprocess, "run", fake_no_server)
    assert orphan_audit.list_tmux_sessions()[1] == "no_server"

    def fake_perm_denied(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stdout="", stderr="error connecting to /tmp/tmux-1000/default (Permission denied)")

    monkeypatch.setattr(subprocess, "run", fake_perm_denied)
    assert orphan_audit.list_tmux_sessions()[1] == "error"


def test_orphan_audit_does_not_claim_orphans_when_tmux_unavailable():
    topics = [{"topic_id": 101, "tmux_session": "tgorch_101"}]
    report = orphan_audit.audit(topics, [], "tgorch_", tmux_status="unavailable", tmux_detail="tmux missing")
    assert report["missing_tmux_topics"] == []
    assert report["orphan_tmux_sessions"] == []
    assert report["tmux_status"] == "unavailable"


def test_orphan_audit_cli_validation_and_malformed_state(tmp_path: Path):
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    p1 = subprocess.run(
        [sys.executable, "-B", str(ORPHAN_AUDIT_PATH), "--state", str(bad_json)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p1.returncode == 2

    good_json = tmp_path / "state.json"
    good_json.write_text(json.dumps({"topics": [{"topic_id": 1, "tmux_session": "tgorch_1"}]}), encoding="utf-8")
    for bad_prefix in ("a", "-flag", "bad.prefix", "bad:prefix", "with space", "tgorch_\n"):
        p2 = subprocess.run(
            [sys.executable, "-B", str(ORPHAN_AUDIT_PATH), "--state", str(good_json), "--prefix", bad_prefix],
            capture_output=True,
            text=True,
            check=False,
        )
        assert p2.returncode == 2, f"Expected exit 2 for prefix {bad_prefix!r}"

    p3 = subprocess.run(
        [sys.executable, "-B", str(ORPHAN_AUDIT_PATH), "--state", str(good_json), "--max-state-bytes", "2"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p3.returncode == 2
    assert "exceeds limit" in p3.stderr


def test_orphan_audit_cli_exit_1_when_tmux_unavailable(tmp_path: Path):
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"topics": {"1": {"topic_id": 1, "tmux_session": "tgorch_1"}}}), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, "-B", str(ORPHAN_AUDIT_PATH), "--state", str(state), "--json"],
        env={"PATH": "/nonexistent-dir-for-test"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    assert report["tmux_status"] == "unavailable"
    assert report["missing_tmux_topics"] == []


# ---------------------------------------------------------------------------
# 4. Distributable ZIP packaging checks
# ---------------------------------------------------------------------------

def test_dist_zip_archives_integrity_permissions_and_parity():
    expected = {
        "tui-cli-output-pipeline": [
            "tui-cli-output-pipeline/LICENSE",
            "tui-cli-output-pipeline/SKILL.md",
            "tui-cli-output-pipeline/references/notification-contract.md",
            "tui-cli-output-pipeline/references/provider-patterns.md",
            "tui-cli-output-pipeline/scripts/cli_noise_filter.py",
        ],
        "telegram-tmux-orchestrator": [
            "telegram-tmux-orchestrator/LICENSE",
            "telegram-tmux-orchestrator/SKILL.md",
            "telegram-tmux-orchestrator/references/security-checklist.md",
            "telegram-tmux-orchestrator/references/telegram-api-limits.md",
            "telegram-tmux-orchestrator/scripts/orphan_audit.py",
        ],
    }
    for name, files in expected.items():
        archive = DIST_DIR / f"{name}.zip"
        assert archive.is_file(), f"Missing archive {archive}"
        with zipfile.ZipFile(archive, "r") as zf:
            assert zf.testzip() is None
            assert sorted(zf.namelist()) == sorted(files)
            for info in zf.infolist():
                assert "__pycache__" not in info.filename
                assert not info.filename.endswith((".pyc", ".env", ".log"))
                mode = stat.S_IMODE(info.external_attr >> 16)
                expected_mode = 0o755 if info.filename.endswith(".py") else 0o644
                assert mode == expected_mode, f"{info.filename} mode {oct(mode)} != {oct(expected_mode)}"
                disk_bytes = (SKILLS_DIR / info.filename).read_bytes()
                assert zf.read(info.filename) == disk_bytes
