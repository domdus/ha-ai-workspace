"""Cross chat: automatic excerpts only on a strong match.

The messages below come from a real ~190-turn development chat ("AI Workspace") where nearly every
message got an unrelated excerpt. All of them must get none; the "Eigene Domain" one must still match.
"""

import json
from types import SimpleNamespace

import pytest

from custom_components.ai_workspace import chat_scope as scope

BOSGAME = "Der Bosgame M5 ist eine ganz andere Liga. Es ist ein Mini-PC mit AMD Ryzen AI Ma…"
MEDIA = "Für Download und Upload Werte auf Media haben wir glaube jetzt auch andere Quell…"


def _row(role, content, events=None, row_id=0):
    return SimpleNamespace(
        id=row_id, role=role, content=content, events=json.dumps(events or []), created_at="2026-12-06T10:00"
    )


_SESSIONS = [
    {"id": "current", "title": "AI Workspace", "updated_at": "2026-12-06T12"},
    {"id": "bosgame", "title": BOSGAME, "updated_at": "2026-12-06T11"},
    {"id": "media", "title": MEDIA, "updated_at": "2026-12-06T10"},
    {"id": "worker", "title": "Läuft der agent-worker", "updated_at": "2026-12-05T10"},
    {"id": "routine", "title": "Tagesroutine 21:40 Nachrichten", "updated_at": "2026-12-05T09"},
    {"id": "llama", "title": "Unterschied llama.cpp und Ollama", "updated_at": "2026-12-04T10"},
    {"id": "domain", "title": "Eigene Domain", "updated_at": "2026-11-30T10"},
    {"id": "water", "title": "Bewässerung Garten", "updated_at": "2026-11-20T10"},
    {"id": "srm", "title": "SRM Portfreigaben", "updated_at": "2026-11-18T10"},
]

_BODIES = {
    "bosgame": [
        ("user", "Lohnt sich der Bosgame M5 als Server für Home Assistant, Ollama und Piper?"),
        (
            "assistant",
            "Der Bosgame M5 ist eine ganz andere Liga. Unter Proxmox laufen HAOS als VM, Docker in einem "
            "LXC Container, dazu Ollama mit qwen und Piper/Whisper für Sprache. Status: läuft stabil.",
        ),
    ],
    "media": [
        ("user", "Woher kommen die Download und Upload Werte auf der Media Seite?"),
        ("assistant", "Aus dem Speedtest Sensor und der Fritzbox. Status der Quellen: beide liefern Werte."),
    ],
    "worker": [
        ("user", "Läuft der agent-worker noch? Status?"),
        ("assistant", "Ja, der Worker läuft, Cursor Agent ist verbunden, Hermes hat keine Jobs in der Queue."),
    ],
    "routine": [
        ("user", "Tagesroutine 21:40: die Nachrichten des Tages zusammenfassen"),
        ("assistant", "Erledigt: Nachrichten zusammengefasst, Hermes schickt sie um 21:40 aufs Handy."),
    ],
    "llama": [
        ("user", "Was ist der Unterschied zwischen llama.cpp und Ollama?"),
        ("assistant", "Ollama baut auf llama.cpp auf, lädt Modelle wie qwen automatisch und hat eine API."),
    ],
    "domain": [
        ("user", "Ich will eine eigene Domain für Home Assistant mit Zertifikat auf dem Router"),
        ("assistant", "Let's Encrypt Zertifikat per DNS Challenge auf dem Router, Portfreigabe 443."),
    ],
    "water": [("user", "Wie lange läuft Zone 1?"), ("assistant", "Zone 1 läuft 3 Minuten.")],
    "srm": [("user", "Welche Ports sind im SRM offen?"), ("assistant", "443 und 51820.")],
}

# The development chat itself: AI Workspace, cross chat, DOM, Hermes, worker, Ollama, Piper, status.
_DEV_CHAT = [
    ("user", "Die Auszüge aus anderen Chats im AI Workspace sind zu oft falsch."),
    ("assistant", "Ich schaue mir chat_scope.py an: das Scoring vergleicht nur Titelwörter."),
    ("user", "Hermes soll die Planung übernehmen, der Worker mit Cursor setzt um."),
    ("assistant", "Dann bekommt Hermes eine eigene Agent Config; Ollama mit qwen als lokales Modell wäre möglich."),
    ("user", "Und Piper für die Sprachausgabe, läuft das im Add-on?"),
    ("assistant", "Piper läuft als Wyoming Add-on. Das DOM wird bei langen Chats groß, wir laden deshalb paginiert."),
]


class _Store:
    def __init__(self, extra_current=()):
        self.reads = []
        self.messages = {
            chat_id: [_row(role, text, row_id=i) for i, (role, text) in enumerate(rows)]
            for chat_id, rows in _BODIES.items()
        }
        self.messages["current"] = [_row(role, text, row_id=i) for i, (role, text) in enumerate(_DEV_CHAT)]
        self.messages["current"].extend(extra_current)

    def list_sessions(self, user_id, query=""):
        return [SimpleNamespace(pinned=False, **item) for item in _SESSIONS]

    def list_messages(self, session_id):
        self.reads.append(session_id)
        return list(self.messages.get(session_id, []))


def _pick(message, store=None):
    store = store or _Store()
    note, chats = scope.other_chat_context(store, "u1", "current", message, cross=True)
    return [chat["id"] for chat in chats], note


