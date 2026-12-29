from __future__ import annotations

import logging
import math
import re
import unicodedata
from difflib import SequenceMatcher

from .const import (
    CROSS_CHAT_BUDGET,
    CROSS_CHAT_MESSAGE_CAP,
    CROSS_CHAT_AUTO_MIN_SCORE,
    CROSS_CHAT_BODY_CHARS,
    CROSS_CHAT_BODY_ROWS,
    CROSS_CHAT_NAMED_MIN_SCORE,
    CROSS_CHAT_REPEAT_TURNS,
    CROSS_CHAT_REPLY_CAP,
    CROSS_CHAT_SHORT_WORDS,
    CROSS_CHAT_SUMMARY_CHARS,
    TOKEN_MODE_OFF,
)
from .context import DIGEST_LEAD, Turn, _events, _failed_reply, as_transcript, digest, history_for

logger = logging.getLogger(__name__)

# Words that say the user means another chat. Compounds ending in one of the suffixes count too
# ("Bewässerungschat", "Bewässerungs-Chat", "Börsenverlauf").
_CUE_WORDS = frozenset(
    {
        "chat",
        "chats",
        "conversation",
        "conversations",
        "unterhaltung",
        "unterhaltungen",
        "gespraech",
        "gespraeche",
        "frueher",
        "vorher",
        "verlauf",
        "thread",
        "threads",
        "talk",
    }
)
_CUE_SUFFIXES = ("chats", "chat", "verlauf", "thread", "unterhaltung", "gespraech")
_WEAK_CUES = frozenset({"verlauf"})
_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "æ": "ae", "ø": "oe", "œ": "oe"})
_STOP = frozenset(
    {
        "about",
        "aber",
        "alle",
        "alles",
        "also",
        "another",
        "auch",
        "auf",
        "aus",
        "bitte",
        "chat",
        "chats",
        "conversation",
        "conversations",
        "damit",
        "dann",
        "dar",
        "daraus",
        "darin",
        "darueber",
        "dass",
        "davon",
        "dazu",
        "dem",
        "den",
        "der",
        "des",
        "die",
        "dies",
        "diese",
        "diesem",
        "diesen",
        "dieser",
        "dort",
        "eine",
        "einem",
        "einen",
        "einer",
        "eines",
        "erstell",
        "erstelle",
        "from",
        "fuer",
        "gemacht",
        "gesagt",
        "gespraech",
        "gespraeche",
        "geht",
        "gib",
        "gibt",
        "haben",
        "hast",
        "hatten",
        "have",
        "hier",
        "just",
        "kann",
        "kannst",
        "know",
        "last",
        "letzte",
        "letzten",
        "letzter",
        "like",
        "list",
        "liste",
        "mach",
        "mache",
        "machen",
        "make",
        "mal",
        "mehr",
        "mein",
        "meine",
        "meinem",
        "mit",
        "nach",
        "neue",
        "neuen",
        "neuer",
        "neues",
        "new",
        "nicht",
        "noch",
        "nochmal",
        "other",
        "please",
        "schau",
        "schaue",
        "schreib",
        "sein",
        "show",
        "sind",
        "table",
        "tabelle",
        "tabellen",
        "that",
        "the",
        "them",
        "there",
        "this",
        "ueber",
        "und",
        "uns",
        "unser",
        "unsere",
        "unserem",
        "unseren",
        "unterhaltung",
        "verlauf",
        "vom",
        "von",
        "vorher",
        "frueher",
        "war",
        "waren",
        "was",
        "what",
        "when",
        "where",
        "wie",
        "wir",
        "wissen",
        "with",
        "wurde",
        "your",
        "zeig",
        "zeige",
        "zum",
        "zur",
        "thread",
        "talk",
        # "im anderen Chat" names no chat: never a title word next to the cue.
        "ander",
        "andere",
        "anderen",
        "anderer",
        "anderes",
        "eigentlich",
    }
)
# Automatic excerpts (Cross chat) ignore these as well: words of the chat UI, of AI Workspace itself
# and everyday words that say nothing about a topic. Folded (umlauts as ae/oe/ue/ss).
_GENERIC = frozenset(
    """
    chat chats chatten agent agents agenten worker workers status stati frage fragen question questions
    bitte please danke thanks thank ai ki workspace home assistant assistent assistenten ha beta alpha
    version versionen release update updates nachricht nachrichten message messages antwort antworten
    answer answers reply replies problem probleme problems fehler error errors issue issues test tests
    testen tested laeuft laufen lief running runs run works work working funktioniert funktionieren
    geht gehen ging machen macht gemacht immer wieder weiter jetzt schon gerade heute gestern morgen
    today yesterday tomorrow ganz ganze gut gute guter good better besser beste neu alt old andere
    vorschlag vorschlaege idee ideen idea ideas suggestion suggest sehen siehe schau schauen look check
    checken pruefen pruef glaube glaub denke denk think meinte meine meinst meinen meint mean meant
    sollte sollten should would wuerde wuerden koennte koennten could wird werden will haben sein
    oder wenn weil aber nur sehr viel viele vielen lang lange langen langer kurz kurze gross grosse
    groesse klein kleine setup config konfig konfiguration einstellung einstellungen settings setting
    option optionen options sache sachen ding dinge teil teile weniger liste list tool tools model
    models modell modelle seite page browser button panel sidebar verlauf unterhaltung zusammen plan
    beispiel example user nutzer benutzer system prompt prompts turn turns runde runden okay prima
    super klar genau stimmt richtig falsch einfach direkt sofort nochmal mehrmals warum wieso weshalb
    why because yes nein sowie bzw etwa eben halt doch einfach wohl selbst schreiben schreibt
    zeigen zeigt sagen sagt sagte said says tell erklaer erklaeren explain hilfe help brauche brauchen
    need needs want wollen moechte gerne kannst koennen can cant cannot dont does dies dieses diesem
    those these some many much more most also auch even still again here hier dort there where wo
    which welche welcher welches dass weiss wissen know known sure sicher vielleicht maybe perhaps
    passt passen mehr thing things stuff etwas nichts alles something nothing everything
    discuter question bonjour merci salut svp statut pregunta gracias hola estado domanda grazie
    stato ciao vraag dank bedankt alsjeblieft vraagje fraga tack hej pytanie dziekuje prosze dotaz
    prosim dekuji stav
    """.split()
) | {"чат", "статус", "вопрос", "пожалуиста", "спасибо", "сообщение", "агент"}
# Acronyms and names that say nothing about which chat is meant.
_GENERIC_IDENTS = frozenset(
    "ai ki ha ui ux api url urls http https json yaml html css js llm llms mcp pc ok tts stt id ids "
    "faq pdf png jpg gpu cpu ram ssd usb wlan wifi lan".split()
)
# Read words that make "im anderen Chat" a request to read it ("Was stand im anderen Chat?").
_READ_WORDS = frozenset(
    """
    stand steht stehen standen war waren besprochen gesagt geschrieben zusammen zusammenfassen
    zusammenfassung fass lies lese lesen nachlesen said discussed wrote written read summarize
    summarise summary
    """.split()
)
# An entity_id, a file or tool name, an automation name, an acronym written in capitals, a word
# with a digit ("M5", "qwen3"): names that are rare enough to point at one chat by themselves.
_IDENT = re.compile(
    r"(?<![\w.])[A-Za-z][A-Za-z0-9]*(?:[._][A-Za-z0-9]+)+(?![\w])"
    r"|\b[A-Z][A-Z0-9]{2,7}\b"
    r"|\b[A-Za-z]+[0-9][A-Za-z0-9]*\b"
)
# Little words allowed between a title word and "chat" ("im Chat über Bewässerung").
_FILLER = frozenset(
    {
        "im", "in", "dem", "der", "den", "die", "das", "des", "zum", "zur", "zu", "ueber", "von", "vom",
        "about", "on", "the", "our", "my", "of", "unserem", "unseren", "meinem", "meinen",
    }
)
_NEIGHBOR = re.compile(
    r"\b(?:anderen|andere|vorigen|vorherigen|letzten|alten|previous|last|other|earlier)\s+"
    r"(?:chat|unterhaltung|gespraech|conversation|thread)\b"
)
_PLACEHOLDERS = frozenset({"", "new chat", "neuer chat"})
_FUZZY = 0.85
_COMPOUND_MIN = 5
CROSS_MARK = "=== Read-only excerpt from another chat ==="
CROSS_EVENT = "cross_chat"
# Messages AI Workspace writes itself: job notices (job_followup.py), the first message of a chat
# continued in the background (new_chat.py), steered messages (steer.py). They never get an
# excerpt from another chat, neither a new one nor one carried over from an earlier turn.
SYSTEM_TURN_EVENTS = frozenset({"job_notice", "source_chat", "steer"})
# The message the next agent gets when Fallback hands a turn over (fallback.handoff_prompt).
HANDOFF_HEAD = "[Agent handoff]"
# Shorter messages without a chat word ("Status?", "weiter", "ja bitte") never get an excerpt.
CROSS_CHAT_MIN_WORDS = 3
_HANDOFF_BUDGET = 100000
HANDOFF_LEAD = (
    "This is the same Home Assistant chat. AI Workspace already shows these turns; "
    "the transcript below is the source of truth. Continue from it. "
    "Do not greet as if this is a new chat, do not say the chat was empty, "
    "and do not ask the user to paste earlier messages. "
    "If they ask what you talked about, summarize this transcript. "
    "If the user says to go ahead, do the last thing you offered."
)
_HANDOFF_LEAD = HANDOFF_LEAD


