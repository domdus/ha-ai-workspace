"""Continue in a new chat: the agent's topic-shift suggestion and the manual path.

A chat agent calls ``suggest_new_chat(title, brief)`` when the user starts a new topic with its own
scope (in a Tailscale chat: "run a network audit"). It still answers here; the suggestion is extra.
The page shows "<title> – start its own chat" under the reply; a click opens a small confirm that creates
the new chat (same agent and model) with the brief, unchanged, as its first message. The new chat is
titled like every new chat (1.6.4b14); the agent's title only names the topic in the confirm.

Manual path (1.6.4b15): a button in every finished reply's row opens the same confirm; the page sends the
question and the reply (quoted) as the first message, and the reply shows "Continued in: ..." (link_reply).

Anti-spam is decided here, never by the model: no suggestion in a chat's first turns, at most one
per ``GAP_TURNS`` turns, never a second one with a similar title, none with an empty or too short
title or brief, and none at all in a chat where the user dismissed one. One global option turns it off.

The tool answer tells the truth (1.6.5b7, field case "Tailscale-Netze verbinden": a dropped call answered like
an accepted one, and the agent replied only "see the hint below" – there was none). Accepted: "Hint shown below
your answer." Dropped: no hint, do not mention one, do not call again, answer normally – nothing to retry.
When the user's latest message asks for a new chat itself, the timing and similarity limits do not apply
(only the length check and one suggestion per turn).

Existing chat (1.6.4b11): the agent may add ``existing_chat_id`` – a chat of the same user where it found
(list_chats, then read_chat) that the topic is already handled. The confirm then asks "Continue in
<that chat>?" first ("New chat" switches to the new-chat question): the brief goes there as the user's
message (queued or steered when a reply runs there).
An id that is not a chat of this user, or is the current chat, is dropped without a word: the suggestion
stays a plain new-chat one. The limits are the same.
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

# Accepted call: the hint is shown under the reply. The answer itself must still stand on its own.
TOOL_ANSWER = (
    "Hint shown below your answer. Nothing is created until the user clicks it. Still give your real short answer "
    "here; at most one short sentence in the user's language may point to the hint below. Never say the new chat "
    "already exists or was started, and do not name this tool."
)
# Dropped call (limits, option off, no chat): no hint. Says so plainly, without anything to retry.
TOOL_DROPPED = (
    "No hint will be shown. Do not mention a hint and do not call this tool again in this turn; answer normally."
)

# The user's own request for a new chat ("mach dafür einen neuen Chat auf", "start a new chat for this").
_ASKED = re.compile(
    r"\b(?:neu(?:e[nmrs]?)?|eigene[nmrs]?|separate[nmrs]?|extra|frische[nmrs]?)\s+(?:chat|unterhaltung|konversation)\b"
    r"|\b(?:new|separate|own|fresh)\s+(?:chat|conversation|thread)\b"
)


def tool_definition() -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": (
            "Suggest continuing in a new chat; call it in the same turn as your answer. Call it when the user's "
            "latest message starts a topic that does not belong to this chat (judge by the chat title and the recent "
            "messages; an unrelated topic in a long chat of 100+ turns is a strong signal) and either the topic has "
            "its own substantial scope (for example a whole network audit in a chat about one VPN) or your answer "
            "offers or leads to follow-up work on it (set up an integration, build an automation or dashboard, "
            "investigate something). Then keep the answer short and put the offered work into the brief. Always call "
            "it when the user asks for a new chat. Never for a pure one-off fact with no follow-up (for example the "
            "time in Tokyo) or a follow-up on the current topic, never in the first turns, and at most once per "
            "topic. It only shows a hint below your answer and the user decides: never say the new chat already "
            "exists or was started. The hint is additive: always give a real short answer to the user's message "
            "too and never reply with only a pointer to the hint; at most one short sentence pointing to the hint "
            "below, and only when the result says the hint is shown. If the result says no hint will be shown, do "
            "not mention one and do not call it again in this turn. "
            "If another chat already handles this topic (checked with read_chat), pass its id as existing_chat_id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Short name of the topic, 2-6 words, user's language (shown when the user is asked).",
                },
                "brief": {
                    "type": "string",
                    "description": (
                        "Self-contained task for the new chat in the user's language, as the user's first message: "
                        "what to do (including the follow-up work your answer offered), plus the facts from this chat "
                        "it needs (names, entities, findings, decisions)."
                    ),
                },
                "existing_chat_id": {
                    "type": "string",
                    "description": (
                        "Optional: id (from list_chats) of another chat of the user where this topic is already "
                        "handled. Only after read_chat showed that it really is (not just a similar title); never "
                        "the current chat. The brief is then also offered as the message for that chat."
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


def user_asked(text: Any) -> bool:
    """The user's message asks for a new (separate) chat itself."""
    from .chat_scope import fold

    return bool(_ASKED.search(fold(str(text or ""))))