@pytest.fixture(autouse=True)
def _fresh_cache():
    scope._BODY_CACHE.clear()
    scope._CACHE.clear()
    yield


FALSE_POSITIVES = [
    "Wo oder wie läuft eigentlich Piper meinte ich.",
    "Läuft Piper eigentlich auf dem Mini-PC oder als Add-on in einer anderen Liga von Container?",
    "Läuft das dann in Docker auf HAOS oder in einem LXC Container auf Proxmox? Oder besser direkt HAOS?",
    "Ja immer wieder status, status. Schau mal hier im anderen chat geht es auch nur noch mit status weiter.",
    "Mein Vorschlag: Hermes plant die Aufgabe und gibt das dem Worker (cursor agent) weiter, "
    "der setzt es im Repo um und meldet den Status zurück.",
    "Wie groß wird eigentlich das DOM bei langen Chats mit vielen Nachrichten? Hermes hatte bei 190 Turns "
    "schon Probleme beim Scrollen.",
    "Mein Vorschlag: lokal Ollama mit qwen3 als Modell nehmen und das in der agent config als Fallback "
    "für Hermes eintragen.",
    "Status?",
    "ja bitte",
    "Frage: geht das auch in der Beta vom AI Workspace für Home Assistant?",
]


@pytest.mark.parametrize("message", FALSE_POSITIVES)
def test_real_false_positives_get_no_excerpt(message) -> None:
    ids, note = _pick(message)
    assert ids == [] and note == ""


@pytest.mark.parametrize("message", FALSE_POSITIVES)
def test_false_positives_stay_out_even_without_the_dev_chat_history(message) -> None:
    store = _Store()
    store.messages["current"] = []
    assert _pick(message, store)[0] == []


def test_eigene_domain_still_matches() -> None:
    message = (
        "Das Zertifikat vom Router für die eigene Domain ist abgelaufen – wie erneuere ich das am besten "
        "mit Let's Encrypt?"
    )
    ids, note = _pick(message)
    assert ids == ["domain"]
    assert scope.CROSS_MARK in note and "DNS Challenge" in note


def test_explicitly_named_chat_wins_and_only_one_excerpt() -> None:
    # The llama.cpp title is in the message as well; the chat the user names is the one.
    ids, _ = _pick("Im Chat Eigene Domain stand doch was zum Unterschied zwischen llama.cpp und Ollama?")
    assert ids == ["domain"]
    ids, _ = _pick("Schau im anderen Chat Eigene Domain nach, wie das Zertifikat lief")
    assert ids == ["domain"]


def test_rare_name_of_a_title_is_enough() -> None:
    assert _pick("Welche Ports hatte ich im srm für WireGuard freigegeben?")[0] == ["srm"]


def test_no_repeat_within_the_last_turns() -> None:
    message = "Das Zertifikat vom Router für die eigene Domain ist abgelaufen, wie erneuere ich es?"
    event = scope.cross_chat_event("x", [{"id": "domain", "title": "Eigene Domain"}])
    earlier = [_row("user", "Router Zertifikat eigene Domain?", [event], 100), _row("assistant", "So geht's.", None, 101)]
    assert _pick(message, _Store(earlier))[0] == []
    # Long ago (more than 10 turns): attached again.
    later = earlier + [
        _row(role, "weiter", None, 102 + i) for i in range(2 * scope.CROSS_CHAT_REPEAT_TURNS) for role in ("user",)
    ]
    assert _pick(message, _Store(later))[0] == ["domain"]


def test_topic_of_the_current_chat_needs_no_other_chat() -> None:
    chats = [
        {"id": "current", "title": "Bewässerung Garten Zonen"},
        {"id": "water", "title": "Bewässerung Garten"},
    ]
    message = "Wie lange sollte die Bewässerung im Garten pro Zone laufen, wenn es heiß ist?"
    assert scope.related_chat(message, chats, "current") == []
    chats[0] = {"id": "current", "title": "Neuer Chat"}
    assert [c["id"] for c in scope.related_chat(message, chats, "current")] == ["water"]


def test_short_follow_up_needs_the_whole_title_or_a_name() -> None:
    chats = [{"id": "current", "title": "AI Workspace"}, {"id": "water", "title": "Bewässerung Garten Zonen"}]
    # Two of three title words in a short message: not enough.
    assert scope.related_chat("Bewässerung im Garten?", chats, "current") == []
    assert [c["id"] for c in scope.related_chat("Bewässerung Garten Zonen?", chats, "current")] == ["water"]


def test_generic_words_are_ignored() -> None:
    chats = [{"id": "current", "title": "Neuer Chat"}, {"id": "w", "title": "Agent Worker Status Frage"}]
    assert scope.related_chat("Agent Worker Status Frage bitte", chats, "current") == []
    assert scope._topic_words("Bitte den Chat Status vom Agent und Worker im AI Workspace prüfen") == []


def test_cross_chat_event_is_kept() -> None:
    _, note = _pick("Das Zertifikat vom Router für die eigene Domain ist abgelaufen, wie erneuere ich es?")
    event = scope.cross_chat_event(note, [{"id": "domain", "title": "Eigene Domain"}])
    assert event["type"] == "cross_chat" and event["chats"][0]["title"] == "Eigene Domain"