def fold(text: str) -> str:
    """Lowercase, umlauts as ae/oe/ue/ss, other accents dropped."""
    lowered = str(text or "").casefold().translate(_FOLD)
    return "".join(ch for ch in unicodedata.normalize("NFKD", lowered) if not unicodedata.combining(ch))


def stem(word: str) -> str:
    """Strip a German plural or joint ending (-en, -s, -e, -n) while a usable word is left."""
    for ending in ("en", "s", "e", "n"):
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


_STOP_STEMS = frozenset(stem(word) for word in _STOP)
_GENERIC_STEMS = frozenset(stem(word) for word in _GENERIC | _STOP)


def _split_cue(token: str) -> tuple[str, str]:
    """'bewaesserungschat' -> ('bewaesserungs', 'chat'). The cue is 'chat', 'verlauf' (weak) or ''."""
    if token in _CUE_WORDS:
        return "", _cue_kind(token)
    for suffix in _CUE_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            return token[: -len(suffix)], _cue_kind(suffix)
    return token, ""


def _cue_kind(word: str) -> str:
    # "Verlauf" is also an entity's history in Home Assistant, so alone it is only a weak hint.
    return "verlauf" if word in _WEAK_CUES else "chat"


def _tokens(text: str) -> list[tuple[str, bool]]:
    """Folded words in order, each with a flag that it is (or ends in) a chat cue.

    A compound like "bewaesserungschat" gives the word part and then a cue.
    """
    found: list[tuple[str, bool]] = []
    for raw in _TOKEN.findall(fold(text)):
        word, cue = _split_cue(raw)
        if word:
            found.append((word, False))
        if cue:
            found.append((cue, True))
    return found


