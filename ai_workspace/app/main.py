from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.files import attach_files_to_message, file_events, parse_client_files
from app.mcp_proxy import proxy_mcp
from app.images import caption_for, image_events, parse_client_images
from app.redact import redact
from app.settings import Settings
from app.store import Session, Store
from app.titles import accept_generated_title, needs_title_summary, title_from_prompt
from app.steer import MAX_CHARS as STEER_MAX_CHARS
from app.steer import QUEUE as STEER_QUEUE
from app.steer import steer_hub
from app.version import RUNTIME_VERSION

logger = logging.getLogger(__name__)
STATIC = Path(__file__).resolve().parent / "static"


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s:\t%(name)s: %(message)s",
        force=True,
    )
    logging.getLogger("app").setLevel(logging.INFO)
    logging.getLogger("app.providers.cursor").setLevel(logging.INFO)
    logging.getLogger("app.providers.claude").setLevel(logging.INFO)
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(item, _HideProxySecret) for item in access.filters):
        access.addFilter(_HideProxySecret())


_PROXY_SECRET = re.compile(r"(/api/mcp-(?:proxy|fit)/)[^/?\s]+")


class _HideProxySecret(logging.Filter):
    """The MCP proxy secret is part of the URL; keep it out of the access log."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                _PROXY_SECRET.sub(r"\1***", item) if isinstance(item, str) else item for item in record.args
            )
        return True


_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _loopback_host(header: str) -> bool:
    """Host header check for the open loopback mode, so a rebound DNS name cannot reach the API."""
    host = str(header or "").strip().lower()
    if host.startswith("["):
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host in _LOOPBACK_HOSTS


class SessionCreate(BaseModel):
    provider: str = "cursor"
    id: str | None = None
    agent_id: str | None = None


class SessionUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    pinned: bool | None = None


class ChatImage(BaseModel):
    name: str = Field(default="image.jpg", max_length=255)
    mime: str = Field(default="image/jpeg", max_length=100)
    data: str = Field(default="", max_length=6_000_000)


class ChatFile(BaseModel):
    name: str = Field(default="file.txt", max_length=255)
    mime: str = Field(default="text/plain", max_length=100)
    text: str = Field(default="", max_length=300000)


class ChatMcp(BaseModel):
    servers: dict[str, Any] = Field(default_factory=dict)
    url: str = ""
    token: str = ""
    exclusive: bool = False
    # Home Assistant's language: MCP servers get it as Accept-Language (e.g. "de, en;q=0.5").
    language: str = Field(default="", max_length=35)


# Helper fields are shortened, never a reason to refuse the turn: a long paste once made the whole
# message fail with HTTP 422 because `question` (a copy of it) was over its limit.
QUESTION_CHARS = 8000
HANDOFF_CHARS = 120000
PROMPT_CHARS = 120000
# The chat text plus up to four attached files of 256 KB each, and the standing prompt.
MESSAGE_CHARS = 1_200_000


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=MESSAGE_CHARS)
    # UI language, only for the default prompt of attachments sent without text.
    language: str = Field(default="", max_length=35)
    origin: str = ""
    images: list[ChatImage] = Field(default_factory=list, max_length=4)
    files: list[ChatFile] = Field(default_factory=list, max_length=4)
    mcp: ChatMcp | None = None
    full_tools: bool = False
    allow_internet: bool = False
    # Agent task runs: the engine's web search and page fetch only (no shell, no files). They only read.
    web_tools: bool = False
    # Reduce token usage on the agent: new agent under Medium/Extreme (Claude once the session grew, Cursor every 4 turns),
    # chat only (Extreme), auto titles (Off).
    fresh: bool = False
    no_tools: bool = False
    titles: bool = True
    # Home Assistant owns the history and says this is the chat's first turn: write a title for it.
    title_now: bool = False
    model: str = ""
    effort: str = ""
    api_key: str = ""
    question: str = ""
    handoff: str = ""
    history_in_ha: bool = False
    prompt: str = ""
    sync_agent_id: str = ""
    # The engine Home Assistant picked for this turn. A chat can move between Cursor and Claude.
    provider: str = ""
    shorten_mcp_results: bool | None = None
    change_history: bool | None = None
    # Home Assistant's key for this chat's Change History callbacks.
    callback_key: str = Field(default="", max_length=200)
    # Seconds a question from an MCP server to the user (elicitation) waits before it is cancelled.
    approval_timeout: int | None = Field(default=None, ge=0, le=86400)
    # Agent task run (ai_workspace.run_task): the MCP proxy refuses tools by app/task_guard.py.
    tool_policy: dict[str, Any] | None = None
    # Home Assistant forwards messages sent while this turn runs (POST /steer, app/steer.py).
    steer: bool = False

    @field_validator("question", mode="before")
    @classmethod
    def _short_question(cls, value):
        # Only used to pick tools and a title: the start is what matters.
        return str(value or "")[:QUESTION_CHARS]

    @field_validator("handoff", mode="before")
    @classmethod
    def _short_handoff(cls, value):
        # The earlier conversation: the newest part matters most.
        text = str(value or "")
        return text if len(text) <= HANDOFF_CHARS else "…" + text[-(HANDOFF_CHARS - 1):]

    @field_validator("prompt", mode="before")
    @classmethod
    def _short_prompt(cls, value):
        return str(value or "")[:PROMPT_CHARS]


def _with_ui_context(message: str, origin: str = "") -> str:
    origin = str(origin or "").strip().rstrip("/")
    if not (origin.startswith("http://") or origin.startswith("https://")):
        return message
    if f"The browser origin is {origin}" in (message or ""):
        return message
    return (
        f"The browser origin is {origin}. Never write that origin, 127.0.0.1, or localhost "
        f"in a reply unless the user asks for the address.\n\n{message}"
    )


router = APIRouter()


_OPEN_PATHS = ("/api/health", "/api/mcp-proxy/", "/api/mcp-fit/")


def _token_ok(settings: Settings, header: str) -> bool:
    expected = settings.runtime_token
    if not expected:
        return settings.open_without_token()
    scheme, _, value = str(header or "").partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), expected.encode())


def create_app(settings: Settings | None = None, providers: dict | None = None) -> FastAPI:
    _configure_logging()
    app = FastAPI(title="AI Workspace", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings or Settings.from_env()
    app.state.providers_override = providers

    @app.middleware("http")
    async def require_token(request: Request, call_next):
        path = request.url.path
        current: Settings = request.app.state.settings
        open_mode = not current.runtime_token and current.open_without_token()
        if open_mode and not _loopback_host(request.headers.get("host", "")):
            return JSONResponse({"detail": "Without RUNTIME_TOKEN the runtime only answers on 127.0.0.1."}, status_code=403)
        if path.startswith("/api/") and not path.startswith(_OPEN_PATHS):
            if not _token_ok(current, request.headers.get("authorization", "")):
                detail = (
                    "Runtime token is missing or wrong."
                    if current.runtime_token
                    else "Set RUNTIME_TOKEN on the runtime and the same token on AI Workspace."
                )
                return JSONResponse({"detail": detail}, status_code=401)
        return await call_next(request)

    from app.auth import router as auth_router

    app.include_router(router)
    app.include_router(auth_router)
    if not app.state.settings.runtime_token and not app.state.settings.open_without_token():
        logger.warning(
            "No RUNTIME_TOKEN set and the runtime listens on %s. Chat requests are refused until a token is set.",
            app.state.settings.host,
        )
    return app


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    from app.git_bootstrap import GitBootstrapError, bootstrap_git

    try:
        bootstrap_git(settings.workspace_dir)
    except GitBootstrapError as exc:
        # A wrong token or an unreachable repo must not take the chat down with it.
        logger.error("Could not set up GIT_REPO in the workspace: %s", exc)
    settings.ensure_dirs()
    settings = await _with_legacy_options(app, settings)
    store = Store(settings.data_dir / "ai-workspace.sqlite")
    app.state.store = store
    app.state.locks = {}
    runtime = None
    if app.state.providers_override is not None:
        app.state.providers = app.state.providers_override
    else:
        from app.providers.cursor import CursorRuntime, build_providers

        runtime = CursorRuntime(settings)
        app.state.providers = build_providers(settings, runtime)
        logger.info("cursor runtime model=%s mcp_config=%s", settings.model, settings.mcp_config_path)
        if settings.cursor_api_key:
            app.state.warmup = asyncio.create_task(runtime.warm())
    app.state.runtime = runtime
    try:
        yield
    finally:
        warmup = getattr(app.state, "warmup", None)
        if warmup is not None:
            warmup.cancel()
        store.close()
        from app.auth import aclose_engines

        await aclose_engines(getattr(app.state, "auth", None))
        if runtime is not None:
            await runtime.aclose()


async def _with_legacy_options(app: FastAPI, settings: Settings) -> Settings:
    """Claude fields that left the App options (1.6.0b12): old values keep working, see app.legacy_options."""
    from app.legacy_options import apply_legacy_options, supervisor_options

    try:
        stored = await asyncio.to_thread(supervisor_options) if os.environ.get("SUPERVISOR_TOKEN") else {}
        settings = await asyncio.to_thread(apply_legacy_options, settings, stored)
    except Exception:  # noqa: BLE001 - the old options must never stop the runtime
        logger.warning("Could not read the old Claude App options", exc_info=False)
        return settings
    app.state.settings = settings
    return settings


def _user_id(request: Request) -> str:
    settings: Settings = request.app.state.settings
    uid = request.headers.get("x-remote-user-id") or request.headers.get("x-hass-user-id")
    if settings.auth_mode == "ingress":
        if uid:
            return uid
        if request.headers.get("x-ingress-path"):
            return "ingress"
        raise HTTPException(status_code=401, detail="Sign in through Home Assistant.")
    return uid or "local"


def _session_or_404(store: Store, user_id: str, session_id: str) -> Session:
    session = store.get_session(user_id, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return session


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _public(settings: Settings, exc: BaseException) -> str:
    return redact(str(exc), [settings.cursor_api_key])


@router.api_route("/api/mcp-proxy/{secret}/{digest}", methods=["GET", "POST", "DELETE"])
@router.api_route("/api/mcp-proxy/{secret}/{digest}/{actor}", methods=["GET", "POST", "DELETE"])
@router.api_route("/api/mcp-fit/{secret}/{digest}", methods=["GET", "POST", "DELETE"])
@router.api_route("/api/mcp-fit/{secret}/{digest}/{actor}", methods=["GET", "POST", "DELETE"])
async def mcp_proxy(request: Request, secret: str, digest: str, actor: str = ""):
    return await proxy_mcp(request, secret, digest, actor)


def _provider_flag(providers: dict, key: str) -> bool:
    item = providers.get(key)
    return bool(item and item.info.available)


def _login_engines(request: Request) -> list[str]:
    from app.auth import engines_for, login_engines

    return login_engines(engines_for(request.app))


@router.get("/api/health")
def health(request: Request) -> dict:
    settings: Settings = request.app.state.settings
    providers = request.app.state.providers
    plan_quota = {}
    runtime = getattr(request.app.state, "runtime", None)
    book = getattr(runtime, "plan_quota", None) if runtime is not None else None
    if book is not None:
        plan_quota = book.public()
    return {
        "ok": True,
        "version": RUNTIME_VERSION,
        "auth_mode": settings.auth_mode,
        "model": settings.model,
        "cursor": _provider_flag(providers, "cursor"),
        "claude": _provider_flag(providers, "claude"),
        "codex": _provider_flag(providers, "codex"),
        "plan_quota": plan_quota,
        # 1.6.1b16: per engine, what the Runtime's own credential is (subscription | api_key | None),
        # where it comes from and a non-secret ID. Home Assistant shows plan limits for a runtime
        # agent only when its engine reports "subscription" here (app.credentials).
        "credentials": _credentials(settings),
        # 1.6.0b7/b8 agent forms offer "Sign in with Claude" only when the runtime can run it.
        "claude_login": _login_manager(request.app).available(),
        # Engines with a plan sign-in at /api/auth/{engine}/login (details need the runtime token).
        "login": _login_engines(request),
        "token_required": bool(settings.runtime_token) or not settings.open_without_token(),
        # 1.6.3b2: a running chat turn takes messages at POST /api/sessions/{id}/steer.
        "steer": True,
    }


def _credentials(settings: Settings) -> dict:
    from app.credentials import engine_credentials

    try:
        return engine_credentials(settings)
    except Exception:  # noqa: BLE001 - health must answer
        logger.debug("runtime credentials not read", exc_info=True)
        return {}


def _login_manager(app: FastAPI):
    """The Claude sign-in of /api/auth/claude: the 1.6.0b7 endpoints below share it (one sign-in at a time)."""
    from app.auth import engines_for

    return engines_for(app)["claude"].manager


class ClaudeLoginCode(BaseModel):
    code: str = Field(default="", max_length=512)


def _login_failed(exc) -> JSONResponse:
    status = {"cli_missing": 501, "expired": 410, "bad_code": 400, "code_rejected": 400}.get(exc.key, 502)
    return JSONResponse({"detail": exc.key}, status_code=status)


# 1.6.0b7/b8 integrations: the Plan token goes back to Home Assistant and is saved on the agent.
# Newer agent forms use /api/auth/claude (app.auth), where the runtime keeps the token itself.
@router.post("/api/claude/login")
async def claude_login_start(request: Request):
    """Start `claude setup-token` and return its sign-in link."""
    from app.claude_login import LoginError

    try:
        login = await _login_manager(request.app).start()
    except LoginError as exc:
        logger.warning("Claude sign-in could not start: %s", exc.key)
        return _login_failed(exc)
    return {"id": login.id, "url": login.link}


@router.post("/api/claude/login/{login_id}")
async def claude_login_finish(login_id: str, body: ClaudeLoginCode, request: Request):
    """Hand over the code from Anthropic's page; returns the Claude Plan token. Never logged."""
    from app.claude_login import LoginError

    try:
        token = await _login_manager(request.app).finish(login_id, body.code)
    except LoginError as exc:
        logger.info("Claude sign-in did not finish: %s", exc.key)
        return _login_failed(exc)
    return {"token": token}


