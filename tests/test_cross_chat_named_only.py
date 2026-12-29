"""Cross-chat excerpts only for a chat whose title is really named (1.6.8).

A message about the "Floating Chat" and its options got an excerpt from the chat "TV Licht geht
nicht an": the word "chat" was in it, and "Licht" was the only distinctive word of that title, so
the title counted as "named". The word "chat" alone never names a chat.
"""

from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import chat_scope as scope

_CHATS = [
    {"id": "current", "title": "Floating Chat Optionen", "updated_at": "2026-12-29T12"},
    {"id": "tv", "title": "TV Licht geht nicht an", "updated_at": "2026-12-29T11"},
    {"id": "water", "title": "Bewässerung Balkon", "updated_at": "2026-12-28T10"},
    {"id": "domain", "title": "Eigene Domain", "updated_at": "2026-12-27T10"},
    {"id": "media", "title": "Media Automation", "updated_at": "2026-12-26T10"},
    {"id": "media2", "title": "Media Player", "updated_at": "2026-12-25T10"},
]

REPORTED = (
    "In den AI-Workspace-Optionen kann man aktivieren, dass auch normale (Nicht-Admin-)Benutzer den "
    "Floating Chat bekommen. Kann ein Nicht-Admin z. B. \"Schalte Licht ein\" ausführen?"
)


class _Store:
    def list_sessions(self, user_id, query=""):
        return [SimpleNamespace(pinned=False, **chat) for chat in _CHATS]

    def list_messages(self, session_id):
        return [
            SimpleNamespace(id=1, role="user", content="Das Licht am TV geht nicht an", events="[]", created_at=""),
            SimpleNamespace(id=2, role="assistant", content="Die Szene TV schaltet das Licht.", events="[]", created_at=""),
        ]


@pytest.fixture(autouse=True)
def _fresh_cache():
    scope._BODY_CACHE.clear()
    scope._CACHE.clear()
    yield


def _picked(message, cross=False):
    return [chat["id"] for chat in scope.pick_other_chats(_Store(), "u1", "current", message, cross)]


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize(
    "message",
    [
        REPORTED,
        "Im Floating Chat geht das Licht nicht",
        "Floating Chat: Licht",
        "Der Chat ist langsam, bitte prüfen",
        "Schau mal im Chat, ob das Licht im Flur angeht",
        "Was haben wir im anderen Chat besprochen?",
        "Fass den letzten Chat zusammen",
        "Was war im Media chat?",  # two "Media" chats: no guess
    ],
)
def test_a_chat_word_without_a_named_title_gets_no_excerpt(message, cross) -> None:
    assert _picked(message, cross) == []
    assert scope.other_chat_context(_Store(), "u1", "current", message, cross) == ("", [])


@pytest.mark.parametrize(
    ("message", "chat"),
    [
        ("Was stand im Chat TV Licht geht nicht an?", "tv"),
        ("Im Chat zu TV Licht geht nicht an hatten wir die Szene", "tv"),
        ("Was stand im Bewässerungschat?", "water"),
        ("Was stand im Chat über die Bewässerung Balkon?", "water"),
        ("Was stand im Chat Eigene Domain?", "domain"),
        ("Schau im anderen Chat Eigene Domain nach", "domain"),
        ("Im Media Automation Chat lief das", "media"),
    ],
)
def test_a_named_title_still_picks_its_chat(message, chat) -> None:
    assert _picked(message) == [chat]


def test_a_single_topic_word_is_not_the_whole_title_for_cross_chat() -> None:
    # Cross chat (automatic, no chat word): "Licht" is not "TV Licht geht nicht an".
    chats = [{"id": "current", "title": "Neuer Chat"}, {"id": "tv", "title": "TV Licht geht nicht an"}]
    message = "Schalte bitte das Licht im Wohnzimmer ein und dimme es auf die Hälfte heute Abend"
    assert scope.related_chat(message, chats, "current") == []
    # The title itself still is.
    assert [c["id"] for c in scope.related_chat("TV Licht geht nicht an, was jetzt?", chats, "current")] == ["tv"]
    # A one-word title stays whole.
    chats = [{"id": "current", "title": "Neuer Chat"}, {"id": "s", "title": "Sellpy"}]
    assert [c["id"] for c in scope.related_chat("Wie lief der Verkauf bei Sellpy diese Woche?", chats, "current")] == ["s"]