def mentions_chat(message: str) -> bool:
    return any(cue for _, cue in _tokens(message))


def _names_chat(message: str) -> bool:
    """A real chat word ("chat", "Unterhaltung", "thread"), not only "Verlauf"."""
    return any(cue and word == "chat" for word, cue in _tokens(message))


def _content_words(text: str) -> list[str]:
    kept = []
    for word, cue in _tokens(text):
        if cue or len(word) < 4 or word.isdigit() or word in _STOP:
            continue
        stemmed = stem(word)
        if stemmed not in _STOP_STEMS:
            kept.append(stemmed)
    return kept


def _same(asked: str, title_word: str) -> float:
    """1.0 for the same word, a bit less for a typo or a compound, 0 for no match."""
    if asked == title_word:
        return 1.0
    if len(asked) >= _COMPOUND_MIN and len(title_word) >= _COMPOUND_MIN:
        if SequenceMatcher(None, asked, title_word).ratio() >= _FUZZY:
            return 0.95
    if len(title_word) >= _COMPOUND_MIN and len(asked) > len(title_word):
        # Compounds: "gartenbewaesserung", "bewaesserungsplan".
        if asked.startswith(title_word) or asked.endswith(title_word):
            return 0.9
    return 0.0


def _best(asked: list[str], title_word: str) -> float:
    return max((_same(word, title_word) for word in asked), default=0.0)


def _title_words(title: str) -> list[str]:
    words = _content_words(title)
    if words:
        return words
    # A title of only common words ("Neue Tabelle") still matches by those words.
    return [stem(word) for word, cue in _tokens(title) if not cue and len(word) >= 3]


def _weights(chats: list[dict]) -> dict[str, float]:
    """Rarer title words weigh more: a word in every title says little about which chat is meant."""
    counts: dict[str, int] = {}
    for chat in chats:
        for word in set(_title_words(str(chat.get("title") or ""))):
            counts[word] = counts.get(word, 0) + 1
    total = max(1, len(chats))
    return {word: 1.0 + math.log(total / count) for word, count in counts.items()}


def _near_cue(tokens: list[tuple[str, bool]]) -> list[str]:
    """Stemmed words right before or after a chat cue, skipping little words like "im" or "über"."""
    near: list[str] = []
    for index, (_, cue) in enumerate(tokens):
        if not cue:
            continue
        for step in (-1, 1):
            pos = index + step
            skipped = 0
            while 0 <= pos < len(tokens) and tokens[pos][0] in _FILLER and skipped < 2:
                pos += step
                skipped += 1
            if 0 <= pos < len(tokens) and not tokens[pos][1]:
                near.append(stem(tokens[pos][0]))
    return near


def score_title(message: str, title: str, weights: dict[str, float] | None = None) -> float:
    """How surely the message means the chat with this title. 0 when it does not.

    Whole title in the message (100+) > a title word right next to "chat" (60-80) >
    weighted share of shared words (up to 50).
    """
    words = _title_words(title)
    if not words:
        return 0.0
    tokens = _tokens(message)
    asked = [stem(word) for word, cue in tokens if not cue and len(word) >= 3]
    if not asked:
        return 0.0
    hits = [_best(asked, word) for word in words]
    near = _near_cue(tokens)
    beside = bool(near) and any(_best(near, word) for word in words)
    if all(hits):
        # Whole title, in any spelling. Exact spellings and longer titles first; the title right
        # next to "chat" before another title that is only somewhere in the message.
        return 100.0 + min(len(words), 5) + 2 * (sum(hits) / len(hits) - 1) + (20.0 if beside else 0.0)
    weights = weights or {}
    total = sum(weights.get(word, 1.0) for word in words)
    shared = sum(weights.get(word, 1.0) * hit for word, hit in zip(words, hits))
    share = shared / total if total else 0.0
    if beside:
        return 60.0 + 20.0 * share
    return 50.0 * share


def _candidates(chats: list[dict], current_id: str) -> list[dict]:
    found = []
    for chat in chats:
        if str(chat.get("id") or "") == current_id:
            continue
        title = str(chat.get("title") or "").strip()
        if title.casefold() in _PLACEHOLDERS:
            continue
        found.append(chat)
    return found


def _word_is(asked: str, title_word: str) -> bool:
    """The same word in any spelling the title matching allows (umlauts, plural, a typo)."""
    if asked == title_word:
        return True
    a, b = stem(asked), stem(title_word)
    if a == b:
        return True
    return len(a) >= _COMPOUND_MIN and len(b) >= _COMPOUND_MIN and _same(a, b) > 0


def _title_seq(title: str) -> list[str]:
    """Every word of a title in order (little words too), without chat words."""
    return [word for word, cue in _tokens(title) if not cue]


def _run(words: list[str], start: int, seq: list[str]) -> bool:
    if start < 0 or start + len(seq) > len(words) or not seq:
        return False
    return all(_word_is(words[start + i], part) for i, part in enumerate(seq))


def _contains_title(words: list[str], seq: list[str]) -> bool:
    """The whole title, word for word and in its order, somewhere in the message."""
    return any(_run(words, start, seq) for start in range(len(words) - len(seq) + 1))


