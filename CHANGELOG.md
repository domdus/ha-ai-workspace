# Changelog (integration)

The integration and the Runtime app have separate versions from 1.6.4b18 on. This file lists integration releases; Runtime changes are in [ai_workspace/CHANGELOG.md](ai_workspace/CHANGELOG.md) (older releases of both are there too). See [AGENTS.md](AGENTS.md#releases-and-versions).

## 1.6.8b10

- **Phone keyboard, calm in both Companion app variants.** Feedback on 1.6.8b9 from the Android app 2026.12.3 (resizes the page on every keyboard frame): while the keyboard opened, the chat jumped up and down until it came to rest; while it closed, the prompt field disappeared for a moment and a black block slid down where the keyboard had been.
- Cause: 1.6.8b9 held the chat at its old height while the page shrank, so the focused prompt field was below the visible area for a while. Android then scrolls the focused field into view itself after every resize (in the chat and in the Home Assistant shell), which was the jumping. When closing, 1.6.8b9 put the prompt field at its end position on the first frame, which was still under the keyboard (the field "disappeared"). It was never hidden with opacity; it was outside the visible area.
- New rule: **the focused prompt field never leaves the visible area.**
  - Opening, keyboard seen before at this width: on the keyboard's first frame the field jumps once to its final position above the keyboard, the chat's height changes once and its scroll position is set once (at the end stays at the end, when reading older messages the text at the bottom edge stays in place). The remembered keyboard now also applies when the start height differs a little (up to 48 px, e.g. a toolbar); it keeps the remembered difference.
  - Opening, first time on a device/width: the prompt field rides on top of the keyboard (plain layout in the Companion app, a transform where only the visible area shrinks). The chat text holds still and is corrected once at the end. From the next time on it jumps once.
  - Closing: the prompt field stays where it is, above the keyboard sliding away, and goes down once when the keyboard has settled. The area below it is painted in the panel's background color, not the page's. This also holds where only the visible area shrinks (app 2026.12.6 beta, Chrome, iOS): blur (or sending) no longer drops the field behind the still-visible keyboard.
  - End of a keyboard movement: size unchanged for 3 frames and 160 ms. When the final height is known (closing: the height before the keyboard; opening: the remembered keyboard) and not reached yet, a pause only counts as the end after 500 ms, so a stalling animation on a slow phone does not split into several jumps. At most 2 s.
  - If anything still scrolled the Home Assistant shell, it is put back once at the end.
- Considered: a `column-reverse` chat scroller (native bottom anchoring). Not done: the prompt field lives inside the chat's scroll container (sticky), and lazy loading of older messages, streaming anchor, swipe preview, search and the scroll-to-bottom button all compute with a positive `scrollTop`. The transition above needs no scroll write per frame either: the chat's `scrollTop` changes at most once per keyboard movement.
- The black area that may still show *below* the page in app 2026.12.3 (while the app's keyboard padding has not been released yet) is outside the WebView: the page cannot paint there. With 2026.12.6 (only the visible area shrinks) it does not exist.
- iOS, desktop and the floating chat: same logic. Desktop is unchanged; on iOS the prompt field now goes down when the keyboard is gone instead of at blur. Top margin and bottom safe area unchanged (applied once).
- Benchmark `tests/perf/keyboard_bench.mjs` (CI job keyboard-bench, `--max-moves 1`) now models Android's "scroll the focused field into view" after each resize, paints the page behind the panel black and adds a keyboard animation that stalls halfway. Per keyboard transition it fails when the prompt field moves more than once (except the very first opening, which rides on the keyboard), the chat text or the chat's `scrollTop` changes more than once, the prompt field is not fully visible in any frame, the shell/page scrolls, or the bottom row shows the black page. 1.6.8b9 fails it (prompt field hidden for 15–30 frames per transition, black bottom row, 3 jumps with a stalling keyboard); 1.6.8b10 passes with 400 and 120 turns.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b9

- **Phone keyboard: the prompt field jumps, it no longer trails the keyboard.** The Android Companion app (2026.12) resizes the page on every frame of the keyboard animation; the prompt field used to follow each of those frames ("rubber band") and the chat behind it was laid out and re-anchored on every frame, so its text shook. Now a keyboard movement is one transition with two states: keyboard closed and keyboard open. While the keyboard moves, the chat keeps its size and does nothing (no scroll corrections, no follow animation, no resize handling per frame); the prompt field changes its position exactly once, and the chat's scroll position is corrected once in the same step (at the end stays at the end; when reading older messages, the text at the bottom edge stays in place).
- When the keyboard was seen before on this device (same width, stored in the browser), the prompt field jumps to its final position on the keyboard's first frame and the keyboard slides in under it (and away from under it when closing). The very first time, the field is placed as soon as the keyboard has stopped (about 0.1 s after its animation).
- Start: focus or blur of the prompt field, or the first size change (e.g. the back button closes the keyboard without leaving the field). End: the size has not changed for 2 frames and 100 ms. One animation-frame loop that reads only the window and visual viewport size (no layout measurements), no CSS transitions, no timers.
- Replaces the per-frame keyboard code of 1.6.8b4–b6 (`keyboard_inset.js` → `keyboard_transition.js`) instead of adding to it. Top and bottom safe area stay applied once (1.6.8b5/b6). Where only the visible area shrinks (iOS, Chrome, WebView without app resize) the field is lifted as before, once per keyboard movement instead of per event. Desktop (mouse, keeps the prompt focused) is unchanged; the floating chat uses the same transition.
- The panel's content box (and the floating chat's) clips with `overflow: clip`, so the browser cannot scroll it while a transition holds the chat taller than the shrinking page.
- Tests: `test_keyboard_transition.mjs` (transition start/end with a frame clock, back button, no movement, memory, composer moves once in a simulated chat, wiring). Benchmark `tests/perf/keyboard_bench.mjs` (headless Chromium, real chat.js/chat.css, 400 turns) now also tracks every keyboard transition frame by frame: with `--max-moves 1` it fails when the prompt field or the chat text moves more than once. 1.6.8b8: 20 prompt-field moves and 20–36 chat-text moves per transition in the Companion-app scenario; 1.6.8b9: 1 and 1.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b8

- **Copy code blocks**: every code block (```` ``` ````) in a reply has a small copy button in its top right corner, like GitHub or ChatGPT. It is always visible (also on phones, no hover needed) and copies exactly the block's content: no language label, indentation and line breaks kept. A check mark and "Copied" confirm it briefly (all 15 languages). Clipboard API with the existing fallback for the Android app.
- Works in stored chats when they load, while a reply streams, in the floating chat, in the swipe preview (one button per block, also when Home Assistant restores a reply from its render cache) and with light and dark themes (Home Assistant theme colors).
- Inline code is not copyable by tap: it often sits in links and running text, where a tap must open the link and a long press must select text.
- The copy button under each reply (whole reply), quotes and tables are unchanged.
- Tests: `test_code_copy.mjs` (exact text, one button per block, cache restore, copied state, wiring, strings).
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b7

- **Plan limits colored by their own usage, always**: every window in the chat header and on the Usage page is at least as colored as its own percent says (yellow from 60 %, red from 85 %, so "W 98%" is red). Claude Code's status (`allowed_warning`, `rejected`) can only make the fullest window more urgent, never calmer; `allowed` changes nothing.
- **Reset time passed = stale**: a window whose reset time is over is no longer shown as a current value (it used to turn into a green "0%"). It keeps its last value in grey with "reset since" in the tooltip until the next `rate_limit_event` brings a fresh reading.
- Tests: `test_plan_header.mjs` checks W 98 % → red for every status, the 60/85 thresholds, the status only sharpening, and the expired reset.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b6

- **Phone keyboard**: the prompt field moves with the on-screen keyboard in one smooth motion when it opens and closes (Android Companion app on Home Assistant 2026.8+). The bottom safe-area inset (gesture bar) was applied twice: Home Assistant pads the panel by it and the panel's toolbar padded its content by it again. The Companion app animates that inset to 0 while the keyboard opens, out of step with the screen resize, so the doubled inset made the prompt field dip first and then catch up. Now, like the top since 1.6.8b5, the toolbar drops its own bottom inset where Home Assistant already pads the panel; the field sits above the gesture bar once, and with the keyboard open there is no bottom inset. Older Home Assistant (no padding) keeps the toolbar's inset.
- Where only the visible area shrinks (keyboard over the page, e.g. Android System WebView 139+ without an app resize, Chrome, iOS), the prompt field is lifted in the same event as the viewport change: no animation-frame delay, no minimum step or 120 ms throttle, no 280 ms / 60 ms timers after focus and blur. Desktop is not affected.
- A height-only resize (every keyboard frame in the Companion app) no longer measures the prompt field again; only a new width does.
- Tests: `test_composer_v166.mjs` now guards the new behavior (layout and composer CSS still as in 1.6.6, safe area once at top and bottom, no timers or throttles in the keyboard path) and `test_keyboard_inset.mjs` checks the lift frame by frame.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b5

- **Phone keyboard**: the prompt field follows the on-screen keyboard calmly again (Android Companion app), exactly like 1.6.6. The panel is registered as in 1.6.6 again (Home Assistant pads it by the safe area, top and bottom; no `handle_safe_area`), and the keyboard handling from 1.6.8b4 (`keyboard_chrome.js`) is removed. The composer, keyboard and viewport code is the same as in 1.6.6; a test compares it with a snapshot of 1.6.6.
- **Top edge**: still no empty band below the status bar. Where Home Assistant already pads the panel at the top (2026.8+), only the panel's toolbar drops its own top inset, so it counts once. Older Home Assistant (no padding) keeps the toolbar's inset; desktop is not affected. The bottom is untouched.
- Frontend and panel registration only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b4

- **Phone keyboard**: the prompt field no longer jerks in several steps when the on-screen keyboard opens or closes (Android Companion app). Since 1.6.7b2 the panel handles the safe area itself, and the app changes the bottom inset (gesture bar) in a different frame than the keyboard resize. While the keyboard is up the panel now uses no bottom inset (the keyboard covers the gesture bar), switched in the same animation frame as the composer offset; it returns only once the screen is full height again. The top fix from 1.6.7b2 is unchanged; desktop is not affected.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b3

- **Effort picker** under the prompt: no icon in front of the level any more; it now looks like the agent and model pickers next to it (text and dropdown arrow). The task form had no icon and is unchanged.
- Frontend only; the Runtime stays at 1.6.8b2 (no App update).

## 1.6.8b2

**New: Effort picker in the chat** (reasoning / thinking effort)
- A third compact dropdown **Effort** under the prompt, next to the agent and model pickers: **Standard**, then the levels the engine and model take (Minimal, Low, Medium, High, Extra high, Max). **Standard** sets nothing: the agent's own effort or the engine's and model's default applies (the menu names the agent's level, e.g. "Standard (Medium)"). The picker only shows when the engine and model support effort; for Home Assistant's own agents, models without effort and Runtimes older than 1.6.8b2 it is hidden, never an error.
- The choice is kept per chat (like the model), survives a reload and moves with the chat to another device; new chats start with Standard. "Continue in a new chat" keeps it. An agent switch or a Fallback agent keeps the level and moves it to the nearest one that agent's model takes.
- Levels per engine: **Claude** (Claude Agent SDK / Claude Code and Anthropic API): Opus 4.7+ and every 5.x model low–max incl. xhigh, Opus/Sonnet 4.6 without xhigh, Opus 4.5 low–high, Haiku none. **Codex**: what Codex lists per model (`supportedReasoningEfforts`, e.g. minimal–xhigh), else the OpenAI table. **Cursor**: the model's own effort parameter from Cursor's model list; models without one get no picker. **OpenAI / Azure** (`reasoning_effort`): GPT-5.6 and GPT-6 low–max, GPT-5.2–5.5 low–xhigh, GPT-5.1 low–high, GPT-5 minimal–high, o-series low–high, GPT-4.x and -pro none. **Gemini** 2.5+ low–high, **xAI** Grok 4.6+ low–xhigh, Grok 4.3/4.5 low–high, **DeepSeek** V4 low/high/max, **OpenRouter** (`reasoning.effort`) by vendor. Qwen, Ollama and compatible endpoints: none. An API that refuses a level still gets the request, without it.
- New option **Show effort picker** (Configure → Chat, on by default); YAML `effort_switcher`.
- The agent's **Effort** option has the same levels now (Default, Minimal … Max; Fast and High fast stay for existing Cursor agents); it is the chat's Standard.
- **Tasks**: optional `effort` on `ai_workspace.run_task` and an **Effort** field in the task form (only for agents whose model has levels). A Fallback agent of the run gets the same level.
- 15 languages; tests for the picker logic, the levels per engine, persistence and tasks.

**Runtime 1.6.8b2** (App update): takes the new levels for Claude, Codex and Cursor and lists Codex's and Cursor's levels per model. Older Runtimes keep working (minimum stays 1.6.3); the chat picker stays hidden for their engines and the agent's own effort applies as before.

## 1.6.8b1

**Security: users who are not administrators** (option **Allow normal users**, floating chat)
- **Read-only, with their own rights.** Until now a non-admin chat got Home Assistant's built-in MCP Server, whose Assist tools also switch devices and run scripts ("Turn on the light" worked). Now Home Assistant offers such a chat only the Assist tools that **read** (live states of entities exposed to Assist, date and time, timer status, templates), run in Home Assistant with the user's own login and context, never the owner's token or an admin flag. Tools that switch or change anything, scripts, the admin's MCP connections, HA-MCP, notes changes, the config catalog, worker jobs, shell, files and web search are neither offered nor callable; Home Assistant refuses every other call, for Claude, Codex, Cursor and cloud agents alike. The Runtime's MCP proxy refuses non-read calls as a second lock (existing read-only policy of agent tasks; no Runtime update needed). The agent is told so and answers that the chat can only look things up.
- **Home Assistant's own conversation agents** (e.g. OpenAI Conversation) are no longer offered to non-admins in the chat: they act on their own and cannot be limited to reading.
- **Usage and costs, Change History, approval cards** are for administrators only: the buttons and the chat's cost line are hidden for non-admins, and `/api/ai_workspace/usage`, `/activity` and the approval endpoints refuse them (403 / no cards). `suggest_new_chat` is only offered in administrators' chats. Text-to-speech usage is never booked on another user's chat.
- Chats stay strictly per user (checked on the server for every chat endpoint, `list_chats` / `read_chat` and cross-chat excerpts); new tests try foreign chat ids as non-admin and as admin. Tasks stay admin-only (they run unattended as an administrator, so they cannot be made safe per user).
- The option's description says what non-admins get, in all 15 languages; docs updated.
- Not changed: Assist requests of a signed-in non-admin (AI Workspace as the agent of Home Assistant's own Assist dialog or voice) keep Home Assistant's Assist tools with that person's login, as Home Assistant's own Assist does.

**Fixed**
- **Cross-chat excerpts only for a chat whose title is really named.** A message about the "Floating Chat" got an excerpt from the chat "TV Licht geht nicht an": with the word "chat" anywhere in it, a title whose only distinctive word ("Licht") appeared somewhere counted as named. Now a chat is picked only when its whole title stands next to the chat word ("im Chat Eigene Domain", "im Bewässerungschat"), a distinctive title word stands right before it ("im Media chat"), or a title of two or more words is quoted word for word. Two chats that fit equally: none. "The other / last chat" without a title no longer guesses the most recent chat (the agent can use `list_chats` / `read_chat`). Cross chat (automatic) no longer treats one topic word of a longer title as the whole title.

- Runtime unchanged (1.6.7); no App update.

## 1.6.7

Everything from 1.6.7b1 to 1.6.7b3. Runtime **1.6.7** (same code as 1.6.7b1, App or Docker image `ghcr.io/domdus/ha-ai-workspace-runtime:1.6.7`); recommended for the plan limits, minimum stays 1.6.3.

**Security**
- **`ai_workspace.run_task` is an administrator action.** A non-admin user could call it and the task ran with the owner's login and admin tools (with `allow_changes`, and the result returned to the caller). It is now an admin service, and the run itself refuses a caller who is not an administrator (*Unauthorized*). An administrator's call runs as that administrator; only calls without a user (automations, also triggered by hand or by **Run now**, and system calls) run as the owner.
- **New option "Assist without a user"** (Configure → Chat) for Assist requests without a signed-in person (voice satellites, `conversation.process` in automations). **Restricted** for new installations: no Home Assistant tools. **Administrator tools**: the MCP connections, notes, config catalog and web search set up here, never shell or files. Existing installations keep **Administrator tools** and get a notice under **Settings → Repairs** (**Submit** restricts, **Ignore** keeps). 15 languages.
- **Change History rollback no longer adds registry entries of other integrations**; only AI Workspace's own entities come back, under its own config entry.

**Improved**
- Web fetch and web search of cloud agents parse pages in the executor, not in the event loop.
- Plan limits in the chat header: every window has its own color; the 5-hour window is hidden when it is no limit; Claude's Opus / Sonnet weeks show on their own.

**Fixed**
- No empty band below the status bar in the AI Workspace panel on phones (Home Assistant 2026.9+ safe-area insets were applied twice).

## 1.6.7b3

**Security**
- **`ai_workspace.run_task` is an administrator action.** A non-admin user could call it (Developer tools, a dashboard script, the API) and the task then ran with the owner's login and admin tools, with `allow_changes` and the result returned to the caller. The action is now registered as an admin service, and the run itself refuses a caller with a user who is not an administrator (*Unauthorized*, also without a response). An administrator's call runs as that administrator. Only a call without any user runs as the owner (else the first active administrator): every automation, also one triggered by hand or by **Run now** on the Tasks page, and system calls such as the Supervisor's. A script started by a non-admin user is refused.
- **New option "Assist without a user"** (Configure → Chat): what Assist requests without a signed-in person get (voice satellites, `conversation.process` in automations). **Restricted** (default for new installations): no Home Assistant tools, notes, config catalog or web search, and the agent says that an administrator can allow it. **Administrator tools**: the MCP connections, notes, config catalog and web search set up here, never shell or files, as every request without a user got before. Existing installations keep **Administrator tools**, so voice satellites keep working, and get a notice under **Settings → Repairs** (**Submit** restricts it, **Ignore** keeps it). Texts in all 15 languages.
- **Change History rollback no longer adds registry entries of other integrations.** Restoring an entity's settings finds it by entity id or, when renamed, by its unique id; a registry entry that is gone is only added back for AI Workspace's own entities, under its own config entry. A taken entity id is a rollback error instead of an exception.

**Improved**
- Web page fetch and web search of cloud agents parse the page (up to 2 MB of HTML) in Home Assistant's executor, no longer in the event loop.

- Runtime unchanged (1.6.7b1); no App update.

## 1.6.7b2

- **No empty band below the status bar in the AI Workspace panel on phones** (Android Companion app, also iOS). Home Assistant 2026.9 and newer pads every custom panel by the safe-area insets unless the panel opts out; AI Workspace draws its toolbar with Home Assistant's own `ha-top-app-bar-fixed`, which already pads by the inset like a dashboard, so the inset was applied twice (top, and at the bottom below the composer). The panel is now registered with `handle_safe_area` on Home Assistant versions that know the option; older versions are unchanged. Desktop and the overlay drawer are not affected.
- Runtime unchanged (1.6.7b1); no App update.

## 1.6.7b1

- **Plan limits in the chat header: every window has its own color.** "5h 0% · W 67%" colored both values yellow (the chip took the higher window's color); now 5h, W and the model weeks are each green, yellow (from 60 %) or red (from 85 %) by their own percentage, as on the Usage page bars.
- **The 5-hour window is hidden when it is no limit**: when Claude Code / Codex does not report it, reports it as no limit, or reports only 0 % without a reset time (plans without a 5-hour limit). A real window at 0 % with a reset time stays. Usage page, tooltips and aria labels follow the same rule.
- Claude's **Opus / Sonnet week windows** (`seven_day_opus`, `seven_day_sonnet`) show as their own items ("W Opus 61%") when Claude Code reports them; before, such a reading could end up in the 5h value.
- Runtime **1.6.7b1** (parser: windows by type, `session_absent`, model weeks). Recommended, not required: with an older Runtime the header already colors per window and hides 0 % without a reset time; minimum stays 1.6.3.

## 1.6.6

Everything from 1.6.6b1 to 1.6.6b7. Runtime **1.6.6** (same code as 1.6.6b2, App or Docker image `ghcr.io/domdus/ha-ai-workspace-runtime:1.6.6`); needed for the new Claude sign-in and for web search in tasks, minimum stays 1.6.3.

**Important: Claude plan users must sign in again**
- **Claude plan sign-in now runs through Claude Code's own `claude auth login`** (bundled, unmodified CLI on the Runtime), because Anthropic's rules forbid third-party apps to collect, store or pass on Claude.ai tokens. AI Workspace only shows Anthropic's link and passes the pasted code on.
- Old Plan tokens keep working until then; **Settings → Repairs → Sign in to Claude again (new sign-in method)** shows the steps. After the new sign-in the old tokens are removed from the Runtime and all agents.
- The agent's key field now takes only Anthropic API keys (`sk-ant-oat…` Plan tokens are refused with an explanation). Sign-in steps for Claude and Codex are marked experimental.

**New**
- **Web search in read-only tasks**: tasks without "Allow changes" can search the web and fetch pages (e.g. news summaries). New task option **Allow web search** (`allow_web`, on by default); the agent's Allow internet stays the kill switch.
- **Dictation fallback to a Home Assistant speech-to-text engine** (e.g. Whisper/Wyoming) when the browser cannot dictate (Brave, no Web Speech API, recognizer errors). New option **Fallback speech recognition** (Automatic, None or a specific engine).

**Improved**
- Tool steps show the **real tool name instead of "tool"**, with readable names in 15 languages (e.g. "Zustand abfragen · light.kueche").
- HA-engine dictation records with an AudioWorklet (no deprecation warning), sends 16 kHz mono PCM, shows the input level and skips silent recordings.
- Plan limits come only from what Claude Code reports in the chat (no extra usage calls).

**Fixed**
- Empty news task runs: task runs got no web tools at all and the agent suggested "Allow changes".
- HA engines such as Wyoming got 48 kHz audio with a WAV header.

## 1.6.6b7

- **Tool steps in the chat show the real tool again, not "tool".** With the Claude SDK engine, the result of a tool call comes without the tool's name; the chat replaced the step's name with that generic "tool" (e.g. "1 Tool aufgerufen" → "tool"). The end of a step now keeps the name of its start, live, after a reconnect and in stored chats (older chats show the right name again after the update, no migration needed). Home Assistant also fills the name in from the start event before streaming and storing the step.
- **Readable tool names** in 15 languages for common tools: e.g. `mcp__mcp__ha_get_state` → "Zustand abfragen", `mcp__notes__workspace_notes` → "Notizen aktualisieren", `mcp__chats__read_chat` → "Chat lesen"; with the target entity when the call names one ("Zustand abfragen · light.kueche"). Other tools show their name without the `mcp__server__` prefix.
- Runtime unchanged (stays **1.6.6b2**).

## 1.6.6b6

- **Dictation via a Home Assistant speech engine records with an AudioWorklet** instead of the deprecated ScriptProcessorNode (no more deprecation warning in Brave/Chrome). Browsers without AudioWorklet still use the old path.
- Audio always goes out as 16 kHz mono PCM (resampled in the browser when the microphone runs at another rate).
- The mic button shows the input level while recording; a recording with only silence is not sent to the engine.
- Runtime unchanged (stays **1.6.6b2**).

## 1.6.6b5

- Fix for 1.6.6b4 (hassfest failed: `ffmpeg` added to after_dependencies for converting webm/ogg recordings). Same features as 1.6.6b4; install this instead. Runtime stays **1.6.6b2**.

## 1.6.6b4

- **Dictation fallback**: with Speech to text = Browser, browsers that cannot dictate (Brave, no Web Speech API, recognizer errors such as `network`/`service-not-allowed`, or no result) now record the microphone and use a Home Assistant speech-to-text engine instead. The switch is remembered in that browser; a one-time hint names the engine. Microphone permission errors still show the permission hint.
- New option **Fallback speech recognition** next to Speech to text: Automatic (default, local engines like faster-whisper/Wyoming first), None, or a specific HA engine. 15 languages.
- Recorded audio reaches HA engines as 16 kHz, 16-bit mono PCM with matching metadata (resampled if needed; webm/ogg via ffmpeg). Fixes chosen HA engines such as Wyoming getting 48 kHz audio with a WAV header.
- Runtime unchanged (stays **1.6.6b2**).

## 1.6.6b3

- Fix for 1.6.6b2 (hassfest failed; sign-in step links moved into description placeholders); removed the unused `/api/oauth/usage` parser. Install this instead of 1.6.6b2. Runtime stays **1.6.6b2**.

## 1.6.6b2

- **Claude plan sign-in now runs through Claude Code's own login** (`claude auth login` of the unmodified, bundled Claude Code CLI on the Runtime). Reason: Anthropic's rules forbid third-party apps to collect, store or pass on Claude.ai tokens ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance)). Claude Code keeps and refreshes the login itself; AI Workspace only shows Anthropic's link and passes the pasted code to Claude Code's prompt. Status (account e-mail, plan) comes from `claude auth status`.
- **Re-login required for Claude plan users:** old Plan tokens (from `claude setup-token`, on the Runtime or on an agent) keep working, and Settings → Repairs shows **Sign in to Claude again (new sign-in method)** with the steps. After the new sign-in the old tokens are deleted from the Runtime and removed from all agents.
- The agent's key field takes only Anthropic API keys; a pasted `sk-ant-oat…` Plan token is refused with an explanation.
- Sign-in steps for Claude and Codex are labelled **experimental** and say what they mean (own login, plan limits incl. Anthropic's Agent SDK rules / OpenAI's Sign in with ChatGPT terms, terms may change, turn off extra usage), in all 15 languages.
- Plan limits come only from what Claude Code reports in the chat (no extra usage calls).
- The sign-in is offered only by Runtimes **1.6.6b2** or newer; older Runtimes show an update hint instead. Minimum Runtime stays 1.6.3.

## 1.6.6b1

- **Web search in read-only tasks**: web search and page fetch only read, so tasks without "Allow changes" can use them (e.g. a news summary). Cause of empty news runs: task runs sent the Runtime no web tools at all (Claude Code got neither WebSearch nor WebFetch); the agent then tried a worker job, was refused, and suggested turning on "Allow changes".
- New task option **Allow web search** (`allow_web`, default on, also for existing tasks), independent of Allow changes: switch on the Tasks page and field of `ai_workspace.run_task`. Off removes the web tools. The agent's **Allow internet** stays the kill switch (switch greyed out with a hint).
- Runtime agents get only the engine's web search and page fetch in tasks (Claude `WebSearch`/`WebFetch`, Cursor `webSearch`/`webFetch`, Codex live web search), never shell or file tools.
- Task guard sorts tools by effect: HA writes, config/script/automation edits, files, shell, remote commands and worker jobs (`agent_run`, whatever the server's hints say) are changes; web, HA reads and chat reads are not. Read-only tasks still cannot start worker jobs.
- Task guidance: without a web tool the agent says so in one sentence and never recommends "Allow changes" for research; refusal texts no longer point there.
- Runtime **1.6.6b1** (needed for web search in tasks on Claude, Cursor and Codex; older Runtimes run tasks as before, without web). Minimum stays 1.6.3.

## 1.6.5

Everything from 1.6.5b1 to 1.6.5b18. Runtime **1.6.5** (same code as 1.6.5b9, App or Docker image `ghcr.io/domdus/ha-ai-workspace-runtime:1.6.5`); recommended, minimum stays 1.6.3.

**New**
- **Push notifications** to the companion app for replies, job results and approvals in chats you are not looking at (only while AI Workspace is not in the foreground).
- **Tasks page in Home Assistant's look** (HA form, dropdowns, switches); push target by device name; a task push opens the task chat.
- **Approval cards say why** a call needs approval (agent-worker 0.7.9) and offer "Allow for this job".
- **Current models by default** (OpenAI, OpenRouter, Gemini, speech models) with a Repair per agent when a model is deprecated or shut down.
- **Marketplace ready:** install from **Settings → Marketplace**; integration categories in the manifest.

**Improved**
- Confirm dialogs get their × back; action buttons in one row, also on phones.
- Model lists sorted sensibly (configured, favourites, newest first); voice lists follow the model.
- Replaced job approvals take the old card's place.
- Agents no longer poll after starting background jobs and answer in your language.

**Fixed**
- Worker job notices arrive again without `agent_approve`; no extra notice turn for a result the agent already has.
- No more announced "new chat" hint that never appears.
- Composer swipe reaches every chat and never dead-ends.
- Header no longer jumps when the approvals badge appears.
- Chat search clears when closed.
- No cross-chat excerpt in automatic turns (job notices, background, tasks, fallback).

## 1.6.5b18

- **No excerpt from another chat in automatic turns**: Worker-Job notices ("[Worker-Job … abgeschlossen: …]") no longer get a "Chatübergreifend" excerpt. Cause: a chat named in the notice text was still picked (named-chat rule ignores the Cross-chat switch), so `notice is None` alone did not stop it.
- Same for "In background" / continued chats, queued steer messages, task runs (`run_task`) and Fallback handoffs: no new excerpt and none carried over from an earlier turn.
- Very short messages without a chat word ("Status?", "weiter", "ja bitte", "TV Licht?") never get an automatic excerpt; naming a chat ("Bewässerungschat?") still works.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b17

- **Chat search no longer stays filtered**: closing the search (icon, Escape, closing or collapsing the sidebar, New chat) clears the query and shows all chats at once; a search answer still on its way is aborted and ignored.
- The search box stays open while it filters (a hidden box never filters); reopening starts empty.
- New ✕ inside the search field clears the query (all chats right away, also when the text is deleted).
- Swipe between chats and the chat cache always use the full list.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b16

- **Tasks page in Home Assistant's look**: the task form is HA's own `ha-form` with selectors (as in HA's config dialogs): text fields, HA time input (hours/minutes, no Android clock dialog), weekdays as HA checkboxes, number field, HA dropdowns, `ha-switch` for "Allow changes" with helper text.
- **Push target by device name**: dropdown with your own phones first, then other people's phones, other notify services and entities, plus "None"; own values can still be typed, unknown existing values stay.
- New endpoint `/api/ai_workspace/tasks/notify_targets` (admin, user-scoped).
- Buttons as `ha-button` (Save, Save and open in automation editor, Cancel), footer laid out like an HA dialog.
- Task rows like HA list items: `ha-switch`, name, schedule, status chips; Run now / Edit / Open in automation editor / Delete in an overflow menu (Delete keeps its confirm dialog).
- Fields with errors are marked in the form. Without `ha-form` (older HA) the previous controls stay.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b15

- **Home Assistant dropdowns on the Tasks page**: schedule, unit, agent and delivery are HA's own `ha-select` (outlined field, floating label, menu anchored below the field, selected item in the primary colour) instead of the native select, which on Android opened the system radio dialog.
- Same for choice fields in approval cards (MCP elicitation).
- Values, change handling, keyboard and themes unchanged; Escape in an open menu closes only the menu. Without `ha-select` (older HA) the native select stays.
- Time field and notify target stay as they are (native time picker; free text with suggestions).
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b14

- **Task push opens the task**: a run_task push to a companion app (`notify.mobile_app_*`) now carries a deep link: tapping it opens the task chat (delivery "Task chat and push"), or the Tasks page (push only, or no chat yet). Android `clickAction`, iOS `url`.
- One notification per task: `tag` `ai_workspace_task_<task>`, so a new run replaces the previous push; same group/channel as the chat pushes.
- Other notify targets (e-mail, persistent_notification, notify entities) still get only title and message.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b13

- **Current speech models** (checked against the providers' deprecation pages and LiteLLM on 2026-12-15):
  - OpenAI speech-to-text `gpt-transcribe` (was `gpt-4o-mini-transcribe`; `whisper-1` and the gpt-4o transcribe models shut down 2027-02-26). It takes `languages[]` instead of `language`; a 400 retries without the hint, another model error falls back once to `gpt-4o-mini-transcribe` until its shutdown.
  - OpenAI text-to-speech `gpt-realtime-2.1-mini` (was `gpt-4o-mini-tts`; `tts-1`, `tts-1-hd` and `gpt-4o-mini-tts` shut down 2027-01-06). It does not answer on `/audio/speech`, so read-aloud now opens a short Realtime WebSocket session per clip (PCM 24 kHz → WAV, voices marin/cedar/…, no fable/nova/onyx). If the session fails, `/audio/speech` with `gpt-4o-mini-tts` takes over until 2027-01-06. Priced from the reported text/audio tokens.
  - Gemini speech-to-text `gemini-transcribe-1` (dedicated model, `audioTranscriptionConfig`; falls back to the prompt route on `gemini-3.8-flash`). Gemini TTS `gemini-3.8-flash-tts` / `-lite-tts` (2.5/3.1 preview TTS end 2026-12-18); a 400 retries without `languageCode`. Voice `Rasalgethi` spelled as Google does.
  - OpenRouter no longer lists any OpenAI voice: TTS default `google/gemini-3.8-flash-tts` (asks for wav, Gemini has no mp3 there), choices ElevenLabs v4 turbo and Grok voice; STT default `openai/gpt-transcribe` plus Scribe v2, Voxtral, Nova-3, Whisper large-v3-turbo.
- **The voice list follows the model** (Realtime, Gemini, ElevenLabs, Grok voices); a stored voice the model lacks is replaced by its default when speaking.
- **Repairs for speech models**: one per agent and option (speech-to-text, text-to-speech), confirm to switch, never silent; the pickers mark old models (⚠ / ⛔ → successor). A model OpenRouter no longer lists counts as shut down there. Texts in all languages.
- Weekly sync covers speech: speech successors, OpenRouter's speech lists in `model_lifecycle.json`, speech defaults in the PR report, Realtime voice prices.
- OpenAI-compatible servers keep their speech names (`whisper-1`, `tts-1`); Home Assistant's own STT/TTS engines are untouched.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b12

- Fix for 1.6.5b11 (hassfest): the model repairs use separate texts with a fix flow (replacement known) and without one, as Home Assistant requires. Same behaviour otherwise.
- Integration only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b11

- **Current models by default**: OpenAI `gpt-6.2-sol` (was `gpt-5`, shut down 2026-12-11), OpenRouter `openai/gpt-6.2-sol`, OpenAI-compatible `gpt-6.2-sol`. Favourites: OpenAI gpt-6.2-sol / gpt-6.3-astra / gpt-6.1-terra / gpt-6-luna, Claude 5.5 + fable-5-2, Gemini 3.8-flash / 4-carbon / 4-neon / 4-hydrogen / 3.5-flash-lite, Grok 4.7 / 4.6 / 4.5, DeepSeek flash / v4-pro. Gemini speech-to-text no longer offers 2.5 models.
- **Model lists sorted sensibly**: configured model first, favourites, then by family and newest version (gpt-6 > gpt-5 > o-series, Claude by generation, Gemini/Grok by version); deprecated models at the end, shut-down models left out. Program-gated ids (rosalind, daybreak, cyber, healthcare, law, mythos), `-latest` aliases, Codex variants, previews/experiments, fine-tunes, deep-research and multi-agent ids stay hidden unless configured. OpenAI's own `shutdown_date` counts.
- **Claude SDK** agents offer the Claude Code aliases `opus` / `sonnet` / `haiku` / `fable` on top; **Codex** agents get the model list of the Runtime (`/api/models/codex`).
- **Repair per agent** whose model is deprecated or shut down, with a fix that switches to the replacement on confirm (never silently). The model pickers mark such models (⚠ / "shut down → replacement"); a provider's "model not found" error names the replacement.
- Weekly LiteLLM sync also refreshes `model_catalog.json` and the new `model_lifecycle.json`; its PR flags defaults/favourites with a shutdown date.
- Integration and frontend only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b10

- **Composer swipe works again** (regression since 1.6.5b4, Android app): once the carousel had walked to the last chat, "next" found nothing ever again – not even a chat with a new reply – and the page-wide carousel kept that state across remounts, so the swipe looked dead.
- Now never a dead end: a chat with an unread reply is always ahead (also one visited before), and after a pause with every chat visited the next swipe starts a new round (unread, pinned, by recency). Back still walks back.
- Gesture listeners moved into `chat_swipe.js` (`bindComposerSwipe`); errors in a swipe step are logged to the console and the drag is cancelled instead of getting stuck. A broken preview card no longer blocks the switch.
- New end-to-end-ish test `tests/test_swipe_composer_dom.mjs` (real composer markup of both variants, touch drags).
- Frontend only; Runtime stays **1.6.5b9** (no App update).

## 1.6.5b9

- **Approval cards say why a call needs approval** (agent-worker 0.7.9 `readonly_reason`): a small muted line "Why approval:" under the command/script, e.g. "iptables -t nat -A … is not a listing option … [in: …]" (the command part in monospace, long reasons cut with "more").
- On every card kind: polled worker jobs (`agent_jobs`), the Runtime's worker fallback and MCP elicitations (`_meta["io.github.domdus/approval"]`). Older workers send no reason: nothing is shown.
- Label in all languages.
- Runtime **1.6.5b9** (passes the reason on; App update). An older Runtime still works, its cards just show no reason.

## 1.6.5b8

- **Push only when AI Workspace is not in the foreground** (feedback on 1.6.5b3): a push also came while you were in AI Workspace, just in another chat. Inside the app the blue unread dots are enough.
- New rule: no push while any browser tab or HA app of yours has the AI Workspace frontend loaded in a visible page – whatever chat or HA panel it shows. App in the background, tab hidden or page closed: push as before (re-checked a few seconds after the event).
- The page reports its visibility (heartbeat every 15 s while visible, at once when hidden or left); the reporter keeps running on other HA panels after the chat view is closed. One notification per chat (tag) and clearing it when the chat is opened stay.
- Option texts updated in all languages.
- Integration and frontend only; Runtime stays **1.6.5b7** (no App update).

## 1.6.5b7

- **No more announced hint that never appears** (field case "Tailscale-Netze verbinden"): the agent called `suggest_new_chat`, the anti-spam limits dropped the call, but the tool answered like a shown hint – so the agent replied only "see the hint below your answer", and there was none.
- The tool result now tells the truth: shown → "Hint shown below your answer."; dropped → "No hint will be shown. Do not mention a hint and do not call this tool again in this turn; answer normally."
- The suggestion is additive: prompt and tool description require a real short answer first, never only a pointer to the hint, and the hint is mentioned only when it is shown.
- When you ask for a new chat yourself ("mach dafür einen neuen Chat auf", "start a new chat for this"), the timing and similar-title limits no longer apply (length check and one per turn remain).
- Runtime **1.6.5b7** (prompt text; App update).

## 1.6.5b6

- **Header no longer jumps when the pending-approvals badge appears or goes away** ("⚠ 1" pill at the right of the chat title, field case Android app, dark theme): the header grew taller with the badge and shrank after approving, the chat content jumped both times.
- The badge is now a fixed 24px pill whose box adds no height to the title row; header height is identical with and without it (standard and HA-components composer, light/dark, desktop and phone, swipe preview header). Horizontally only the title's ellipsis moves.
- New layout test `tests/test_header_badge_layout.mjs`.
- Frontend only; Runtime stays **1.6.5b2** (no App update).

## 1.6.5b5

- **No extra notice turn for a job result the agent already has** (field case "Tailscale-Netze verbinden"): the agent waited for its worker job with `agent_job` in the same turn and answered with the result; the automatic "Worker job finished" notice then started a turn that only said "already in my last answer" (tokens, noise, push).
- Job tool results of a turn (`agent_run` / `agent_job` / `agent_jobs` …, also in the Runtime's shortened tool details) and approval cards asked inside the running turn mark that job state / approval digest as seen for the chat; no notice is created for it, a queued one is dropped, and the marks are stored with the reply, so a notice is also skipped when the chat's latest reply already contains the result. Stored across restarts.
- Events the agent did not see (a job that ends after the turn, a new approval) still get exactly one notice.
- Integration only; Runtime stays **1.6.5b2** (no App update).

## 1.6.5b4

- **Composer swipe reaches every chat again**, not only the pinned (and unread) ones. Cause: after a minute without a swipe (reading a chat) or a remount of the chat view, the carousel started over at the top of the order – "next" from the first pin went to the second, from the second back to the first, so unpinned chats were never reached.
- Now the sequence continues where it stands: chats already seen stay behind (swipe back), the rest follows in the order unread → pinned → all other chats by recency; a new unread reply comes next. One carousel per page, so a remount keeps it. Previews stay lazy (only the two neighbours, bounded cache).
- Frontend only; Runtime stays **1.6.5b2** (no App update).

## 1.6.5b3

- **Push notifications** to the Home Assistant companion app when something happens in a chat you are not looking at: a finished reply (also background and job notice turns), a worker job result, a waiting approval ("Freigabe nötig: ssh root@host …").
- Only when none of your pages shows that chat (pages report the visible chat every 15 s); checked again 5 s after the event. Tasks keep their own notify target.
- Goes to the companion apps registered by the chat's user (`notify.mobile_app_…`), or to notify services picked in the options. Tapping opens the chat; one notification per chat (tag), cleared when you open it.
- New options section **Push notifications**: master switch plus replies / job results / approvals (all on by default) and optional targets. All languages.
- Integration and frontend only; Runtime stays **1.6.5b2** (no App update).

## 1.6.5b2

- **Worker job notices arrive again** (field case "Totalausfall durch überbuchten Speicherpool"): the poller skipped every MCP connection without `agent_approve` – agent-worker offers it only with `APPROVAL_TOOL=true` (off by default), so its jobs were never watched. Now `agent_jobs` alone is enough; notices go out after the turn ends, also with no page open, once per job and state/approval. Without `agent_approve` the approval notice asks the agent to call `agent_job` once, which brings the approval card.
- **"Allow for this job"** on approval cards (tooltip: further commands of this job on that host without asking again) – also on elicitation cards of agent-worker 0.7.7 (its `grant` field, which before turned the card into a form). All languages.
- **Replaced approvals:** when the worker withdraws a job's approval and asks again with a changed command, the new card takes the old one's place with a small "changed" marker.
- Agents: no polling loop after starting background jobs (end the turn, updates come by themselves), no promised follow-ups or invented card options, short status answers; every text, also progress sentences, in the user's language.
- Runtime **1.6.5b2** (prompt and approval form); minimum stays 1.6.3.

## 1.6.5b1

- **Confirm dialogs get their close × back, top left in the heading row** (Home Assistant's dialog header, like the original rollback "Restore" confirm), and the separate **Cancel** button is gone. The ×, Escape and tapping the backdrop cancel. Applies to deleting a chat, deleting a task, the rollback confirms and "Continue in a new chat" / "Continue in <chat>". Reverts the 1.6.4b17 "no ×" look.
- Only the action buttons sit bottom right, in **one row** also on a ~390px phone: new chat "In background" + **Switch**; existing chat "New chat" + "In background" + **Switch**; delete and rollback a red action button. Closing "Continue in a new chat" never dismisses the agent's suggestion.
- Integration and frontend only; Runtime stays **1.6.4** (no App update).

## 1.6.4

Everything from 1.6.4b1 to 1.6.4b29. Runtime **1.6.4** (same code as 1.6.4b17, App or Docker image `ghcr.io/domdus/ha-ai-workspace-runtime:1.6.4`); recommended, minimum stays 1.6.3.

**New**
- **Swipe between chats** (phones): drag the empty message box, the whole view follows with a live preview of the neighbouring chat. Option, on by default.
- **Continue in a new chat:** button under every reply; agents may suggest a new or existing chat for an unrelated topic (option "Suggest a new chat").
- **Worker jobs report back** in the chat by themselves when done, failed or waiting for approval (option, on by default).
- **Pending approvals** independent of the chat turn: late and repeated job approvals get a card, plus "Allow for this job on this host".
- **Approval notification** setting (`approval_notify`: off / notification / push).
- **Separate Runtime version:** integration-only releases no longer trigger an App update; both versions in diagnostics and `/api/ai_workspace/health`.

**Improved**
- Long chats load paged (newest ~40 turns first) and render faster.
- Rotation and resizing keep the reading position.
- Cross-chat excerpts only on strong matches, at most one per message.
- Confirm dialogs in HA look (no ×, Cancel button); deleting a task uses the app dialog.
- Approval cards fit phone screens, Allow/Deny always reachable.
- HA components theme: queue and steer chips share one shape.

**Fixed**
- Answered approval cards no longer come back; the × always works.
- Bare URLs in bold/italic open the right address.
- Back navigation shows the previous chat with its own usage line.
- Dictation no longer refills the input after sending.
- No false "reply cut off" after switching apps on Android; the note names the real cause.
- Unread dots in the chat list match the header badge.

## 1.6.4b29

- **Swipe preview looks exactly like the chat:** the neighbouring chat's card is now built by the same code as the real chat view, so the switch is invisible.
  - **Header:** the real header with the target chat's title and its usage line (tokens, plan 5h / week, $, turns); the usage summary is prefetched with the chat's page and shown in the real header right after the switch too.
  - **Messages:** the newest 10 messages painted by the real renderer: markdown (bold, lists, code), user bubbles, tool steps collapsed, reply rows with copy / read aloud / continue / history icons and time (inert in the preview). Not loaded yet: the real loading skeleton.
  - **Composer:** a copy of the real composer (placeholder, attach / mic / send, agent and model pickers with the target chat's agent and model, its draft), without ids or listeners, inert and hidden from screen readers.
- Performance: the two neighbours' cards are prebuilt while the browser is idle (after a chat opens and after each switch) and reused for every drag while they still match; nothing is built per frame. Parked cards stay hidden without a compositor layer of their own.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b28

- **Unread dot in the chat list fixed:** after opening AI Workspace the chat list button could show the blue unread dot while no chat in the list had one (pinned or not). A row built when the list was drawn got its "unread" flag before its content was attached, so the flag was set but the dot was never drawn; it only appeared after the next quiet list poll (up to a minute), and every time the list was redrawn (new chat, new title, pin) the dots were lost again.
- The row dot is now drawn after the row is complete, and the badge on the chat list buttons and in the panel header is computed from the rows that **show** a dot (a flagged row without its dot gets it first). Badge visible ⇔ at least one chat in the list shows the dot, in the pinned and normal section, anywhere in the list; live when a reply arrives and when a chat is read (also via swipe).
- New regression test `tests/test_unread_marks.mjs`.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b27

- **Swipe preview shows the end of the chat:** while you drag, the neighbouring chat's preview now stands at its **bottom**, newest message right above the message box, exactly where the real chat will be after the switch. Before, a long last reply showed its beginning (texts were cut from the end and clamped to a few lines), so the view jumped when the card snapped in.
- Each message in the preview keeps its **end** (long replies are shortened at the start), line breaks and paragraphs stay. Same spacing as the real chat (gap, space under the newest message, composer area as tall as the real one). A short chat starts at the top under the header, as it does after opening.
- The preview is scrolled to its end while still hidden, again once fonts are loaded, when skeleton lines are replaced by the loaded messages and when it comes into view.
- After the switch the real chat is pinned to its bottom and held there until its height is stable (fonts, lazily rendered messages) **before** the preview fades out: no jump.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b26

- **Swipe between chats like Android's gesture bar:** while you drag on the empty message box, the **whole chat view** (header with title and usage line, messages, composer) follows the finger, and the neighbouring chat slides in right next to it as a live preview (its title and newest ~10 messages; skeleton lines until it has loaded, then filled in). Subtle gap, rounded corners and a slight scale-down while dragging.
- **Direction as on Android:** finger left → right = **next** chat in the carousel order (unread newest first, then pinned, then the rest by recency); the open chat slides out to the right, the next one comes in from the left. Right → left = back to the chat you came from. At either end a rubber band. The order stays frozen while you swipe, as before.
- **Release:** past about 35 % of the width or with a quick flick the chat switches (snap ~250 ms, ease-out); otherwise it springs back. The switch uses the normal open path (address/history, cache, paged history, usage line, marked as read) and swaps preview and real view without a jump, at the bottom of the chat. A reply that is still running in the target shows live after the switch.
- Both neighbours are prefetched when a drag starts, the next ones after every switch (memory only, newest page).
- The title toast on a switch is gone (the preview shows the title, with the unread dot or pin); light haptic stays.
- First-time hint: the whole view slides about 40px to the **right** and back, twice (text only with "reduce motion"; snaps are instant then too).
- Touch only; desktop unchanged. Same option (**Swipe between chats**, on by default); description updated in all 15 languages.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b25

- **Swipe direction back to the 1.6.4b23 mapping (gallery/carousel):** swipe from right to left (bar pushed to the left) = **next** chat in the carousel order; swipe from left to right = **previous** chat / back to where you started. Everything else from 1.6.4b24 stays (bounce follows the finger, 24px edge exclusion, carousel order).
- First-time hint: the composer slides about 40px to the **left** again and springs back, twice (text only with "reduce motion"); hint text unchanged.
- Option description under Chat back to the 1.6.4b23 wording in all 15 languages.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b24

- **Swipe direction swapped (slider model):** the composer bar is now pushed like a slider, not paged like a gallery. Swipe from left to right (bar pushed to the right) = **next** chat in the carousel order (unread newest first, then pinned, then the rest by recency); swipe from right to left (bar pushed to the left) = **previous** chat / back to where you started. The bounce at either end follows the finger as before; the 24px screen-edge exclusion (Android back gesture) is unchanged.
- First-time hint: the composer now slides about 40px to the **right** and springs back, twice (text only with "reduce motion"); the hint text stays "← → Swipe to switch between chats".
- Option description under Chat updated in all 15 languages.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b23

- **Swipe through all chats (carousel):** swiping on the empty message box now goes through every chat, not only those with a new reply. Order: chats with an unread reply (newest first), then pinned chats (sidebar pin order), then all other chats by recency, as in the sidebar. Swipe left = next chat, swipe right = previous one, back to the chat you started from. At either end a short rubber-band bounce, no wrap-around.
- The order is frozen while you swipe: opening (and so reading) a chat does not reshuffle it. It is taken fresh after about a minute without swiping or when you open a chat another way (chat list, link, back button).
- The note on a switch shows the chat title plus a blue dot (unread reply) or a pin (pinned chat).
- First-time hint: besides the text ("← → Swipe to switch between chats") the composer slides about 40px to the left and springs back, twice, so it is clear the bar can be swiped. With "reduce motion" on: text only.
- Option renamed to **Swipe between chats** (same option, still on by default); all 15 languages.
- A horizontal drag now swallows the follow-up tap for 300 ms (was 450 ms).
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b22

- **Swipe on the composer to the next chat with a new reply (phones and tablets):** while the message box is empty, swiping left on it opens the next chat with an unread reply (the chats behind the blue dot on the chat-list button), newest reply first; further left swipes walk through the rest – each opened chat counts as read, as before. Swiping right goes back to the chat you came from with the last left swipe. Nothing to go to: a short bounce, nothing else.
- Only on the input row of the composer (standard and HA components), never on the messages. Text in the box, a tap (mic, attach, send, agent/model pickers), vertical scrolling and touches at the left/right screen edge (Android back gesture) stay as they are. The composer follows the finger a bit; on a switch a short note shows the chat title, with a light vibration where the device supports it.
- A one-time hint ("← Swipe to the next chat with a new reply") the first time a chat has a new reply while the box is empty.
- New option under Chat: **Swipe between chats with a new reply** (on by default). Off turns the gesture and the hint off. Translated in all 15 languages.
- Switching goes the same way as a tap in the chat list: address and back navigation, chat cache, paged history and the usage line of the opened chat; a reply still running in the chat you leave keeps going.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b21

- **No more false "reply cut off" after switching apps (Android):** when the HA app went to the background while a reply was running, Android cut the connection, and the chat often marked the reply with the red note "The reply stopped here: Home Assistant restarted …" or "The connection dropped before the reply arrived" – although the server finished the reply. Now a dropped connection decides nothing on its own: while the page is hidden the reply keeps waiting ("Thinking"); once the chat is back on screen (visibilitychange, pageshow, focus, online) it asks Home Assistant and shows the stored reply, or follows the one still running.
- A note only shows when the server confirms it: the stored reply carries the interrupted marker, or no reply was stored at all. Failed requests right after the resume (network not back yet) are retried with backoff (1 s … 15 s); if Home Assistant stays unreachable, a neutral note says so and is replaced as soon as the reply is there.
- **The note says the real cause:** "Home Assistant restarted or AI Workspace reloaded" only when that happened; a reply stopped in the chat says "Reply stopped here"; older stored replies get a neutral text. Translated in all 15 languages.
- Integration and frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b20

- **Dictation no longer refills the input after sending:** when a dictated prompt was sent (send button, Enter, queued or steered), the same text could show up in the input again (mostly on Android). The speech recognizer still delivered its final words after it was stopped and wrote them back. Sending now ends the dictation for good: the recognizer is aborted, late results of that dictation are ignored, the mic button resets. What was in the field at the moment of sending is what goes out; a new dictation afterwards starts normally. A pending speech-to-text result (HA STT engine) is also dropped once the text was sent.
- Words dictated before Android restarts the recognizer on its own are kept.
- Frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b19

- **Back to the previous chat works again:** going back (Android back gesture or browser back) after opening another chat from the sidebar shows that chat with its messages, title and usage. Before, an empty "New chat" could show up with the numbers (tokens, $, turns) of the long chat.
- **The usage line in the header always belongs to the chat on screen:** it is cleared on every switch, a late answer for another chat is ignored, and a new chat never shows a usage line. A reply finishing in a chat you have left no longer writes into the header of the open one.
- Frontend only; Runtime stays **1.6.4b17** (no App update).

## 1.6.4b18

- **Runtime updates only when needed:** the Runtime app (App / Docker image) now has its own version and is only updated when the Runtime itself changes. Releases that only change the integration or the chat no longer offer an App update in Home Assistant – no restart, no interrupted chats. This release keeps Runtime **1.6.4b17**.
- An older Runtime than the integration is fine as long as it is at least the minimum Runtime the integration needs (currently 1.6.3); only then the chat shows the update hint, now naming both versions ("Runtime is X; AI Workspace Y needs Runtime Z or newer"). Translated in all 15 languages.
- Both versions side by side in **Download diagnostics** of the integration and in `/api/ai_workspace/health`.
- CI checks that the Runtime version moves exactly with Runtime changes; the Runtime image is built only when the Runtime changed.
