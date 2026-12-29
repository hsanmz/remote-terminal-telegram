# Telegram Bot API Limits for Forum Topic Orchestration

Verified against **Telegram Bot API 8.2** and **python-telegram-bot 21.10**. Always re-check Telegram's official changelog before assuming new forum-topic endpoints exist.

## What Telegram Provides

| Capability | Available? | Notes |
| --- | --- | --- |
| `forum_topic_created` service message | Yes | Contains `message_thread_id` and topic name |
| `forum_topic_edited` service message | Yes | Contains updated name/icon |
| `forum_topic_closed` service message | Yes | Pause monitoring / mark `topic_closed=True`; decide explicit session policy |
| `forum_topic_reopened` service message | Yes | Resume monitoring / clear `topic_closed` |
| `createForumTopic` / `editForumTopic` / `closeForumTopic` / `reopenForumTopic` | Yes | Bot needs Admin **Manage Topics** permission |
| `set_my_commands` with `BotCommandScopeChat` | Yes | Scoped per supergroup chat (shows `/` menu) |

## What Telegram Does NOT Provide

| Capability | Available? | Safe Workaround |
| --- | --- | --- |
| `forum_topic_deleted` event | **No** | Do not claim automatic deletion detection. Offer `/orphans` audit + one-tap cleanup buttons |
| `getForumTopics` listing method | **No** | Maintain authoritative local `state.json`; reconcile against owned `tmux` sessions |
| Per-topic `set_my_commands` | **No** | Register core bot commands per-chat + provide a `/cli` command that opens buttons for the active topic's CLI |
| Guaranteed distinction between transient errors & deleted threads | **No** | Treat `Message thread not found` / `topic_deleted` as passive diagnostic flags only; never auto-kill live sessions |

## Recommended Lifecycle Policy

1. **On `forum_topic_closed`**:
   - Mark `topic_closed = True` in `state.json` (do **not** immediately kill an active session — users often reopen closed topics).
   - Notify the General topic once with an action hint (`/orphans` to inspect or clean up).
   - Refresh the pinned General dashboard and exclude closed topics from active counts.
2. **On `forum_topic_reopened`**:
   - Clear `topic_closed = False`, restart/wake the watcher if the owned `tmux` session still exists, and refresh the dashboard.
3. **On `Message thread not found` during send/edit**:
   - Mark `topic_missing_suspected = True` passively and throttle repeated warnings.
   - Surface it in `/orphans` so the user confirms cleanup explicitly.
4. **On `"message is not modified"` during dashboard edit**:
   - Treat as a benign no-op (prevents noisy error logs and retry loops).
