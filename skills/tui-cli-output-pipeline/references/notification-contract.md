# Unified Notification Contract

Every CLI adapter outputs the same normalized structure so the chat frontend renders one consistent standard regardless of provider.

## Normalized Report Schema

```python
@dataclass(slots=True)
class ProcessedReport:
    kind: str                # success | failed | waiting | running | stalled | interrupted | exited
    cli: str                 # OPENCODE | AGY | CODEX | SHELL
    title: str = ""          # Short human-readable title (<= 64 chars)
    final_response: str = "" # Clean assistant output or concise result summary
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    approval_prompt: str = ""
    changed_files: list[str] = field(default_factory=list)
    test_results: list[str] = field(default_factory=list)
    build_results: list[str] = field(default_factory=list)
    tool_count: int = 0
    fingerprint: str = ""    # SHA-256[:16] semantic outcome key
    project: str = ""
    locations: list[str] = field(default_factory=list)
    error_summary: str = ""
    duration_seconds: float = 0.0
    is_implementation: bool = False
    verified: bool = False
```

## Status Templates

| `kind` | Header | Delivery Behavior |
| --- | --- | --- |
| `success` (simple) | `✅ TASK COMPLETED` | New bubble; delete temporary `running` bubble |
| `success` (`is_implementation=True`) | `✅ IMPLEMENTATION COMPLETE` | Include verified changes, files, and test/build lines |
| `failed` | `❌ TASK FAILED` | Concise summary + actual error evidence + next hint |
| `waiting` | `⏳ ACTION REQUIRED` | Short question/approval text + inline Allow/Deny/Esc buttons |
| `running` | `⚙️ WORKING` | Single editable status bubble, throttled heartbeat |
| `stalled` | `⚠️ NO PROGRESS` | Edit existing status bubble; warn without declaring dead |
| `interrupted` | `⏹️ TASK STOPPED` | Last known state; never claim completion |
| `exited` | `🔌 SESSION EXITED` | Single notice; distinguish unexpected exit vs user close |

*(Localize headers cleanly to your users' language while keeping the same semantic structure.)*

## Formatting & Safety Rules

1. **Simple tasks stay short**: 1–2 concise sentences. Do not inflate a folder creation into a multi-section report.
2. **Complex tasks show evidence**:
   - Summary paragraph first (lead with outcome).
   - Bullet lists capped (e.g. max 8 files) with inline `<code>` formatting.
   - Verification section only when actual test/build output was observed.
3. **HTML escaping**:
   - Escape all dynamic text via `html.escape()`.
   - Convert `` `inline` `` spans to `<code>...</code>` after escaping inner text.
   - Convert fenced code blocks to `<pre>...</pre>` after escaping inner text.
   - Keep a plain-text fallback (`strip_html_tags`) if the messaging API rejects entities (`"can't parse entities"`).
4. **Safe chunk splitting**:
   - Split under the API ceiling (e.g. `<= 3500` chars for Telegram's 4096-char limit).
   - Prefer splitting on paragraph/line boundaries and reopen/close `<pre>` tags across chunks so formatting never breaks mid-message.
5. **Deduplication fingerprint**:
   - Hash canonical JSON:
     ```python
     payload = json.dumps(
         [kind.strip().lower(), cli.strip().upper(), body.strip() or prompt.strip(), errors],
         ensure_ascii=False,
         separators=(",", ":"),
     )
     fingerprint = hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()[:16]
     ```
   - Using canonical JSON prevents delimiter-collision bugs that occur with naive `"|".join(...)`.
   - Persist `last_delivered_fingerprint` per session so restarts and scrolled-off prompts never emit duplicates.
6. **Zero fabrication**:
   - Never guess changed files, test counts, exit codes, or failure causes.
   - Omit empty optional sections rather than inventing placeholder claims.
