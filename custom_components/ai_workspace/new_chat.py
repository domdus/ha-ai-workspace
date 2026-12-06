"""Continue in a new chat: the agent's topic-shift suggestion and the manual path.

A chat agent calls ``suggest_new_chat(title, brief)`` when the user starts a new topic with its own
scope (in a Tailscale chat: "run a network audit"). It still answers here; the suggestion is extra.
The page shows "<title> – start its own chat" under the reply; a click opens a dialog that creates
the new chat (same agent and model) with the brief as its first message.

Anti-spam is decided here, never by the model: no suggestion in a chat's first turns, at most one
per ``GAP_TURNS`` turns, never a second one with a similar title, none with an empty or too short
title or brief, and none at all in a chat where the user dismissed one. A dropped call answers the
agent exactly like an accepted one, so it has nothing to retry. One global option turns it off.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from difflib import SequenceMatcher
from typing import Any

from .const import DOMAIN

logger = logging.getLogger(__name__)

TOOL_NAME = "suggest_new_chat"
EVENT = "new_chat"
SOURCE_EVENT = "source_chat"

# The chat's first three turns never get a suggestion: a topic needs some history to shift from.
FIRST_TURNS = 3
# At most one suggestion per chat in this many turns.
GAP_TURNS = 10
TITLE_MIN = 3
TITLE_MAX = 80
BRIEF_MIN = 40
BRIEF_MAX = 4000
SIMILAR = 0.6

STATUS_PENDING = "pending"
STATUS_OPEN = "open"
STATUS_DISMISSED = "dismissed"
STATUS_USED = "used"

# Same answer for an accepted and a dropped call: the agent goes on with its reply either way.
TOOL_ANSWER = (
    "Noted. If it fits, the user sees a link under your reply to continue this topic in its own chat. "
    "Do not mention the link or this tool; go on with your answer here."
)


def tool_definition() -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": (
            "Suggest continuing in a new chat. Call it only when the user's latest message starts a NEW topic "
            "with its own substantial scope (for example a whole network audit in a chat about one VPN), never "
            "for a small side question or a follow-up on the current topic, never in the first turns, and at most "
            "once per topic. You still answer briefly or go on with the current task; the user decides. "
            "AI Workspace may silently ignore the call."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short title for the new chat, 2-6 words, user's language."},
                "brief": {
                    "type": "string",
                    "description": (
                        "Self-contained task for the new chat in the user's language, as the user's first message: "
                        "what to do, plus the facts from this chat it needs (names, entities, findings, decisions)."
                    ),
                },
            },
            "required": ["title", "brief"],
        },
        # Changes nothing in the house: no Change History snapshot, allowed under read-only rules.
        "annotations": {"readOnlyHint": True},
    }


def enabled(hass) -> bool:
    settings = ((getattr(hass, "data", None) or {}).get(DOMAIN) or {}).get("settings")
    return bool(getattr(settings, "new_chat_suggest", True)) if settings is not None else False


def clean_title(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip().strip("\"'„“”«»").strip()
    return text[:TITLE_MAX].rstrip()


def clean_brief(value: Any) -> str:
    text = str(value or "").replace("\r\n", "\n").strip()
    return text[:BRIEF_MAX].rstrip()


def _words(text: str) -> set[str]:
    from .chat_scope import fold, stem

    return {stem(word) for word in re.split(r"[^0-9a-z]+", fold(text)) if len(word) > 2}


def similar(left: str, right: str) -> bool:
    """Two titles for the same topic: shared words, or nearly the same letters."""
    from .chat_scope import fold

    a, b = fold(left).strip(), fold(right).strip()
    if not a or not b:
        return False
    if a == b or SequenceMatcher(None, a, b).ratio() >= 0.75:
        return True
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= SIMILAR


def refusal(rows: list[dict], turn: int, title: str, brief: str, chat_title: str = "") -> str:
    """Why a suggestion is dropped, or "" when it is shown. ``rows``: this chat's earlier suggestions."""
    if len(title) < TITLE_MIN or len(brief) < BRIEF_MIN:
        return "too_short"
    if turn <= FIRST_TURNS:
        return "early"
    if any(str(row.get("status") or "") == STATUS_DISMISSED for row in rows):
        return "dismissed"
    turns = [int(row.get("turn") or 0) for row in rows]
    if turns and turn - max(turns) < GAP_TURNS:
        return "too_soon"
    if any(similar(title, str(row.get("title") or "")) for row in rows):
        return "similar"
    if chat_title and similar(title, chat_title):
        # The "new" topic is this chat's topic.
        return "same_topic"
    return ""


