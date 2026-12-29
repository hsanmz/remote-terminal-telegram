"""Inline keyboard definitions and callback data encoding for remote control."""

from __future__ import annotations

from dataclasses import dataclass
import html

from telegram import InlineKeyboardButton, InlineKeyboardMarkup


# Every action maps to a real tmux send-keys argument.
KEY_MAP: dict[str, str] = {
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
    "enter": "Enter",
    "esc": "Escape",
    "tab": "Tab",
    "space": "Space",
    "backspace": "BSpace",
    "delete": "DC",
    "pgup": "PPage",
    "pgdn": "NPage",
    "home": "Home",
    "end": "End",
    "ctrl_c": "C-c",
}

KEY_ACTIONS = frozenset(KEY_MAP)


@dataclass(slots=True)
class CallbackPayload:
    action: str
    topic_id: int
    nonce: str
    extra: str = ""


def encode_callback(action: str, topic_id: int, nonce: str, extra: str = "") -> str:
    return f"rc|{action}|{topic_id}|{nonce}|{extra}"


def parse_callback(data: str) -> CallbackPayload | None:
    parts = data.split("|", 4)
    if len(parts) < 4 or parts[0] != "rc":
        return None
    try:
        topic_id = int(parts[2])
    except ValueError:
        return None
    return CallbackPayload(
        action=parts[1],
        topic_id=topic_id,
        nonce=parts[3],
        extra=parts[4] if len(parts) > 4 else "",
    )


def _btn(label: str, action: str, topic_id: int, nonce: str, extra: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=encode_callback(action, topic_id, nonce, extra))


def build_remote_keyboard(topic_id: int, nonce: str, mode: str, project_name: str) -> InlineKeyboardMarkup:
    def k(label: str, action: str) -> InlineKeyboardButton:
        return _btn(label, action, topic_id, nonce)

    rows = [
        [k("↑ Up", "up"), k("↓ Down", "down"), k("← Left", "left"), k("→ Right", "right")],
        [k("Enter", "enter"), k("Esc", "esc"), k("Tab", "tab"), k("Space", "space")],
        [k("Backspace", "backspace"), k("Delete", "delete"), k("PgUp", "pgup"), k("PgDn", "pgdn")],
        [k("Home", "home"), k("End", "end"), k("Ctrl+C", "ctrl_c")],
        [_btn("Refresh", "remote_refresh", topic_id, nonce), _btn("Close", "remote_close", topic_id, nonce)],
    ]
    return InlineKeyboardMarkup(rows)


def remote_header(project_name: str, mode: str) -> str:
    return f"<b>Remote</b> | {html.escape(project_name)} | <code>{html.escape(mode)}</code>\nKeys target this topic only."


def build_picker_keyboard(
    topic_id: int,
    nonce: str,
    items: list[tuple[str, str]],
    page: int,
    page_size: int,
    kind: str,
    query: str = "",
) -> InlineKeyboardMarkup:
    """items is a list of (callback_extra, button_label)."""
    total_pages = max(1, (len(items) + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    start = page * page_size
    slice_items = items[start : start + page_size]
    rows: list[list[InlineKeyboardButton]] = []
    for i, (extra, label) in enumerate(slice_items, start=start):
        rows.append([_btn(label[:60], f"{kind}_pick", topic_id, nonce, str(i))])
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(_btn("◀ Prev", f"{kind}_prev", topic_id, nonce, str(page - 1)))
    if page < total_pages - 1:
        nav.append(_btn("Next ▶", f"{kind}_next", topic_id, nonce, str(page + 1)))
    if nav:
        rows.append(nav)
    footer: list[InlineKeyboardButton] = [_btn("Cancel", "cancel", topic_id, nonce)]
    if query:
        footer.append(_btn("Clear filter", f"{kind}_clear", topic_id, nonce))
    rows.append(footer)
    return InlineKeyboardMarkup(rows)


def build_confirm_keyboard(
    topic_id: int,
    nonce: str,
    confirm_action: str,
    confirm_extra: str = "",
    confirm_label: str = "Yes, apply",
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [_btn(confirm_label, confirm_action, topic_id, nonce, confirm_extra), _btn("Cancel", "cancel", topic_id, nonce)],
        ]
    )