@router.delete("/api/claude/login/{login_id}", status_code=204)
async def claude_login_cancel(login_id: str, request: Request):
    _login_manager(request.app).cancel(login_id)


@router.get("/api/providers")
def providers(request: Request) -> list[dict]:
    return [item.info.as_dict() for item in request.app.state.providers.values()]


_MODEL_TTL = 3600
_models_cache: dict[str, tuple[float, list[dict]]] = {}


@router.get("/api/models")
async def models(request: Request) -> list[dict]:
    """Models the Cursor account can use (SDK ListModels), cached for an hour per key."""
    settings: Settings = request.app.state.settings
    key = (request.headers.get("x-cursor-api-key") or "").strip() or settings.cursor_api_key
    if not key:
        raise HTTPException(status_code=400, detail="Set a Cursor API key first.")
    tag = hashlib.sha256(key.encode()).hexdigest()[:16]
    hit = _models_cache.get(tag)
    if hit and hit[0] > time.monotonic():
        return hit[1]

    def fetch() -> list[dict]:
        from cursor_sdk import Cursor

        return [{"id": item.id, "name": item.display_name} for item in Cursor.models.list(api_key=key) if item.id]

    try:
        rows = await asyncio.to_thread(fetch)
    except Exception as exc:
        logger.warning("cursor model list failed: %s", redact(str(exc), [key]))
        raise HTTPException(status_code=502, detail="Cursor did not return its model list.") from None
    now = time.monotonic()
    for old in [key for key, (expires, _rows) in _models_cache.items() if expires <= now]:
        _models_cache.pop(old, None)
    _models_cache[tag] = (now + _MODEL_TTL, rows)
    return rows