def _distinct_words(title: str) -> list[str]:
    """Title words that can name a chat by themselves next to "chat" (no little or everyday words)."""
    return [word for word in _title_words(title) if len(word) >= 4 and word not in _GENERIC_STEMS]


def _naming(tokens: list[tuple[str, bool]], title: str, weights: dict[str, float]) -> float:
    """How clearly the message names this chat; 0 when it does not.

    * The whole title right next to a chat word: "im Bewässerungschat", "im Chat Eigene Domain",
      "im Verlauf Temperatur Sensoren" (120+).
    * The whole title, word for word and in order, elsewhere in a message with a chat word, when the
      title has two words or more ("Was stand im Chat zu TV Licht geht nicht an?") (100+).
    * A distinctive title word right before "chat": "im Media chat" for "Media Automation" (60-80).
      Not with only "Verlauf", which in Home Assistant is mostly an entity's history.

    A title word somewhere in the message is never enough, also not when it is the title's only
    distinctive word: "Floating Chat … Licht" does not name "TV Licht geht nicht an".
    """
    seq = _title_seq(title)
    if not seq or not _title_words(title):
        return 0.0
    words = [word for word, cue in tokens if not cue]
    # Positions in ``words`` right before and after each chat word, past little words.
    best = 0.0
    index = 0
    for word, cue in tokens:
        if not cue:
            index += 1
            continue
        strong = word == "chat"
        before = index - 1
        skipped = 0
        while before >= 0 and words[before] in _FILLER and skipped < 2:
            before -= 1
            skipped += 1
        after = index
        skipped = 0
        while after < len(words) and words[after] in _FILLER and skipped < 2:
            after += 1
            skipped += 1
        if _run(words, before - len(seq) + 1, seq) or _run(words, after, seq):
            best = max(best, 120.0 + min(len(seq), 5))
        elif strong and 0 <= before < len(words):
            distinct = _distinct_words(title)
            hit = [part for part in distinct if _word_is(words[before], part)]
            if hit:
                total = sum(weights.get(part, 1.0) for part in _title_words(title)) or 1.0
                share = sum(weights.get(part, 1.0) for part in hit) / total
                best = max(best, 60.0 + 20.0 * min(1.0, share))
    if best < 100.0 and len(seq) >= 2 and _contains_title(words, seq):
        best = max(best, 100.0 + min(len(seq), 5))
    return best


def named_chat(message: str, chats: list[dict], current_id: str) -> list[dict]:
    """The chat the message names ("im Bewässerungschat", "im Chat Eigene Domain"), at most one.

    Needs a chat word and the chat's title (_naming); the word "chat" alone never names a chat.
    Only a clear winner counts: when two chats are named equally well, none is (no guess by
    pinned or recent chats), and the agent can still look with list_chats / read_chat.
    """
    if not mentions_chat(message):
        return []
    candidates = _candidates(chats, current_id)
    if not candidates:
        return []
    weights = _weights(candidates)
    tokens = _tokens(message)
    scored = []
    for order, chat in enumerate(candidates):
        value = _naming(tokens, str(chat.get("title") or ""), weights)
        if value >= CROSS_CHAT_NAMED_MIN_SCORE:
            scored.append((value, order, chat))
    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[1]))
    if len(scored) > 1 and scored[1][0] == scored[0][0]:
        logger.debug(
            "named chat skipped: %r and %r fit the same way", scored[0][2].get("title"), scored[1][2].get("title")
        )
        return []
    return [scored[0][2]]


# --- automatic excerpts (Cross chat) ------------------------------------------------------------


def _idents(text: str) -> set[str]:
    """Names in the original spelling (entity_ids, files, "SRM", "M5"), folded."""
    found = set()
    for raw in _IDENT.findall(str(text or "")):
        word = fold(raw).strip("._")
        if word in _GENERIC_IDENTS or word in _GENERIC:
            continue
        if ("." in word or "_" in word) and len(word) < 5:
            continue  # "z.B", "u.a"
        found.add(word)
    return found


def _topic_words(text: str) -> list[str]:
    """Stemmed words that can carry a topic: no UI, meta or everyday words, none shorter than 4."""
    kept: list[str] = []
    for word, cue in _tokens(text):
        if cue or len(word) < 4 or any(ch.isdigit() for ch in word):
            continue
        if word in _GENERIC or word in _STOP:
            continue
        stemmed = stem(word)
        if stemmed in _GENERIC_STEMS or stemmed in kept:
            continue
        kept.append(stemmed)
    return kept


def _title_hits(asked: list[str], terms: list[str]) -> list[str]:
    """Title words the message has; each word of the message counts for one title word only.

    "ollama" in the message is "ollama" in the title, not also "llama".
    """
    used: set[str] = set()
    hits: list[str] = []
    for term in terms:
        if term in asked and term not in used:
            used.add(term)
            hits.append(term)
    for term in terms:
        if term in hits:
            continue
        for word in asked:
            if word not in used and _same(word, term):
                used.add(word)
                hits.append(term)
                break
    return hits


def _body_words(rows) -> set[str]:
    words: set[str] = set()
    for row in rows or []:
        role = str(getattr(row, "role", "") or "")
        if role not in {"user", "assistant"}:
            continue
        text = str(getattr(row, "content", "") or "")[:CROSS_CHAT_BODY_CHARS]
        words.update(word for word in _topic_words(text) if len(word) >= 5)
        words.update(_idents(text))
    return words


