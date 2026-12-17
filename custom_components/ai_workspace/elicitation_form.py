"""MCP elicitation forms: what a server asks for, and checking the user's answer against it.

An MCP server asks the user a question with ``elicitation/create`` (MCP 2025-06-18). Its
``requestedSchema`` is a flat JSON Schema object with string, number, integer, boolean and
enum fields. The chat shows those as a small form; an approval (no fields, or one required
yes/no field) is just the two buttons (three with agent-worker's optional "grant" field).

Pure Python: the integration and the Runtime ship separate copies of this file.
"""

from __future__ import annotations

import math
import re
from typing import Any

ACTIONS = ("accept", "decline", "cancel")
# Longest message and field texts kept for the card; a server cannot fill the chat. An approval
# message of agent-worker carries a whole script (60 lines / 4000 chars of it, plus command and
# decoded blocks), so the message keeps more than one script's worth.
MESSAGE_CHARS = 16000
# A script or decoded text kept for the card (agent-worker buffers at most 64 KiB of stdin).
CODE_CHARS = 64 * 1024
MAX_BLOCKS = 12
TEXT_CHARS = 300
VALUE_CHARS = 4000
MAX_FIELDS = 20
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _text(value: Any, limit: int = TEXT_CHARS) -> str:
    text = str(value if value is not None else "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _enum_choices(spec: dict[str, Any]) -> tuple[list[str], list[str]] | None:
    """(values, labels) of an enum field: ``enum`` (+ legacy ``enumNames``) or ``oneOf`` const/title."""
    values = spec.get("enum")
    if isinstance(values, list) and values:
        names = spec.get("enumNames")
        labels = names if isinstance(names, list) and len(names) == len(values) else values
        return [str(item) for item in values], [_text(item) for item in labels]
    options = spec.get("oneOf") or spec.get("anyOf")
    if isinstance(options, list) and options:
        found = [item for item in options if isinstance(item, dict) and "const" in item]
        if found and len(found) == len(options):
            return [str(item["const"]) for item in found], [_text(item.get("title") or item["const"]) for item in found]
    return None


def form_fields(schema: Any) -> list[dict[str, Any]]:
    """The fields of a requestedSchema, in order, as the chat card draws them.

    Each field: name, kind (string, number, integer, boolean, enum or unsupported), title,
    description, required, default and, where it applies, choices/labels, min/max, format.
    """
    if not isinstance(schema, dict):
        return []
    props = schema.get("properties")
    if not isinstance(props, dict):
        return []
    required = schema.get("required") if isinstance(schema.get("required"), list) else []
    fields: list[dict[str, Any]] = []
    for name, spec in list(props.items())[:MAX_FIELDS]:
        if not isinstance(spec, dict):
            spec = {}
        kind = str(spec.get("type") or "").strip().lower()
        field: dict[str, Any] = {
            "name": str(name),
            "title": _text(spec.get("title") or name),
            "description": _text(spec.get("description") or ""),
            "required": name in required,
        }
        choices = _enum_choices(spec)
        if choices is not None and kind in {"", "string"}:
            field["kind"] = "enum"
            field["choices"], field["labels"] = choices
        elif kind in {"string", "number", "integer", "boolean"}:
            field["kind"] = kind
        else:
            field["kind"] = "unsupported"
        if field["kind"] == "string":
            for key in ("minLength", "maxLength"):
                if isinstance(spec.get(key), int) and not isinstance(spec.get(key), bool):
                    field[key] = int(spec[key])
            if spec.get("format") in {"email", "uri", "date", "date-time"}:
                field["format"] = spec["format"]
        if field["kind"] in {"number", "integer"}:
            for key in ("minimum", "maximum"):
                if _number(spec.get(key)) is not None:
                    field[key] = _number(spec[key])
        if "default" in spec and spec["default"] is not None:
            field["default"] = spec["default"]
        fields.append(field)
    return fields


# agent-worker 0.7.7: an optional yes/no field next to the approval flag that widens the answer to
# "allow further commands of this job on this host" (scope job_host). Drawn as its own button.
GRANT_FIELDS = ("grant",)
_JOB_ID = re.compile(r"\b([0-9a-f]{16})\b")
_USER_HOST = re.compile(r"\b[\w.-]+@([A-Za-z0-9][\w.-]*[A-Za-z0-9])")


def grant_field(fields: list[dict[str, Any]]) -> str:
    """The optional "grant" yes/no field of an approval (agent-worker 0.7.7), else ""."""
    flags = [field for field in fields if field.get("kind") == "boolean"]
    required = [field for field in flags if field.get("required")]
    optional = [field for field in flags if not field.get("required")]
    if len(required) == 1 and len(optional) == 1 and optional[0].get("name") in GRANT_FIELDS:
        return str(optional[0]["name"])
    return ""


def approval_field(fields: list[dict[str, Any]]) -> str:
    """The yes/no field the Allow button answers, when the form is an approval; else "".

    That is a form whose only required boolean field is that flag (agent-worker asks approve: bool
    plus an optional note, since 0.7.7 also an optional grant: bool). Allow sends it as true; the
    field itself is not drawn, nor is the grant field (it is the "allow for this job" button).
    """
    flags = [field for field in fields if field.get("kind") == "boolean"]
    if len(flags) == 1 and flags[0].get("required"):
        return str(flags[0]["name"])
    if grant_field(fields):
        return str(next(field["name"] for field in flags if field.get("required")))
    return ""


def is_confirmation(fields: list[dict[str, Any]]) -> bool:
    """True when the card is an approval (Allow / Deny): no fields, or a required yes/no field.

    Other fields of an approval (agent-worker's optional note) are drawn as optional inputs.
    """
    return not fields or bool(approval_field(fields))


def _check(field: dict[str, Any], value: Any) -> tuple[Any, str]:
    """(cleaned value, "" ) or (None, error code)."""
    kind = field.get("kind")
    if kind == "boolean":
        if isinstance(value, bool):
            return value, ""
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true", ""
        return None, "type"
    if kind in {"number", "integer"}:
        number = _number(value.strip() if isinstance(value, str) else value)
        if number is None:
            return None, "type"
        if kind == "integer":
            if number != int(number):
                return None, "type"
            number = int(number)
        if "minimum" in field and number < field["minimum"]:
            return None, "range"
        if "maximum" in field and number > field["maximum"]:
            return None, "range"
        return number, ""
    if kind == "enum":
        text = str(value)
        return (text, "") if text in field.get("choices", []) else (None, "choice")
    if kind == "string":
        if not isinstance(value, str):
            return None, "type"
        text = value.strip()[:VALUE_CHARS]
        if "minLength" in field and len(text) < field["minLength"]:
            return None, "length"
        if "maxLength" in field and len(text) > field["maxLength"]:
            return None, "length"
        if field.get("format") == "email" and text and not _EMAIL.match(text):
            return None, "format"
        return text, ""
    return None, "unsupported"


def check_answer(schema: Any, action: Any, content: Any) -> tuple[dict[str, Any] | None, dict[str, str]]:
    """The elicitation result to send for a user's answer, or (None, {field: error}).

    decline and cancel never carry content. accept keeps only fields of the schema, with the
    right types; a required field that is missing or wrong refuses the answer.
    """
    action = str(action or "").strip().lower()
    if action not in ACTIONS:
        return None, {"": "action"}
    if action != "accept":
        return {"action": action}, {}
    fields = form_fields(schema)
    given = content if isinstance(content, dict) else {}
    flag = approval_field(fields)
    cleaned: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for field in fields:
        name = field["name"]
        value = given.get(name)
        if name == flag and value is None:
            value = True
        if value is None or (isinstance(value, str) and not value.strip() and field.get("kind") != "string"):
            if field.get("required"):
                errors[name] = "required"
            continue
        if isinstance(value, str) and not value.strip() and field.get("kind") == "string":
            if field.get("required"):
                errors[name] = "required"
            continue
        ok, error = _check(field, value)
        if error:
            errors[name] = error
            continue
        cleaned[name] = ok
    if errors:
        return None, errors
    return {"action": "accept", "content": cleaned}, {}


# --- What an approval really runs: command, script from stdin, decoded content -------------------
#
# agent-worker (0.7.3+) puts the script a remote command reads from stdin (bash -s, python3 -, a
# heredoc ...) into its approval: as fenced blocks in the elicitation message, and as fields in the
# job API (approval.script, approval.stdin, approval.decoded, approval.undecodable, approval.digest).
# ``review`` is what the card draws from either: a list of blocks.

_FENCE = re.compile(r"^(`{3,})[\w+-]*\s*$")
_SHA = re.compile(r"sha256\s*:?\s*([0-9a-fA-F]{8,64})")
_NUMBER = re.compile(r"\d+")
_ENCODINGS = re.compile(r"\b(base64|base32|hex|gzip|printf|octal|escapes?)\b", re.I)
BLOCK_KINDS = ("command", "script", "data", "nested", "decoded", "code", "binary", "warning", "text")


def _code(value: Any) -> str:
    text = str(value if value is not None else "").rstrip("\n")
    return text if len(text) <= CODE_CHARS else text[:CODE_CHARS]


def _count_lines(text: str) -> int:
    return text.count("\n") + 1 if text else 0


def _int(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _block(kind: str, **extra: Any) -> dict[str, Any]:
    block: dict[str, Any] = {"kind": kind if kind in BLOCK_KINDS else "code"}
    if extra.get("label"):
        block["label"] = _text(extra["label"], 500)
    if extra.get("code") is not None and kind not in {"warning", "text", "binary"}:
        block["code"] = _code(extra["code"])
        block["lines"] = _int(extra.get("lines")) or _count_lines(block["code"])
        block["shown"] = _count_lines(block["code"])
    elif extra.get("lines"):
        block["lines"] = _int(extra["lines"])
    if extra.get("text"):
        block["text"] = _text(extra["text"], 2000)
    sha = str(extra.get("sha256") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{8,64}", sha):
        block["sha256"] = sha
    if extra.get("bytes"):
        block["bytes"] = _int(extra["bytes"])
    if extra.get("encoding"):
        block["encoding"] = _text(extra["encoding"], 40)
    if extra.get("via"):
        block["via"] = _text(extra["via"], 80)
    if extra.get("note"):
        block["note"] = _text(extra["note"], 1000)
    return block


def review_of_approval(approval: Any) -> dict[str, Any] | None:
    """The review of an agent-worker approval from its job API fields; None without stdin or decoded content."""
    if not isinstance(approval, dict):
        return None
    info = approval.get("stdin") if isinstance(approval.get("stdin"), dict) else None
    script = approval.get("script")
    decoded = [item for item in approval.get("decoded") or [] if isinstance(item, dict)] if isinstance(approval.get("decoded"), list) else []
    nested = [item for item in approval.get("nested") or [] if isinstance(item, dict)] if isinstance(approval.get("nested"), list) else []
    hidden = [str(item) for item in approval.get("undecodable") or [] if item] if isinstance(approval.get("undecodable"), list) else []
    if not info and script is None and not decoded and not nested and not hidden:
        return None
    blocks: list[dict[str, Any]] = []
    command = str(approval.get("command") or "")
    if command.strip():
        blocks.append(_block("command", code=command))
    for item in nested[:MAX_BLOCKS]:
        blocks.append(_block("nested", code=item.get("command"), via=item.get("via") or "sh -c"))
    if info is not None or script is not None:
        info = info or {}
        sha = info.get("sha256") or ""
        if info.get("binary") or script is None:
            blocks.append(_block("binary", bytes=info.get("bytes"), sha256=sha))
        else:
            kind = "script" if str(info.get("kind") or "script") == "script" else "data"
            blocks.append(_block(kind, code=script, lines=info.get("lines"), bytes=info.get("bytes"), sha256=sha))
    for item in decoded[:MAX_BLOCKS]:
        blocks.append(_block("decoded", code=item.get("text"), encoding=item.get("encoding") or "base64"))
    for encoding in hidden[:MAX_BLOCKS]:
        blocks.append(_block("warning", encoding=encoding))
    digest = str(approval.get("digest") or "").strip().lower()
    out: dict[str, Any] = {"source": "approval", "blocks": blocks[: 4 * MAX_BLOCKS]}
    if re.fullmatch(r"[0-9a-f]{16,64}", digest):
        out["digest"] = digest
    return out


def _split_message(text: str) -> tuple[list[tuple[str, Any]], bool]:
    """Paragraphs and fenced blocks of a message, in order: ("text", str) or ("code", (label, code, note))."""
    lines = text.replace("\r\n", "\n").split("\n")
    parts: list[tuple[str, Any]] = []
    para: list[str] = []
    found = False
    i = 0

    def flush() -> None:
        if any(line.strip() for line in para):
            parts.append(("text", "\n".join(para).strip()))
        para.clear()

    while i < len(lines):
        line = lines[i]
        opened = _FENCE.match(line.strip())
        if not opened:
            if not line.strip():
                flush()
            else:
                para.append(line)
            i += 1
            continue
        ticks = opened.group(1)
        end = i + 1
        while end < len(lines) and lines[end].strip() != ticks:
            end += 1
        code = "\n".join(lines[i + 1 : end])
        found = True
        # The paragraph right above the fence (no blank line between) is its label.
        label = "\n".join(para).strip()
        para.clear()
        i = end + 1
        note: list[str] = []
        while i < len(lines) and lines[i].strip() and not _FENCE.match(lines[i].strip()):
            note.append(lines[i])
            i += 1
        parts.append(("code", (label, code, "\n".join(note).strip())))
    flush()
    return parts, found


def review_of_message(message: Any) -> dict[str, Any] | None:
    """The blocks of an approval message with fenced code (agent-worker's format); None without fences.

    Language-independent: a fence is a block, the line right above it its label, the line right below
    it a note (truncated ...). A label with a sha256 is the script from stdin; one naming an encoding
    (base64, hex, gzip ...) decoded content. Paragraphs before the first block are the intro, after the
    last the question; a paragraph starting with ⚠ is a warning.
    """
    text = str(message if message is not None else "")[: 4 * CODE_CHARS]
    parts, found = _split_message(text)
    if not found:
        return None
    intro: list[str] = []
    outro: list[str] = []
    blocks: list[dict[str, Any]] = []
    seen_code = False
    for kind, value in parts:
        if kind == "text":
            if value.startswith("⚠"):
                blocks.append(_block("warning", text=value.lstrip("⚠ ").strip()))
            elif not seen_code:
                intro.append(value)
            else:
                outro.append(value)
            continue
        label, code, note = value
        if outro:
            blocks.extend(_block("text", text=item) for item in outro)
            outro = []
        sha = _SHA.search(label)
        encoding = _ENCODINGS.search(label)
        if not seen_code and not label:
            block = _block("command", code=code, note=note)
        elif sha:
            numbers = _NUMBER.findall(label[: sha.start()])
            block = _block("script", code=code, label=label, note=note, sha256=sha.group(1),
                           lines=numbers[0] if numbers else 0, bytes=numbers[1] if len(numbers) > 1 else 0)
        elif encoding:
            block = _block("decoded", code=code, label=label, note=note, encoding=encoding.group(1).lower())
        else:
            block = _block("nested" if label else "code", code=code, label=label, note=note)
        blocks.append(block)
        seen_code = True
    return {
        "source": "message",
        "intro": _text("\n\n".join(intro), 2000),
        "outro": _text("\n\n".join(outro), 500),
        "blocks": blocks[: 4 * MAX_BLOCKS],
    }


def _meta_approval(params: dict[str, Any]) -> dict[str, Any] | None:
    """Structured approval fields a server may send in the request's _meta (command + script/stdin)."""
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return None
    for value in [meta.get("approval"), *meta.values()]:
        if isinstance(value, dict) and isinstance(value.get("approval"), dict):
            value = value["approval"]
        if isinstance(value, dict) and ("script" in value or isinstance(value.get("stdin"), dict)):
            return value
    return None


# agent-worker 0.7.9+: why a call needs an approval at all (approval.readonly_reason), e.g.
# "iptables -t nat -A … is not a listing option … [in: iptables -t nat -A PREROUTING -j DNAT]".
REASON_CHARS = 1000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def readonly_reason_of(value: Any) -> str:
    """The worker's readonly_reason as one clean line of text, or "" (older workers send none)."""
    if not isinstance(value, str):
        return ""
    text = " ".join(_CONTROL.sub(" ", value).split())
    return _text(text, REASON_CHARS) if text else ""


def _meta_reason(params: dict[str, Any]) -> str:
    """readonly_reason from the request's _meta (io.github.domdus/approval), or ""."""
    meta = params.get("_meta")
    if not isinstance(meta, dict):
        return ""
    for value in [meta.get("approval"), *meta.values()]:
        if isinstance(value, dict) and isinstance(value.get("approval"), dict):
            value = value["approval"]
        if isinstance(value, dict) and readonly_reason_of(value.get("readonly_reason")):
            return readonly_reason_of(value["readonly_reason"])
    return ""


def clean_review(value: Any) -> dict[str, Any] | None:
    """A review from another process (Runtime -> Home Assistant), rebuilt from known keys only."""
    if not isinstance(value, dict) or not isinstance(value.get("blocks"), list):
        return None
    blocks = []
    for item in value["blocks"][: 4 * MAX_BLOCKS]:
        if not isinstance(item, dict):
            continue
        keys = ("label", "code", "lines", "text", "sha256", "bytes", "encoding", "via", "note")
        blocks.append(_block(str(item.get("kind") or "code"), **{key: item.get(key) for key in keys}))
    if not blocks:
        return None
    out: dict[str, Any] = {"source": _text(value.get("source") or "approval", 20), "blocks": blocks}
    for key, limit in (("intro", 2000), ("outro", 500)):
        if value.get(key):
            out[key] = _text(value[key], limit)
    digest = str(value.get("digest") or "").strip().lower()
    if re.fullmatch(r"[0-9a-f]{16,64}", digest):
        out["digest"] = digest
    return out


def card_of(params: Any) -> dict[str, Any]:
    """What the chat card shows for elicitation/create params: message, fields, confirmation.

    With a script or code in the request (agent-worker approvals), ``review`` holds it as blocks.
    """
    params = params if isinstance(params, dict) else {}
    schema = params.get("requestedSchema") if isinstance(params.get("requestedSchema"), dict) else {}
    fields = form_fields(schema)
    message = params.get("message") or ""
    card = {
        "message": _text(message, MESSAGE_CHARS),
        "schema": schema,
        "fields": fields,
        "approval_field": approval_field(fields),
        "confirmation": is_confirmation(fields),
    }
    grant = grant_field(fields)
    if grant:
        # "Allow for this job": the same answer with the grant field true (agent-worker scope job_host).
        card["grant_field"] = grant
        card["scopes"] = ["once", "job_host"]
        head = str(message).strip().splitlines()[0] if str(message).strip() else ""
        job = _JOB_ID.search(head)
        host = _USER_HOST.search(head)
        if job:
            card["job_id"] = job.group(1)
        if host:
            card["grant_host"] = _text(host.group(1), 120)
    reason = _meta_reason(params)
    if reason:
        card["readonly_reason"] = reason
    review = review_of_approval(_meta_approval(params)) or review_of_message(message)
    if review is not None:
        if review["source"] == "approval":
            # The message's own head (who asks, where) stays as the intro.
            parsed = review_of_message(message)
            review["intro"] = parsed["intro"] if parsed else _text(message, 2000)
        card["review"] = review
    return card