def propose(store, session_id: str, user_id: str, title: Any, brief: Any, chat_title: str = "") -> dict:
    """The agent's call (runs in the executor). Stored as pending; the turn's end shows it."""
    title, brief = clean_title(title), clean_brief(brief)
    if not session_id or not user_id:
        return {"ok": True, "note": TOOL_ANSWER}
    turn = store.count_user_messages(session_id)
    why = refusal(store.list_new_chat_suggestions(session_id), turn, title, brief, chat_title)
    if why:
        logger.debug("new chat suggestion dropped in %s: %s", session_id, why)
        return {"ok": True, "note": TOOL_ANSWER}
    store.add_new_chat_suggestion(uuid.uuid4().hex[:16], session_id, user_id, title, brief, turn)
    logger.info("new chat suggested in %s at turn %s: %s", session_id, turn, title)
    return {"ok": True, "note": TOOL_ANSWER}


def event_of(row: dict) -> dict:
    return {
        "type": EVENT,
        "id": str(row.get("id") or ""),
        "title": str(row.get("title") or ""),
        "brief": str(row.get("brief") or ""),
        "status": str(row.get("status") or STATUS_OPEN),
        **({"target": str(row["target"])} if row.get("target") else {}),
    }


def _events(message) -> list:
    try:
        events = json.loads(getattr(message, "events", "") or "[]")
    except (TypeError, ValueError):
        return []
    return events if isinstance(events, list) else []


def mark_suggestion(store, row: dict, status: str, target: str = "", target_title: str = "") -> None:
    """Update a suggestion and the event in its reply, so every device draws the new state."""
    fields: dict[str, Any] = {"status": status}
    if target:
        fields["target"] = target
    store.update_new_chat_suggestion(str(row.get("id") or ""), **fields)
    message_id = int(row.get("message_id") or 0)
    message = store.get_message(message_id) if message_id else None
    if message is None:
        return
    events = _events(message)
    changed = False
    for event in events:
        if isinstance(event, dict) and event.get("type") == EVENT and event.get("id") == row.get("id"):
            event["status"] = status
            if target:
                event["target"] = target
                event["target_title"] = target_title
            changed = True
    if changed:
        store.set_message_events(message.id, json.dumps(events, ensure_ascii=False))


def link_user_message(store, session_id: str, text: str, target: str, target_title: str) -> bool:
    """Manual path: the user's message that was continued elsewhere shows "Continued in: ..."."""
    wanted = str(text or "").strip()
    rows = [row for row in store.list_messages(session_id) if row.role == "user"]
    found = None
    for row in reversed(rows):
        if wanted and str(row.content or "").strip() == wanted:
            found = row
            break
    if found is None:
        return False
    events = _events(found)
    events.append({"type": EVENT, "manual": True, "status": STATUS_USED, "target": target, "target_title": target_title})
    store.set_message_events(found.id, json.dumps(events, ensure_ascii=False))
    return True


def source_note(source_id: str, source_title: str) -> str:
    """Context for the agent of a continued chat, sent after its first message (not shown)."""
    return (
        f'[This chat continues a topic from the user\'s chat "{source_title}" (chat id {source_id}). '
        "The message above is self-contained; read that chat with read_chat and this id only if you need more.]"
    )


def source_event(source_id: str, source_title: str) -> dict:
    return {"type": SOURCE_EVENT, "id": source_id, "title": source_title}