class _Probe:
    """One chat measured against the message: title words, names and (when read) recent content."""

    def __init__(
        self, title: str, asked: list[str], names: set[str], common: set[str], words=(), seq=None
    ) -> None:
        self.terms = _topic_words(title)
        self.distinct = [term for term in self.terms if term not in common]
        self.hits = [term for term in _title_hits(asked, self.terms) if term not in common]
        # A name the title spells in capitals or with a digit ("SRM", "M5"), in any case in the message.
        self.names = _idents(title) & (set(names) | set(words))
        self.whole = bool(self.distinct) and len(_title_hits(asked, self.terms)) == len(self.terms)
        if self.whole and len(self.terms) == 1 and len(self.terms[0]) < 5:
            self.whole = False
        if self.whole and len(self.terms) == 1 and len(_title_seq(title)) > 1:
            # "TV Licht geht nicht an" has one topic word: "Licht" in a message is not that title.
            # Only the title itself, word for word, still counts as the whole title.
            self.whole = _contains_title(list(seq or ()), _title_seq(title))
        self.body = 0

    def read(self, body: set[str], asked: list[str], names: set[str]) -> None:
        extra = {word for word in asked if len(word) >= 5 and word not in self.hits}
        self.body = len(extra & body) + len((names - self.names) & body)

    def possible(self) -> bool:
        return self.whole or bool(self.names) or len(self.hits) >= max(2, math.ceil(len(self.terms) * 0.4))

    def strength(self, long: bool) -> float:
        """0 unless the match is strong: the whole title, a name, or several distinctive words."""
        if self.whole:
            return 100.0 + min(len(self.terms), 5)
        if self.names:
            return 90.0 + min(len(self.names), 5)
        need = max(2, math.ceil(len(self.terms) * 0.4))
        if long and len(self.hits) >= need and len(self.hits) + self.body >= 3:
            return 70.0 + 5 * min(len(self.hits), 3) + min(self.body, 5)
        return 0.0

    def topic(self) -> float:
        """How much of the message is this chat's topic; compares a candidate with the current chat."""
        return 15.0 * len(self.hits) + 15.0 * len(self.names) + 2.0 * min(self.body, 8)


def _common_terms(chats: list[dict]) -> set[str]:
    """Title words in many titles say little about which chat is meant."""
    counts: dict[str, int] = {}
    for chat in chats:
        for term in set(_topic_words(str(chat.get("title") or ""))):
            counts[term] = counts.get(term, 0) + 1
    limit = max(2, len(chats) // 10)
    return {term for term, count in counts.items() if count > limit}


def _recent_ids(rows) -> set[str]:
    """Chats whose excerpt came with one of these messages."""
    ids: set[str] = set()
    for row in rows or []:
        if str(getattr(row, "role", "") or "") != "user":
            continue
        for item in _events(row):
            if isinstance(item, dict) and item.get("type") == CROSS_EVENT:
                ids.update(str(chat.get("id") or "") for chat in item.get("chats") or [] if isinstance(chat, dict))
    return ids


def related_chat(
    message: str,
    chats: list[dict],
    current_id: str,
    *,
    current_rows=None,
    body_of=None,
) -> list[dict]:
    """The other chat this message is clearly about, without naming it (Cross chat). At most one.

    Strong matches only: the whole title, a rare name of its title ("SRM", "sensor.dmzn_speed",
    "M5"), or – in a longer message – several distinctive title words plus its recent content.
    Nothing for short follow-ups, for a topic the current chat has as much as the candidate,
    or for a chat whose excerpt already came within the last turns.
    """
    asked = _topic_words(message)
    names = _idents(message)
    if not asked and not names:
        return []
    long = len(asked) + len(names) >= CROSS_CHAT_SHORT_WORDS
    seq = [word for word, cue in _tokens(message) if not cue]
    words = set(seq)
    candidates = _candidates(chats, current_id)
    if not candidates:
        return []
    common = _common_terms(candidates)
    scored = []
    for order, chat in enumerate(candidates):
        probe = _Probe(str(chat.get("title") or ""), asked, names, common, words, seq)
        if not probe.distinct and not probe.names:
            continue  # "Läuft der agent-worker": no word of the title says what it is about
        if not probe.possible():
            continue
        if body_of is not None:
            probe.read(_cached_body(chat, body_of), asked, names)
        value = probe.strength(long)
        if value >= CROSS_CHAT_AUTO_MIN_SCORE:
            scored.append((value, order, chat, probe))
    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[1]))
    value, _, chat, probe = scored[0]
    if len(scored) > 1 and scored[1][0] == value:
        # Two chats fit the same way: no guess.
        logger.debug("cross-chat skipped: tie between %r and %r", chat.get("title"), scored[1][2].get("title"))
        return []
    current = next((item for item in chats if str(item.get("id") or "") == current_id), None)
    rows = list(current_rows or [])
    own = _Probe(str((current or {}).get("title") or ""), asked, names, set(), words, seq)
    if rows:
        own.read(_body_words(rows[-CROSS_CHAT_BODY_ROWS:]), asked, names)
    if own.topic() >= probe.topic():
        logger.debug("cross-chat skipped: the current chat has this topic (%r)", chat.get("title"))
        return []
    if str(chat.get("id") or "") in _recent_ids(rows[-2 * CROSS_CHAT_REPEAT_TURNS :]):
        logger.debug("cross-chat skipped: %r was attached within the last turns", chat.get("title"))
        return []
    return [chat]


_BODY_CACHE: dict[tuple, set[str]] = {}
_BODY_CACHE_SIZE = 128


