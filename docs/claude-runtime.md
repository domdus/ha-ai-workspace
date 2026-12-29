# Claude SDK agents on the AI Workspace Runtime

The **AI Workspace Runtime** (the Home Assistant App, or the Compose service `ai-workspace-runtime`) that runs Cursor also runs **Claude SDK** agents. They use Anthropic's [Claude Agent SDK](https://pypi.org/project/claude-agent-sdk/), which drives the Claude Code agent inside the runtime. Home Assistant talks to it the same way as to Cursor: Runtime address, Runtime password, and MCP through the runtime.

Both are the same **Claude (Anthropic)** agent in Home Assistant. With **Use Claude SDK (runtime) (experimental)** under **Advanced** off, it calls Anthropic's API from inside Home Assistant and needs no runtime. With it on, it is a Claude SDK agent on the runtime.

## What you need

One of:

- **Your Claude plan (Pro, Max), experimental:** **Sign in with Claude plan** on the agent form (see [below](#sign-in-with-claude-plan)). It runs Claude Code's own login on the Runtime; that is the one place to set it up, the Runtime App has no Claude fields.
- **An Anthropic API key** (`sk-ant-api…`): billed as API credits. From [Claude Console → API keys](https://console.anthropic.com/settings/keys). Paste it on the agent (**Advanced** → **Use Claude SDK (runtime) (experimental)** → OK → **Anthropic API key**), or set `ANTHROPIC_API_KEY` on a Docker runtime.

Claude plan tokens (`sk-ant-oat…` from `claude setup-token`) are **no longer accepted on the agent form** (since 1.6.6b2), see [Why the sign-in works this way](#why-the-sign-in-works-this-way).

### Why the sign-in works this way

Anthropic's [legal and compliance page](https://code.claude.com/docs/en/legal-and-compliance) (section *Authentication and credential use*) says that third parties may not collect, store or pass on Claude.ai credentials or session tokens, and that a sign-in must run through Anthropic's own flow. What is allowed is that you sign in to the **unmodified Claude Code** with your own subscription.

So since 1.6.6b2 AI Workspace works like other Claude Code integrations that respect this:

- The Runtime runs the Claude Code CLI that ships with Anthropic's [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview), unmodified, with `claude auth login`. **Claude Code owns the login**: it stores and refreshes it in its own config folder on the Runtime (`/data/claude-config`), the same folder the chats use.
- AI Workspace only relays the sign-in link (a link to Anthropic, shown on the agent form) and types the code you paste into Claude Code's own prompt. It never opens, copies, refreshes or prints Claude Code's credential files, and no token ever reaches Home Assistant.
- Whether you are signed in, and as whom, comes from `claude auth status` (account e-mail, plan, organisation, when the login ends; never a secret). Sign-out is `claude auth logout`.
- Chats run Claude Code with `CLAUDE_CONFIG_DIR` pointing to that folder and **no** token in its environment, so it uses the login it stored itself.

Before 1.6.6b2 the Runtime ran `claude setup-token`, read the token from its output and kept it (or handed it to Home Assistant). That no longer happens; see [Coming from 1.6.6b1 or older](#coming-from-166b1-or-older).

**Your plan's limits and terms apply.** Agent SDK use draws from your plan's limits and follows Anthropic's rules for it ([Use the Claude Agent SDK with your Claude plan](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan)); Anthropic may change these terms at any time. If you don't want overage charges, turn off **extra usage** in your Claude account. An Anthropic API key is the choice that does not depend on plan rules.

### Which credential wins

1. An Anthropic API key on the agent in Home Assistant.
2. **Claude Code's own sign-in** on the Runtime (Sign in with Claude plan).
3. An old Plan token from before 1.6.6b2 (on the agent, in the Runtime's data folder, or an old App option) – only until you sign in again.
4. `CLAUDE_CODE_OAUTH_TOKEN` on the runtime (Docker), if you set one yourself.
5. `ANTHROPIC_API_KEY` on the runtime (Docker), or an Anthropic API key left in the App options from before 1.6.0b12.

Exactly one credential reaches Claude Code; the others are blanked in its environment, so a plan chat never falls back to API billing or the other way round.

### When the sign-in or key runs out

Claude Code refreshes its own login. If it ends anyway (revoked in your Claude account, or the date `claude auth status` reports has passed), the chat says so in your language: open the agent's settings (**Settings → Devices & services → AI Workspace**) and on the **Claude account** step pick **Sign in with Claude plan** again. From 30 days before the login's end date Home Assistant shows a repair notice. Other errors (rate limits, overload) keep their own message.

## Home Assistant

1. Add an agent → **Claude (Anthropic)**.
2. Open **Advanced**, turn on **Use Claude SDK (runtime) (experimental)**, and press **OK**. Nothing is saved yet: the form comes back with the **Claude SDK (runtime)** section instead of the API key field.
3. Runtime address and password: the same as for Cursor agents. Leave the address empty when the form says **Runtime found**.
4. **Anthropic API key**: optional. Leave it empty to use your Claude plan through **Sign in with Claude plan** on the next step.
5. **Model**: an Anthropic model id such as `claude-sonnet-5-5`. Empty uses `CLAUDE_MODEL` on a Docker runtime, or Claude Sonnet.
6. **Effort**: Low, Medium, High, Extra high and Max are Claude Code's own levels (`effort` of the Claude Agent SDK; Minimal counts as Low). Opus 4.7 and newer and every 5.x model take all five, Opus and Sonnet 4.6 everything but Extra high, Opus 4.5 Low to High, Haiku none. The older choices Fast, High fast map to low and medium. Default lets Claude decide. Each chat can override it with the **Effort** picker under the prompt (Runtime 1.6.8b2 or newer).
7. Submit. The **Claude account** step shows whether the runtime has a Claude credential and where it comes from.

Turning the switch off again makes it a cloud Claude agent, which needs an Anthropic API key. Effort works for both. Claude SDK agents from 1.6.0b1 and b2 become Claude (Anthropic) agents with the switch on when the integration loads; nothing else about them changes. In YAML, `provider: claude` is still a Claude SDK agent.

The runtime must be **1.6.0b1** or newer (**1.6.6b2** or newer for Sign in with Claude plan). An older runtime shows an update hint on Claude SDK agents only; Cursor agents keep working.

## Sign in with Claude plan

**Experimental.** Only for **Claude (Anthropic)** agents with **Use Claude SDK (runtime)** on, and only with a Runtime **1.6.6b2** or newer (older Runtimes don't get the sign-in offered; update them). Cloud-API agents and Cursor agents look as before.

1. After submitting the agent form, the **Claude account** step says, for example, *⚠️ Not signed in yet* or *✅ Claude Code on the Runtime is signed in with your Claude plan (as you@example.com, max)*.
2. Pick **Sign in with Claude plan (experimental)**. The step explains what it means (your own Claude Code login, your plan's limits and Anthropic's Agent SDK rules, extra usage) and shows the sign-in link to `claude.com`. Behind it the Runtime runs the bundled, unmodified `claude auth login --claudeai` in a pseudo-terminal.
3. Open the link, sign in with the Claude account that has your Pro or Max plan, and copy the code Anthropic shows.
4. Paste the code into **Code from Anthropic** and submit. The Runtime types it into Claude Code's prompt; Claude Code finishes the login and stores it. A mistyped code can be pasted again; a code Anthropic rejects gives you a fresh link on the same form.
5. **Signed in** confirms it with the account e-mail and plan from `claude auth status`. Submit to save the agent.

Other choices on the **Claude account** step: **Save agent** (when a credential exists), **Sign out on the Runtime** (`claude auth logout`; also retires an old token), **Back to the agent settings** (for example to paste an API key).

Good to know:

- The login lives in Claude Code's own folder on the Runtime (`/data/claude-config` in the App's or container's data volume). AI Workspace never reads it; it is never in Home Assistant or its config entries.
- The sign-in belongs to the runtime, so every Claude SDK agent on that runtime without its own API key uses it.
- Without Home Assistant: `docker exec -it ai-workspace-runtime python -m app.claude_login` runs Claude Code's interactive `claude auth login` in your terminal (same folder).

### Coming from 1.6.6b1 or older

Setups with a Plan token from `claude setup-token` (saved by the Runtime in `/data/auth/claude-oauth-token`, saved on an agent by the 1.6.0b7/b8 forms or pasted there, or an old App option) **keep working** – nothing breaks on update. Home Assistant shows a repair **"Sign in to Claude again (new sign-in method)"** (Settings → Repairs). To fix it:

1. Settings → Devices & services → AI Workspace → your Claude agent → **Edit agent** → Submit → **Sign in with Claude plan (experimental)**.
2. Open the link, sign in, paste the code.
3. Back in Repairs, press **Submit** on the notice (or just wait: it goes away by itself at the next check).

After the new sign-in the Runtime deletes the old token file and never uses an old option token again, and Home Assistant removes Plan tokens from all agents (API keys stay). The old endpoints `POST /api/claude/login…` that returned the token to Home Assistant (1.6.0b7/b8 forms) are gone.

### Runtime API

Bearer `RUNTIME_TOKEN` as for chats. One shape for every engine, so a later engine with a plan sign-in uses the same calls:

| Call | What it does |
| --- | --- |
| `GET /api/auth` | Status of every engine |
| `GET /api/auth/{engine}` | `ready`, `credential` (`signed-in` = Claude Code's own login / `legacy` = an old Plan token / `settings` = the runtime's environment / `none`), `kind` (`plan` / `api`), `signed_in` (from `claude auth status`: `email`, `org`, `plan`, `method`, `expires_at`, `by: "claude-code"`), `legacy`, `overridden` (always `false`), `login.supported` / `login.flow` / `login.method` (`claude-code`) |
| `POST /api/auth/{engine}/login` | Start; returns `id`, `url`, `flow` (`paste_code` for Claude; a device-code engine adds `user_code`), `expires_in` |
| `GET /api/auth/{engine}/login/{id}` | State: `awaiting_code`, `verifying`, `succeeded`, `failed`, `cancelled`, `expired` (`?wait=N` long-polls device-code flows) |
| `POST /api/auth/{engine}/login/{id}` | `{"code": "…"}` for paste-back flows (typed into the CLI's prompt); on success the new status, never a token |
| `DELETE /api/auth/{engine}/login/{id}` | Cancel |
| `DELETE /api/auth/{engine}` | Sign out (Claude: `claude auth logout`, plus an old token; the environment is untouched) |

`/api/health` lists engines with a plan sign-in in `"login": ["claude"]`. Cursor answers the status calls and refuses login with `501 not_supported`.

`/api/health` also reports, per engine, which credential the Runtime itself runs on: `"credentials": {"claude": {"kind": "subscription" | "api_key" | null, "source": "signed-in" | "legacy" | "env-plan" | "env-api" | "none", "id": "c..."}, "codex": {...}, "cursor": {...}}` (`GET /api/auth/{engine}` has the same as `runtime_credential`). `id` is a one-way hash (for Claude Code's login: of the account e-mail), set only for a subscription; no secret is ever sent. Home Assistant shows plan limits for an agent without its own key only when its engine reports `subscription` (see [Cost and tokens](cost.md)).

A chat turn whose credential Anthropic refused ends with `{"type": "error", "code": "claude_auth_failed", "message": "…"}`. The integration shows its own translation for that code.

## Tools

The same rules as for Cursor agents:

- **Normal users and voice satellites:** only the MCP tools for your house. No files, no shell, no web.
- **Admin chats:** also read and write files in the runtime's workspace folder.
- **Admin chats with Allow internet:** also web search, page fetch, and the shell. Without Allow internet the shell is removed too, so `curl` or a script cannot reach the web.

Claude SDK agents never load Claude Code settings, `CLAUDE.md`, skills, hooks, or MCP servers from the runtime's disk; each turn gets only what Home Assistant sends. Subagents are off.

## Runtime options

The Runtime App has no Claude fields: use **Sign in with Claude plan** or an API key on the agent. A Claude-only App needs nothing in its **Configuration** (the Cursor API key is optional).

On Docker, these environment variables work:

| Docker variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | API key for Claude SDK agents without their own key, when Claude Code is not signed in. |
| `CLAUDE_MODEL` | Default model when the agent's model is empty. |
| `CLAUDE_CODE_OAUTH_TOKEN` | Still supported, not recommended: a token you manage yourself and hand to Claude Code (Anthropic documents this variable for Claude Code). Used only when Claude Code is not signed in. Prefer **Sign in with Claude plan**. |

Since 1.6.6b2 the Runtime no longer reads plan usage from Anthropic itself (`CLAUDE_PLAN_USAGE_READ` is gone): the plan limits come only from what Claude Code reports in the chat stream.

### Coming from 1.6.0b11 or older

The App options **Claude Plan token**, **Anthropic API key** and **Claude model** were removed in 1.6.0b12. Nothing to do on update:

- A Plan token from the old options keeps working (it is read, never copied) until you sign in with Claude plan again; then it is retired for good (see [Coming from 1.6.6b1 or older](#coming-from-166b1-or-older)).
- An old Anthropic API key and Claude model keep working in the background, without a field. Saving the App's **Configuration** again drops them (the Supervisor only keeps fields the App still has), so switch to **Sign in with Claude plan** or a key on the agent when convenient.
- The App log says once per start which old fields it found, never their values.

The Supervisor writes only the App's current fields into `/data/options.json`, so the runtime reads the old values from its own App info at the Supervisor (`/addons/self/info`, allowed for every App without extra permissions).

Claude Code keeps its own login and chat state in `claude-config` inside the runtime's data folder (`/data`), so the sign-in survives updates and a chat can resume after the runtime restarts.
