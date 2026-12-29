# Provider-Specific Output Patterns

Verified patterns for stripping noise while preserving real results across interactive AI coding CLIs and plain shells. Always re-verify flags against the installed CLI's `--help` before enabling structured output.

## 1. Antigravity CLI (`AGY`)

- **Structured mode check**: Verify via `agy --help` (`--output-format json` / `stream-json` when available). Prefer structured JSON records when running non-interactively.
- **TUI noise to suppress**:
  - Account / version banner lines (`Antigravity CLI ...`, `user@domain (Pro|Plus|Team|Trial|Free)`).
  - Status bars: `? for shortcuts`, `press ctrl+c again to exit`, `ctrl+o to expand`, `shift+tab to cycle`, `auto mode: ... auto-approved`.
  - History picker headers: `Conversations`, `Search:`, `No matching conversations.`, `Keyboard: ↑/↓`.
  - Multi-line thought blocks beginning with `▸ Thought` / `▾ Thought` (skip until the next non-indented response or tool marker).
  - Tool-progress lines starting with `●`/`•`/`◦`/`◉` followed by `Ran`, `Read`, `Wrote`, `Edited`, `Updated`, `Created`, `Deleted`, `Searched`, `Listed`, `Glob`, `Grep`, `Called`, `Running`.
- **Anti-false-positive rule**:
  - `auto-approved` inside the mode banner is **not** an interactive approval prompt. Exclude lines matching `auto-approved` or `shift+tab to cycle` before testing approval regexes.
- **Anti-premature-completion rule**:
  - If a turn executed tool calls, do **not** declare `completed` while a spinner or tool line is active; wait for a clean final response paragraph and an idle prompt.
- **Working directory safety**:
  - Do not rely on metadata paths without checking existence on the current OS; reject Windows-style paths (e.g. `/C:/...` or `C:\...`) on Linux.

## 2. OpenAI Codex CLI (`CODEX`)

- **TUI noise to suppress**:
  - Bordered update boxes (`│ ... │` / `┃ ... ┃` containing update prompts).
  - Idle chrome (`Ask Codex to do anything`, `? for shortcuts`).
  - Internal thinking markers (`• Thinking`, `Worked for ...` duration metadata — extract duration for the footer instead of showing raw line).
  - Indented `└` tool stdout echoes when summarizing final results.
- **Interactive menus to classify as `waiting`**:
  - Startup update prompts with footer `enter continue · esc skip` or numbered choice prompts (`› 1. Update now`).
  - Emit `waiting` (never `running` loop or `completed`) and attach action buttons (`Enter`, `Esc`).

## 3. OpenCode CLI (`OPENCODE`)

- **TUI noise to suppress**:
  - Left-margin bar chrome (`┃ ...`) used around prompts, thoughts, and tool blocks.
  - Top tab bars containing `+ New session` or trailing `+`.
  - Update notices (`/update to install vX.Y.Z`) and standalone semver strings (`2.0.26`).
  - Footer mode indicators (`Build · <Model> OpenCode`).
  - Indented internal thought boxes (deep indentation after blank line before mode footer).
  - Folded tool output markers like `(3 earlier lines)`.
- **Useful metadata to extract**:
  - Completion stats footer: `Build · <Model> · 16.6s · 38.9 tok/s` — parse duration (`16.6s`) into the structured notification footer instead of leaving raw stats inside the body.
- **Error nuance**:
  - A tool block returning `Exited with code 1` (e.g. an exploratory `ls | head` failure on Windows PowerShell) does **not** automatically mean the entire task failed if the assistant continues and reports success — or summarize accurately if the final response itself reports failure.

## 4. Plain Shell (`SHELL`)

- **Noise to suppress**:
  - Login MOTD lines (`Welcome to Ubuntu`, `System information as of`, `Expanded Security Maintenance`, `updates can be applied immediately`, `.hushlogin`).
  - Bare prompt echoes (`user@host:~$ `).
- **Evidence to preserve**:
  - Exact command error summaries (first meaningful error line + traceback tail/exception class, not 80 frames of boilerplate).
  - Explicit exit codes, test totals (`\d+ passed`, `\d+ failed`), and build status lines.
  - Changed file paths only when explicitly printed (`modified:`, `new file:`, `deleted:`, `Created file`).

## Shared Evidence Rules

| Signal | Keep? | Notes |
| --- | --- | --- |
| ANSI / OSC / DCS escapes | Strip | Keep `\t` and `\n`; drop C0/DEL controls |
| Box-drawing lines (`───`, `┃`, `╭─╮`) | Strip | Decorative only |
| Block logo glyphs (`▄▀█▌▐▓▒░`) | Strip | Startup art |
| Spinners / redraw ticks | Strip | Never trigger a message |
| Reasoning / `Thought` / `Thinking` | Strip | Never leak internal chain-of-thought |
| Real errors / exceptions / non-zero exits | **Keep** | Summarize concisely without hiding root cause |
| Changed file paths (explicit) | **Keep** | Never infer paths not present in output |
| Test / build counts (explicit) | **Keep** | Quote exact numbers only |
| Approval / decision prompts | **Keep** | Emit `waiting` + action buttons |