def _cached_body(chat: dict, body_of) -> set[str]:
    key = (str(chat.get("id") or ""), str(chat.get("updated_at") or ""))
    if key in _BODY_CACHE:
        return _BODY_CACHE[key]
    try:
        words = _body_words(body_of(chat))
    except Exception:  # noqa: BLE001 - a missing chat only means no content to compare
        words = set()
    if len(_BODY_CACHE) >= _BODY_CACHE_SIZE:
        _BODY_CACHE.pop(next(iter(_BODY_CACHE)))
    _BODY_CACHE[key] = words
    return words


def matching_chats(
    message: str,
    chats: list[dict],
    current_id: str,
    cross: bool = False,
    *,
    current_rows=None,
    body_of=None,
) -> list[dict]:
    """The other chat this message means, at most one: a named chat first, then (Cross chat) a related one."""
    named = named_chat(message, chats, current_id)
    if named or not cross:
        return named
    return related_chat(message, chats, current_id, current_rows=current_rows, body_of=body_of)


def neighbor_chat(message: str, chats: list[dict], current_id: str) -> dict | None:
    """'Was stand im anderen/vorigen Chat?' without a title: the most recently updated other chat.

    Only when the message asks to read it; "im anderen Chat geht es auch nur mit Status weiter"
    tells something and needs no excerpt.
    """
    folded = fold(message)
    if not _NEIGHBOR.search(folded):
        return None
    if not any(word in _READ_WORDS for word, _ in _tokens(message)):
        return None
    others = _candidates(chats, current_id)
    if not others:
        return None
    return max(others, key=lambda chat: str(chat.get("updated_at") or ""))


def split_cross_note(text: str) -> tuple[str, str]:
    """The message and the excerpt after it, so clipping a long message never cuts the excerpt."""
    raw = str(text or "")
    at = raw.find(f"\n\n{CROSS_MARK}")
    if at < 0:
        return raw, ""
    return raw[:at], raw[at + 2 :]


def clip_keeping_excerpt(text: str, limit: int, clip=None) -> str:
    body, note = split_cross_note(text)
    if clip is None:
        body = body[:limit]
    else:
        body = clip(body, limit)
    return f"{body}\n\n{note}" if note else body


def _lines_upto(text: str, limit: int) -> tuple[str, bool]:
    """The start of a text up to ``limit`` characters, cut only at a line end."""
    if len(text) <= limit:
        return text, False
    cut = text.rfind("\n", 0, limit + 1)
    if cut < limit // 3:
        # One long line: cut at a word instead.
        cut = text.rfind(" ", 0, limit + 1)
    if cut <= 0:
        cut = limit
    return text[:cut].rstrip(), True


def _chat_turns(rows) -> list[Turn]:
    turns = []
    for row in rows or []:
        if isinstance(row, (tuple, list)):
            role, content = str(row[0] or ""), str(row[1] or "")
            events: list = []
        else:
            role = str(getattr(row, "role", "") or "")
            content = str(getattr(row, "content", "") or "")
            events = _events(row)
        content = content.strip()
        if role not in {"user", "assistant"} or not content:
            continue
        if _failed_reply(role, content, events):
            continue
        turns.append(Turn(role, content, "", None))
    return turns