def refusal(
    rows: list[dict], turn: int, title: str, brief: str, chat_title: str = "", asked: bool = False
) -> str:
    """Why a suggestion is dropped, or "" when it is shown. ``rows``: this chat's earlier suggestions.

    ``asked``: the user asked for a new chat in this turn – only the length check and one per turn remain.
    """
    if len(title) < TITLE_MIN or len(brief) < BRIEF_MIN:
        return "too_short"
    if asked:
        return "same_turn" if any(int(row.get("turn") or 0) == turn for row in rows) else ""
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


def existing_chat(store, user_id: str, session_id: str, existing_id: Any):
    """The existing chat a suggestion may point at, or None: a chat of this user, not the chat itself.

    A deleted chat is gone from the store, so it fails here too.
    """
    wanted = str(existing_id or "").strip()
    if not wanted or not user_id or wanted == str(session_id or ""):
        return None
    try:
        return store.get_session(user_id, wanted)
    except Exception:  # noqa: BLE001 - a broken id is just no existing chat
        return None


def propose(
    store, session_id: str, user_id: str, title: Any, brief: Any, chat_title: str = "", existing_id: Any = ""
) -> dict:
    """The agent's call (runs in the executor). Stored as pending; the turn's end shows it."""
    title, brief = clean_title(title), clean_brief(brief)
    if not session_id or not user_id:
        return dropped()
    turn = store.count_user_messages(session_id)
    asked = user_asked(store.last_user_message(session_id))
    why = refusal(store.list_new_chat_suggestions(session_id), turn, title, brief, chat_title, asked)
    if why:
        logger.debug("new chat suggestion dropped in %s: %s", session_id, why)
        return dropped()
    existing = existing_chat(store, user_id, session_id, existing_id)
    if existing_id and existing is None:
        logger.debug("new chat suggestion in %s: existing chat %r not usable, ignored", session_id, existing_id)
    store.add_new_chat_suggestion(
        uuid.uuid4().hex[:16], session_id, user_id, title, brief, turn, existing.id if existing else ""
    )
    logger.info(
        "new chat suggested in %s at turn %s: %s%s", session_id, turn, title, f" (existing {existing.id})" if existing else ""
    )
    return {"ok": True, "shown": True, "note": TOOL_ANSWER}


def dropped() -> dict:
    """The tool answer for a call that shows nothing."""
    return {"ok": True, "shown": False, "note": TOOL_DROPPED}


def event_of(row: dict, existing=None) -> dict:
    """The reply's event. ``existing``: the chat ``row["existing_id"]`` names (checked again by the caller)."""
    event = {
        "type": EVENT,
        "id": str(row.get("id") or ""),
        "title": str(row.get("title") or ""),
        "brief": str(row.get("brief") or ""),
        "status": str(row.get("status") or STATUS_OPEN),
        **({"target": str(row["target"])} if row.get("target") else {}),
    }
    if existing is not None:
        event["existing"] = {
            "id": str(existing.id),
            "title": str(getattr(existing, "title", "") or ""),
            "updated_at": str(getattr(existing, "updated_at", "") or ""),
        }
    return event


def existing_of(store, row: dict):
    """The still valid existing chat of a stored suggestion, or None."""
    return existing_chat(store, str(row.get("user_id") or ""), str(row.get("session_id") or ""), row.get("existing_id"))


def _events(message) -> list:
    try:
        events = json.loads(getattr(message, "events", "") or "[]")
    except (TypeError, ValueError):
        return []
    return events if isinstance(events, list) else []


def mark_suggestion(
    store, row: dict, status: str, target: str = "", target_title: str = "", existing: bool = False
) -> None:
    """Update a suggestion and the event in its reply, so every device draws the new state.

    ``existing``: it was continued in the existing chat it named, not in a new one.
    """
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
                if existing:
                    event["target_kind"] = "existing"
            changed = True
    if changed:
        store.set_message_events(message.id, json.dumps(events, ensure_ascii=False))


def link_reply(store, session_id: str, reply_id: Any, reply_text: str, target: str, target_title: str) -> bool:
    """Manual path (the button in a reply's row): that reply shows "Continued in: ...".

    ``reply_id``: the stored reply when the page knew it; else the reply that ends ``reply_text`` (a reply
    the page just finished has no id yet; the last part of a steered turn ends the joined text).
    """
    rows = [row for row in store.list_messages(session_id) if row.role == "assistant"]
    found = None
    wanted_id = str(reply_id or "").strip()
    if wanted_id:
        found = next((row for row in rows if str(row.id) == wanted_id), None)
    wanted = str(reply_text or "").strip()
    if found is None and wanted:
        for row in reversed(rows):
            content = str(row.content or "").strip()
            if content and (content == wanted or wanted.endswith(content) or content.endswith(wanted)):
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


def existing_note(source_id: str, source_title: str) -> str:
    """Context for the agent of an existing chat the user continued a topic in (not shown)."""
    return (
        f'[The user continues here a topic from the chat "{source_title}" (chat id {source_id}). '
        "The message above is self-contained; read that chat with read_chat and this id only if you need more.]"
    )


def source_event(source_id: str, source_title: str) -> dict:
    return {"type": SOURCE_EVENT, "id": source_id, "title": source_title}