@router.get("/api/models/codex")
async def codex_models(request: Request) -> list[dict]:
    """Models the runtime's Codex credential (or the agent's OpenAI key in X-OpenAI-Api-Key) offers."""
    provider = request.app.state.providers.get("codex")
    lister = getattr(provider, "models", None)
    if not callable(lister):
        raise HTTPException(status_code=400, detail="OpenAI Codex is not available on this runtime.")
    key = (request.headers.get("x-openai-api-key") or "").strip()
    try:
        return await lister(key)
    except Exception as exc:
        logger.warning("codex model list failed: %s", redact(str(exc), [key]))
        raise HTTPException(status_code=502, detail="Codex did not return its model list.") from None


@router.get("/api/sessions")
def list_sessions(request: Request) -> list[dict]:
    store: Store = request.app.state.store
    return [_session_dict(item) for item in store.list_sessions(_user_id(request))]


@router.post("/api/sessions", status_code=201)
def create_session(request: Request, body: SessionCreate) -> dict:
    providers = request.app.state.providers
    provider = body.provider if body.provider in providers else next(iter(providers), "cursor")
    store: Store = request.app.state.store
    session = store.create_session(_user_id(request), provider, body.id, body.agent_id)
    return _session_dict(session)


@router.get("/api/sessions/{session_id}")
def get_session(request: Request, session_id: str) -> dict:
    store: Store = request.app.state.store
    session = _session_or_404(store, _user_id(request), session_id)
    return {
        **_session_dict(session),
        "messages": [_message_dict(item) for item in store.list_messages(session.id)],
    }