def chat_excerpt(
    title: str,
    rows,
    *,
    budget: int = CROSS_CHAT_BUDGET,
    reply_cap: int = CROSS_CHAT_REPLY_CAP,
    message_cap: int = CROSS_CHAT_MESSAGE_CAP,
    last_n: int = 0,
    chat_id: str = "",
    updated_at: str = "",
) -> str:
    """Newest messages first into the budget, shown oldest to newest, plus a summary of the rest.

    Line breaks stay, so tables and code arrive intact; long messages are cut at a line end.
    """
    turns = _chat_turns(rows)
    if not turns:
        return ""
    name = " ".join(str(title or "").split())[:80] or "Untitled"
    head = f'{CROSS_MARK}\nRead-only excerpt from the chat "{name}"'
    facts = [f"{len(turns)} message(s)"]
    if updated_at:
        facts.append(f"last updated {str(updated_at)[:16].replace('T', ' ')} UTC")
    if chat_id:
        facts.append(f"id {chat_id}")
    head = (
        f"{head} ({', '.join(facts)}). Use it only to answer this question. Do not change that chat. "
        "Use read_chat for more of it."
    )
    room = max(400, int(budget) - len(head) - 2)
    summary_room = min(CROSS_CHAT_SUMMARY_CHARS, room // 6)
    room -= summary_room
    kept: list[str] = []
    newest_reply = True
    used = 0
    pool = turns[-last_n:] if last_n and last_n > 0 else turns
    taken = 0
    for turn in reversed(pool):
        label = "User" if turn.role == "user" else "Assistant"
        cap = message_cap
        if turn.role == "assistant" and newest_reply:
            cap = reply_cap
            newest_reply = False
        left = room - used - len(label) - 4
        if left < 200 and kept:
            break
        body, cut = _lines_upto(turn.text, max(200, min(cap, left)))
        if cut:
            body = f"{body}\n[gekürzt]"
        block = f"{label}: {body}"
        kept.append(block)
        used += len(block) + 2
        taken += 1
        if cut and len(turn.text) > left:
            break
    kept.reverse()
    older = turns[: len(turns) - taken]
    parts = [head]
    if older:
        summary = digest(older, summary_room) if summary_room > 80 else ""
        if summary:
            parts.append(summary.replace(DIGEST_LEAD, "Summary of the older messages in that chat:", 1))
        parts.append(f"[… {len(older)} ältere Nachrichten ausgelassen]")
    parts.extend(kept)
    return "\n\n".join(parts)


def excerpt_for(chats: list[dict], budget: int = CROSS_CHAT_BUDGET) -> str:
    """Excerpts of the picked chats, sharing one budget."""
    chats = [chat for chat in chats or [] if chat]
    if not chats:
        return ""
    share = max(1000, int(budget) // len(chats))
    blocks = []
    for chat in chats:
        text = chat_excerpt(
            str(chat.get("title") or ""),
            chat.get("messages") or [],
            budget=share,
            chat_id=str(chat.get("id") or ""),
            updated_at=str(chat.get("updated_at") or ""),
        )
        if text:
            blocks.append(text)
    return "\n\n".join(blocks)


_CACHE: dict[tuple, str] = {}
_CACHE_SIZE = 32


def _cached_excerpt(store, chat: dict, budget: int) -> str:
    key = (str(chat["id"]), str(chat.get("updated_at") or ""), int(budget))
    if key in _CACHE:
        return _CACHE[key]
    rows = store.list_messages(chat["id"])
    text = excerpt_for([{**chat, "messages": rows}], budget)
    if len(_CACHE) >= _CACHE_SIZE:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = text
    return text


def _catalog(store, user_id: str) -> list[dict]:
    return [
        {
            "id": item.id,
            "title": item.title,
            "updated_at": item.updated_at,
            "pinned": bool(getattr(item, "pinned", False)),
        }
        for item in store.list_sessions(user_id)
    ]


def _recent_rows(store, session_id: str, limit: int) -> list:
    """The newest ``limit`` messages of a chat, oldest first (one small read)."""
    page = getattr(store, "list_messages_page", None)
    if page is not None:
        try:
            rows, _ = page(session_id, limit=limit)
            return list(rows)
        except Exception:  # noqa: BLE001 - fall back to the full list
            pass
    return list(store.list_messages(session_id) or [])[-limit:]


def pick_other_chats(store, user_id: str, session_id: str, message: str, cross: bool = False) -> list[dict]:
    """At most one of the user's own chats: the one the message names by its title, else (Cross chat
    only) the one the message is clearly about.

    A chat word alone never picks a chat: "Floating Chat", "im anderen Chat" or "the last chat"
    without a title get no excerpt (1.6.8); the agent can look with list_chats / read_chat.
    """
    named = mentions_chat(message)
    if not cross and not named:
        # Most messages name no chat: no database read for them.
        return []
    if not named and short_message(message):
        # "Status?", "weiter", "ja bitte": a follow-up in this chat, never about another one.
        return []
    catalog = _catalog(store, user_id)
    picked = named_chat(message, catalog, session_id)
    if picked:
        return picked
    if not cross:
        return []
    rows = _recent_rows(store, session_id, max(CROSS_CHAT_BODY_ROWS, 2 * CROSS_CHAT_REPEAT_TURNS))
    return related_chat(
        message,
        catalog,
        session_id,
        current_rows=rows,
        body_of=lambda chat: _recent_rows(store, chat["id"], CROSS_CHAT_BODY_ROWS),
    )


def short_message(message: str) -> bool:
    return len(_TOKEN.findall(fold(message))) < CROSS_CHAT_MIN_WORDS


def is_system_row(row) -> bool:
    """A stored user message AI Workspace wrote itself (job notice, background continue, steer)."""
    return any(isinstance(item, dict) and item.get("type") in SYSTEM_TURN_EVENTS for item in _events(row))


def other_chat_context(
    store, user_id: str, session_id: str, message: str, cross: bool = False, budget: int = CROSS_CHAT_BUDGET
) -> tuple[str, list[dict]]:
    """The excerpt for this message and the chats it came from ([] when none)."""
    picked = pick_other_chats(store, user_id, session_id, message, cross)
    if not picked:
        return "", []
    share = max(1000, int(budget) // len(picked))
    blocks = []
    used = []
    for chat in picked:
        text = _cached_excerpt(store, chat, share)
        if text:
            blocks.append(text)
            used.append({"id": chat["id"], "title": chat["title"]})
    note = "\n\n".join(blocks)
    if note:
        logger.info(
            "cross-chat excerpt session=%s chats=%s chars=%s",
            session_id,
            ", ".join(f"{item['title']!r}" for item in used),
            len(note),
        )
    return note, used


def other_chat_note(
    store, user_id: str, session_id: str, message: str, cross: bool = False, budget: int = CROSS_CHAT_BUDGET
) -> str:
    return other_chat_context(store, user_id, session_id, message, cross, budget)[0]


def cross_chat_event(note: str, chats: list[dict]) -> dict:
    """Kept with the user message, so a resumed or switched agent gets the same excerpt again."""
    return {"type": CROSS_EVENT, "chats": chats, "chars": len(note), "text": note}


def public_events(events: list) -> list:
    """Events for the browser: the excerpt text stays on the server."""
    shown = []
    for item in events or []:
        if isinstance(item, dict) and item.get("type") == CROSS_EVENT:
            shown.append({k: v for k, v in item.items() if k != "text"})
        else:
            shown.append(item)
    return shown


PRIOR_EXCERPT_LEAD = (
    "Earlier in this chat the user asked about another of their chats. "
    "This read-only excerpt was sent with that message:"
)


def prior_excerpt(rows) -> str:
    """The excerpt of an earlier turn, when the message being answered now brought none."""
    rows = list(rows or [])
    if rows and str(getattr(rows[-1], "role", "") or "") == "user":
        if last_excerpt(rows[-1:]) or is_system_row(rows[-1]):
            # A job notice, a background continue or a steered message: no excerpt carried over.
            return ""
        rows = rows[:-1]
    return last_excerpt(rows)


def with_prior_excerpt(messages: list[dict], rows, message: str = "") -> list[dict]:
    """History for a cloud agent: the excerpt from an earlier turn goes with the first turn shown."""
    if CROSS_MARK in str(message or "") or str(message or "").lstrip().startswith(HANDOFF_HEAD):
        return messages
    prior = prior_excerpt(rows)
    if not prior:
        return messages
    note = f"{PRIOR_EXCERPT_LEAD}\n{prior}"
    shown = list(messages)
    if shown and shown[0].get("role") == "user":
        shown[0] = {**shown[0], "content": f"{note}\n\n{shown[0]['content']}"}
    else:
        shown.insert(0, {"role": "user", "content": note})
    return shown


def last_excerpt(rows) -> str:
    """The excerpt sent with the latest earlier user message that had one."""
    for row in reversed(list(rows or [])):
        if str(getattr(row, "role", "") or "") != "user":
            continue
        for item in _events(row):
            if isinstance(item, dict) and item.get("type") == CROSS_EVENT and item.get("text"):
                return str(item["text"])
    return ""


def handoff_note(
    rows,
    title: str = "",
    *,
    mode: str = TOKEN_MODE_OFF,
    model: str = "",
    manual_window: int = 0,
    zone=None,
    excerpt: bool = True,
) -> str:
    """Prior turns from this HA chat, used only when Cursor may have lost the thread.

    Same budget and digest as cloud agents (context.py). Line breaks stay, so YAML and code survive.
    ``excerpt=False`` (task runs, agent handoffs, automatic turns): no excerpt from an earlier turn.
    """
    history = history_for(rows, mode=mode, model=model, manual_window=manual_window, zone=zone)
    if not history:
        return ""
    name = " ".join(str(title or "").split())
    turns = (len(history.turns) + 1) // 2 + history.dropped // 2
    if name and name.casefold() not in _PLACEHOLDERS:
        lead = (
            f'This is the same Home Assistant chat titled "{name[:80]}". '
            f"AI Workspace already shows this conversation ({turns} prior turn(s)); "
            "the transcript below is the source of truth, including replies from other agents. "
            "Continue from it. Do not greet as if this is a new chat, do not say the chat was empty, "
            "and do not ask the user to paste earlier messages. "
            "If they ask what you talked about, summarize this transcript. "
            "If the user says to go ahead, do the last thing you offered."
        )
    else:
        lead = _HANDOFF_LEAD
    transcript = as_transcript(history)
    prior = prior_excerpt(rows) if excerpt else ""
    if prior:
        transcript = f"{transcript}\n\n{PRIOR_EXCERPT_LEAD}\n{prior}"
    return _fit_handoff(lead, transcript)


def _fit_handoff(lead: str, transcript: str) -> str:
    note = f"{lead}\n\n{transcript}"
    if len(note) <= _HANDOFF_BUDGET:
        return note
    room = max(0, _HANDOFF_BUDGET - len(lead) - 2)
    # Cut at a line start, so the first kept table row or code line stays whole.
    tail = transcript[-room:]
    newline = tail.find("\n")
    if 0 <= newline < 2000:
        tail = tail[newline + 1 :]
    return f"{lead}\n\n{tail}"


def attach_handoff(message: str, rows, needed: bool = True, title: str = "") -> str:
    if not needed:
        return message
    note = handoff_note(rows, title)
    if not note:
        return message
    return f"{note}\n\n{message}"


def text_after_tools(earlier: list[str], delta: str) -> str:
    """First text after a tool call: Cursor's answer otherwise runs straight on from its opening sentence."""
    said = "".join(earlier)
    if not said.strip():
        return delta
    have = len(said) - len(said.rstrip("\n")) + len(delta) - len(delta.lstrip("\n"))
    return "\n" * max(0, 2 - have) + delta


_SENTENCE_END = (".", "!", "?", ":", "…", "。", "！", "？")


def text_after_pause(earlier: list[str], delta: str) -> str:
    """First text after a thinking step: a new message from the agent, not the rest of a word.

    Cursor sends its status sentence and the answer as two messages. Without a break they run
    together ("hängt.Die"). Only when the earlier text ended a sentence and the new one does
    not start with a space, so a word split around the pause stays whole.
    """
    said = "".join(earlier).rstrip(" ")
    if not said.strip() or not delta or delta[0].isspace() or not said.endswith(_SENTENCE_END):
        return delta
    return text_after_tools(earlier, delta)


def merge_reply_text(streamed: str, final: str | None) -> str:
    """Keep a spoken intro that arrived before tools when the result is only the later answer."""
    streamed = str(streamed or "").strip()
    final = str(final or "").strip()
    if not final:
        return streamed
    if not streamed:
        return final
    if streamed == final or streamed in final:
        return final
    # The chat puts a blank line between text from before and after tools.
    if "".join(streamed.split()) == "".join(final.split()):
        return streamed
    if final in streamed:
        return streamed
    overlap = 0
    for n in range(min(len(streamed), len(final)), 0, -1):
        if streamed.endswith(final[:n]):
            overlap = n
            break
    intro = streamed[: len(streamed) - overlap].strip() if overlap else streamed
    if intro and intro not in final:
        return f"{intro}\n\n{final}".strip()
    return final
