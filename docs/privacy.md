# Privacy

## What leaves the house

Your messages, attachments, the system prompt, remembered notes (when the Configure switch is on; YAML `notes: false` turns them off), the page you are on, and every MCP tool result go to the AI provider you picked (or to Cursor through the runtime). Only Ollama or another local server keeps everything at home.

## What stays local

Chat history is stored in `config/ai_workspace/ai-workspace.sqlite`. Change History keeps a log of the last 30 recorded configuration writes there. Rollback and Undo with agent expire after 7 days by default (`change_history_ttl_days`); the log rows stay. Automations, scripts, and scenes also get a YAML copy in `config/ai_workspace/changes/` for [when Home Assistant will not start](mcp.md#if-home-assistant-will-not-start). Usage rows (tokens and estimated cost, not message text) live in the same database.

Change History keeps a before-image of each recorded write and can restore it with **Rollback**, with or without HA-MCP. When there is no snapshot, **Undo with agent** sends the change details to the chat instead, so they go to your AI provider like any other message.

Read marks (which agent replies you have seen, for the unread dot) are stored per chat in the same database, so they are the same on every device you sign in with.

**In your browser:** the last chat you opened (its newest 24 messages, without image data, at most about 200 KB) is kept in the browser’s local storage under your user id, so it shows at once when you open AI Workspace again. It is replaced as soon as Home Assistant answers, removed when you delete that chat, and removed when another user signs in on the same browser. Text you typed but did not send is kept there too, per chat and under your user id (text only, for at most 7 days, removed when you send it or delete the chat). The chat list titles (session storage) and the last UI theme are kept there as well. Clearing the site data in the browser removes all of it.

**Other chats:** when you mention another chat (“im Bewässerungs-Chat”, “in the other chat”), a read-only excerpt of that chat goes to the agent with your message, and the agent can read your own other chats with the `list_chats` and `read_chat` tools. It never sees other users’ chats.

API keys live in Home Assistant’s config entries, like any other integration.

## Internet access

Each agent has **Allow internet**, off by default.

- **Off:** a cloud agent (OpenAI, Claude, Gemini, Ollama, …) only gets the MCP tools for your house. A Cursor or Claude SDK agent loses web search, page fetch, and the shell, so `curl` or a script cannot reach the web either. Cursor's model itself still runs on Cursor's servers.
- **On:** a cloud agent gets two extra tools, `web_search` and `web_fetch`. Fetch only reaches public addresses: names that point into your local network (router, NAS, Home Assistant, Docker containers) are refused, and every redirect is checked again. A Cursor agent gets Cursor's own web search, page fetch, and shell back.

Normal users never get these tools, whatever the switch says; voice satellites only with **Assist without a user** set to **Administrator tools** (see below). Search uses DuckDuckGo; your query goes there.

## Who can use it

Only admins by default. The sidebar panel is always admin-only.

**Allow normal users** (off by default): people who are not admins get the floating chat, **read-only** (1.6.8). Home Assistant itself decides what their agent may use, whatever the engine (Claude, Codex, Cursor or a cloud agent):

- Only Home Assistant's Assist tools that **read** (live states of entities exposed to Assist, date and time, timer status, templates), run **with their own login and rights**, never with the owner's or an admin's. Tools that switch devices, scripts, the admin's MCP connections, HA-MCP, the config catalog, notes changes, worker jobs, shell, files and web search are neither offered nor callable; a call to anything else is refused by Home Assistant, and the Runtime's MCP proxy refuses every non-read call as a second lock.
- Home Assistant's own conversation agents (e.g. OpenAI Conversation) are not offered to them: those act on their own and cannot be limited to reading.
- Chats are strictly per user: every chat endpoint, the chat tools (`list_chats`, `read_chat`) and cross-chat excerpts check the owner on the server. A chat id of another user (an admin's too) is simply "not found".
- Usage and costs, Change History and rollback, tasks and approval cards (worker approvals) stay admin-only; the buttons are hidden and the endpoints refuse.

Assist requests of a signed-in non-admin (AI Workspace as Assist agent in Home Assistant's own voice or Assist dialog) are not part of this option: they keep Home Assistant's own Assist tools with that person's login, as Home Assistant's own Assist would.

**Only turn this on if you trust everyone with a login to chat with an AI that can act on the house.**

## Voice satellites

Assist from a satellite has no signed-in person, and neither has `conversation.process` in an automation. What such a request gets is the option **Assist without a user** (Configure → Chat):

- **Restricted** (default for new installations since 1.6.7): no Home Assistant tools, no notes, no config catalog, no web search. The agent can only talk; asked to check or change the house, it says that an administrator can allow it.
- **Administrator tools**: the tools the admin configured (MCP connections, notes, config catalog, web search with **Allow internet**), as before 1.6.7. Choose this only if everyone who can talk to a satellite may control the whole house. The built-in MCP Server needs a login, so set a long-lived access token in that connection’s **MCP token** when satellites should reach it. HA-MCP and Vibecode bring their own credentials.

Installations from before 1.6.7 keep **Administrator tools**, so their satellites keep working, and show a notice under **Settings → Repairs**: **Submit** restricts it, **Ignore** keeps it. A signed-in person always gets their own rights: an administrator the admin tools, everyone else only what their own login allows.

Anyone near a satellite can talk to it, so even with **Administrator tools** a request without a user never gets file or shell tools: a Cursor, Claude or Codex agent answering a satellite gets MCP tools only, the same as for normal users.

## Runtime

Keep port 8090 and your MCP servers off the internet. The AI Workspace Runtime only accepts HTTP MCP servers from the integration, and it rejects every request without the runtime token unless it listens on loopback. Without a token it also only answers requests addressed to `127.0.0.1` or `localhost`, so a web page cannot reach it through a DNS trick. Home Assistant accepts the runtime’s callbacks (Change History, MCP notes) without a token only from the same machine.

## Plan sign-ins (Claude, ChatGPT)

**Claude plan.** AI Workspace never collects, stores or passes on Claude.ai credentials or session tokens; Anthropic's rules forbid that for third-party apps ([legal and compliance](https://code.claude.com/docs/en/legal-and-compliance), *Authentication and credential use*). **Sign in with Claude plan** runs Anthropic's unmodified Claude Code CLI (`claude auth login`) on the Runtime. Claude Code stores and refreshes its own login in the Runtime's data folder (`/data/claude-config`); AI Workspace does not open, copy, refresh or print those files. Home Assistant only sees Anthropic's sign-in link, the code you paste on its way into Claude Code's prompt (kept in memory for that moment, never logged or saved), and what `claude auth status` reports without secrets: signed in or not, account e-mail, organisation, plan, and when the login ends. **Sign out on the Runtime** runs `claude auth logout`. Claude plan tokens (`sk-ant-oat…`) are no longer accepted on agents. Old ones from before 1.6.6b2 keep working until you sign in again; then the Runtime deletes its old token file and Home Assistant removes them from the agents. An Anthropic API key you paste on an agent is stored in that agent's config entry like other API keys.

**ChatGPT plan.** Codex signs in with OpenAI's device-code flow; the Codex CLI keeps its `auth.json` in the Runtime's data folder (`/data/codex`), not in Home Assistant. OpenAI's [Sign in with ChatGPT terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) apply.

Chat replies never load images or other media from other sites. A remote image could send chat text to that site, so it is shown as a link instead.