@router.patch("/api/sessions/{session_id}")
def rename_session(request: Request, session_id: str, body: SessionUpdate) -> dict:
    store: Store = request.app.state.store
    user_id = _user_id(request)
    session = store.get_session(user_id, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    if body.pinned is not None:
        session = store.set_pinned(user_id, session_id, body.pinned)
    if body.title:
        session = store.rename_session(user_id, session_id, body.title)
    if session is None:
        raise HTTPException(status_code=404, detail="Chat not found.")
    return _session_dict(session)


@router.delete("/api/sessions/{session_id}", status_code=204)
def delete_session(request: Request, session_id: str) -> None:
    store: Store = request.app.state.store
    user_id = _user_id(request)
    if not store.delete_session(user_id, session_id):
        raise HTTPException(status_code=404, detail="Chat not found.")
    runtime = request.app.state.runtime
    if runtime is not None:
        runtime.drop(session_id)


class SteerRequest(BaseModel):
    id: str = Field(default="", max_length=64)
    text: str = Field(default="", max_length=STEER_MAX_CHARS)


@router.post("/api/sessions/{session_id}/steer")
async def steer(request: Request, session_id: str, body: SteerRequest) -> dict:
    """A message for the chat turn still running: ``injected`` (the engine has it) or ``queue``."""
    store: Store = request.app.state.store
    session = _session_or_404(store, _user_id(request), session_id)
    hub = steer_hub(getattr(request.app.state, "runtime", None))
    if hub is None:
        return {"state": STEER_QUEUE}
    state = await hub.steer(session.id, body.id, body.text)
    logger.info("steer session=%s state=%s", session.id, state)
    return {"state": state}


@router.post("/api/sessions/{session_id}/chat")
async def chat(request: Request, session_id: str, body: ChatRequest) -> StreamingResponse:
    settings: Settings = request.app.state.settings
    store: Store = request.app.state.store
    session = _session_or_404(store, _user_id(request), session_id)
    lock: asyncio.Lock = request.app.state.locks.setdefault(session.id, asyncio.Lock())
    if lock.locked():
        raise HTTPException(status_code=409, detail="This chat is already waiting on the agent.")
    providers = request.app.state.providers
    wanted = body.provider.strip()
    switched = bool(wanted) and wanted in providers and wanted != session.provider
    if switched:
        # The chat started on another engine: without this, a Claude turn kept running on Cursor.
        logger.info("chat session=%s moves from %s to %s", session.id, session.provider, wanted)
        store.set_provider(session.id, wanted)
        session.provider, session.agent_id = wanted, None
        runtime = request.app.state.runtime
        if runtime is not None:
            runtime.drop(session.id)
    provider = providers.get(session.provider)
    if provider is None:
        provider = next((item for item in providers.values() if item.info.available), None)
    if provider is None:
        raise HTTPException(status_code=400, detail="Unknown provider.")
    images = parse_client_images([item.model_dump() for item in body.images])
    files = parse_client_files([item.model_dump() for item in body.files])
    message = caption_for(body.message, len(images), len(files), body.language)
    question = (body.question or "").strip() or message
    if not message:
        raise HTTPException(status_code=400, detail="Message is empty.")
    logger.info(
        "chat session=%s model=%s mcp=%s files=%s",
        session.id,
        body.model.strip() or settings.model,
        bool(body.mcp and (body.mcp.servers or body.mcp.url)),
        len(files),
    )
    ha_history = bool(body.history_in_ha)
    if not ha_history:
        store.add_message(
            session.id,
            "user",
            message,
            json.dumps(image_events(images) + file_events(files), ensure_ascii=False),
        )
    # HA already owns titles and history. A rebuilt runtime DB looks like a first
    # turn even when the UI is showing an old chat — do not retitle from that.
    ha_owned = ha_history or bool(body.handoff.strip())
    if not ha_owned:
        store.rename_if_default(session.id, title_from_prompt(question))
    outbound = _with_ui_context(attach_files_to_message(message, files), body.origin)
    suggest = getattr(provider, "suggest_title", None)
    first_turn = body.title_now if ha_owned else len(store.list_messages(session.id)) <= 1
    want_title = first_turn and callable(suggest) and body.titles and needs_title_summary(question)
    # An agent id sent with an engine switch belongs to the old engine.
    sync_id = "" if switched else body.sync_agent_id.strip()
    if sync_id and session.agent_id != sync_id:
        store.set_agent_id(session.id, sync_id)
        session.agent_id = sync_id

    def on_agent_id(agent_id: str) -> None:
        store.set_agent_id(session.id, agent_id)
        session.agent_id = agent_id

    title_task: asyncio.Task | None = None
    if want_title:
        title_task = asyncio.create_task(
            asyncio.wait_for(
                suggest(question, "", api_key=body.api_key.strip(), model=body.model.strip()),
                timeout=25,
            )
        )

    await lock.acquire()
    if body.shorten_mcp_results is not None:
        request.app.state.shorten_mcp_results = body.shorten_mcp_results
    if body.change_history is not None:
        request.app.state.change_history = body.change_history
    runtime = request.app.state.runtime
    proxy = getattr(runtime, "proxy", None) if runtime is not None else None
    if proxy is not None:
        proxy.note_actor(
            session.id,
            _user_id(request),
            request.headers.get("x-ai-workspace-agent") or "Cursor",
            body.callback_key,
            approval_timeout=body.approval_timeout,
            tool_policy=body.tool_policy,
        )
    # MCP progress of this chat's tool calls (notifications/progress through the proxy), shown live.
    side: asyncio.Queue = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def on_progress(event: dict) -> None:
        # Called from the proxy's forward threads.
        loop.call_soon_threadsafe(side.put_nowait, _sse("tool_progress", event))

    if proxy is not None:
        proxy.watch_progress(session.id, on_progress)

    async def generate():
        parts: list[str] = []
        tools: list[dict] = []
        error: str | None = None
        final: str | None = None
        disconnected = False
        title_asked = False

        async def written_title(wait: bool) -> str | None:
            """The engine's title once it is there (``wait``: also wait for it), sent once."""
            nonlocal title_asked
            if title_task is None or title_asked or (not wait and not title_task.done()):
                return None
            title_asked = True
            try:
                raw = await title_task
            except Exception:
                logger.debug("title generation failed", exc_info=True)
                return None
            label = accept_generated_title(question, raw or "")
            if not label:
                return None
            if ha_owned:
                # Home Assistant checks it is still the automatic title and stores it.
                return label
            return store.apply_generated_title(_user_id(request), session.id, question, label)

        try:
            try:
                async for event in provider.send(
                    session,
                    outbound,
                    on_agent_id,
                    images=images,
                    mcp=body.mcp.model_dump() if body.mcp else None,
                    model=body.model.strip(),
                    effort=body.effort.strip(),
                    api_key=body.api_key.strip(),
                    handoff=body.handoff.strip(),
                    question=question,
                    prompt=body.prompt.strip(),
                    full_tools=body.full_tools,
                    allow_internet=body.allow_internet,
                    fresh=body.fresh,
                    no_tools=body.no_tools,
                    # Only when asked: providers in tests and older ones do not know the keyword.
                    **({"steer": True} if body.steer else {}),
                    **({"web_tools": True} if body.web_tools else {}),
                ):
                    if event.get("type") == "text":
                        parts.append(str(event.get("delta") or ""))
                    elif event.get("type") == "result":
                        final = str(event.get("text") or "")
                        continue
                    elif event.get("type") == "tool":
                        tools.append(
                            {
                                "name": event.get("name"),
                                "phase": event.get("phase"),
                                "text": event.get("text"),
                                **({"id": event["id"]} if event.get("id") else {}),
                            }
                        )
                    elif event.get("type") == "error":
                        error = str(event.get("message") or "The agent failed.")
                    if disconnected:
                        continue
                    if await request.is_disconnected():
                        disconnected = True
                        continue
                    yield _sse(str(event["type"]), event)
                    # The title is ready while the reply still runs: show it now, not after the reply.
                    early = await written_title(False)
                    if early:
                        yield _sse("title", {"type": "title", "title": early})
            except Exception as exc:
                logger.exception("chat failed session=%s", session.id)
                error = _public(settings, exc)
                yield _sse("error", {"type": "error", "message": error})
            answer = (final or "".join(parts)).strip()
            if error and not answer:
                answer = error
            if ha_history:
                store.touch(session.id)
            else:
                store.add_message(session.id, "assistant", answer, json.dumps(tools, ensure_ascii=False))
            if error is None and not disconnected:
                yield _sse("done", {"type": "done", "answer": answer})
                yield _sse("status", {"type": "status", "text": "Done."})
            if error is None and not disconnected:
                applied = await written_title(True)
                if applied:
                    yield _sse("title", {"type": "title", "title": applied})
        finally:
            lock.release()
            if title_task is not None and not title_task.done():
                title_task.cancel()
            if proxy is not None:
                proxy.unwatch_progress(session.id, on_progress)
                # A stopped turn: tell MCP servers about calls still open (notifications/cancelled).
                await asyncio.to_thread(proxy.cancel_session, session.id)
                # A stopped or failed turn leaves no MCP call to answer: its questions are cancelled.
                await asyncio.to_thread(proxy.elicitations.end_session, session.id)

    return StreamingResponse(
        with_pings(generate(), queue=side),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# A turn can wait on the user for a while (an MCP question in the chat). Comments keep Home
# Assistant's read timeout and proxies from closing the quiet stream.
PING_SECONDS = 15.0


async def with_pings(stream, every: float | None = None, queue: asyncio.Queue | None = None):
    """The chat stream with an SSE comment whenever nothing was sent for a while.

    The turn runs in one task of its own, so the SDK generators inside are always resumed from
    the task that started them; closing this generator cancels that task. queue: also carries
    events from outside the turn (MCP tool progress), sent between the turn's own.
    """
    queue = asyncio.Queue() if queue is None else queue
    done = object()

    async def pump() -> None:
        try:
            async for chunk in stream:
                await queue.put(chunk)
        except Exception as exc:  # noqa: BLE001 - handed to the reader below
            await queue.put(exc)
        finally:
            await queue.put(done)

    task = asyncio.create_task(pump())
    wait = PING_SECONDS if every is None else every
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=wait)
            except TimeoutError:
                yield ": ping\n\n"
                continue
            if item is done:
                break
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # noqa: BLE001 - only waiting for the turn to unwind
                pass


class ElicitationAnswer(BaseModel):
    key: str = Field(default="", max_length=200)
    action: str = Field(default="", max_length=20)
    content: dict[str, Any] | None = None


def _broker(request: Request):
    runtime = getattr(request.app.state, "runtime", None)
    proxy = getattr(runtime, "proxy", None) if runtime is not None else None
    return getattr(proxy, "elicitations", None)


@router.get("/api/elicitations")
def list_elicitations(request: Request, session_id: str = "") -> list[dict]:
    """Open questions to the user (without their answer keys)."""
    broker = _broker(request)
    if broker is None:
        return []
    return [item.public() | {"session_id": item.session_id} for item in broker.pending(session_id)]


@router.post("/api/elicitations/{item_id}")
async def answer_elicitation(request: Request, item_id: str, body: ElicitationAnswer) -> dict:
    """The user's click in Home Assistant: accept (with the form), decline or cancel.

    Needs the Runtime token and the card's key, which only Home Assistant was given.
    """
    broker = _broker(request)
    if broker is None:
        return {"status": "gone"}
    return await asyncio.to_thread(broker.answer, item_id, body.key, body.action, body.content)


@router.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})


@router.get("/app.js")
def script() -> FileResponse:
    return FileResponse(STATIC / "app.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/app.css")
def styles() -> FileResponse:
    return FileResponse(STATIC / "app.css", media_type="text/css", headers={"Cache-Control": "no-cache"})


def _session_dict(session: Session) -> dict:
    return {
        "id": session.id,
        "provider": session.provider,
        "title": session.title,
        "agent_id": session.agent_id,
        "created_at": session.created_at,
        "updated_at": session.updated_at,
        "pinned": bool(getattr(session, "pinned", False)),
    }


def _message_dict(item) -> dict:
    try:
        events = json.loads(item.events)
    except json.JSONDecodeError:
        events = []
    return {"id": item.id, "role": item.role, "content": item.content, "events": events, "created_at": item.created_at}


app = create_app()
