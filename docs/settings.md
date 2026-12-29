# Settings

![AI Workspace settings](settings.png)

**Settings → Devices & services → AI Workspace → Configure** for shared chat options. Add or edit **connections** and **agents** with the buttons on the AI Workspace integration page.

## How it is organized

AI Workspace is one integration with three kinds of rows:

- **Connection:** one row per MCP server. The first one is created during setup; **Add connection** adds more.
- **Agent:** one row per Cursor, OpenAI, Claude (cloud API or Claude SDK on the runtime), Gemini, OpenRouter, Ollama, Azure, or other provider. **Add agent** adds more.
- **Usage:** cost and token sensors on a device named **AI Workspace**. Created only if [Add Home Assistant usage sensors](cost.md#home-assistant-sensors) is on.

Each row has its own device. Disable a device to switch off one MCP connection or one agent without deleting it.

If two connections share a tool name, AI Workspace adds a short prefix so the model can tell them apart. OpenAI also limits tool names to 64 characters; longer names are shortened automatically.

Turning off **All LLM APIs** or unloading **MCP Server** in Home Assistant hides the built-in MCP tools even if the connection row is still there. That is not the same as disabling the AI Workspace device. See [MCP and Change History](mcp.md).

## System prompt

This is the standing instruction for the assistant. Use it for how you name rooms, which automations to leave alone, how short answers should be, or any other house rule. The assistant does not write in this field.

What you write here replaces the built-in prompt. Leave the field empty to keep the built-in text, which covers helping with this Home Assistant and asking before it changes the house. The same text is used for cloud APIs and the AI Workspace Runtime.

Tappable links to automations, entities, helpers, and devices are always added. You do not need to mention those in the prompt.

**Remembered notes** are optional and sit on the same form. They do not replace the system prompt. A switch (off by default) decides whether the assistant may use them. When it is on, the assistant reads the notes in every chat and writes English bullets if you ask it to remember something (in any chat language) or complain about a habit it should stop. When it is off, chat neither reads nor writes them; you can still edit the text. The cap is 2000 characters. A new note that does not fit is refused until older lines are replaced. Live house states still come from tools, not from these notes. To remove a note, the assistant names that one line; it cannot clear several lines with one word. Each change the assistant makes is in Change History, where you can undo it. YAML `notes: false` is the same as the switch off. YAML `notes_text` sets the notes when you change that value; notes the assistant adds later stay until you edit `notes_text` again.

## AI Workspace settings

**Configure** on the AI Workspace entry. The form has the same groups as below. These settings apply to every agent.

### Chat

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Default agent** | Agent a new chat starts with. **Last used** keeps the agent you picked most recently in this browser. | Every chat remembers its own agent (and model), so an old chat reopens with the agent it was using. |
| **Show model switcher** | Off by default. A model picker sits next to the agent picker. The agent picker then shows only the agent name. | Try another model of the same agent in one chat without editing the agent. The agent's own model stays the default for new chats. |
| **Show effort picker** | On by default. An **Effort** picker sits next to the agent and model pickers, only when the engine and model support reasoning effort. **Standard** sets nothing: the agent's own effort or the model's default applies. | Think harder (or faster and cheaper) in one chat without editing the agent. The choice is kept per chat; new chats start with Standard. |
| **Messages while a reply runs** | **Queue** (default): a message you send while the agent is still answering waits and goes out when the reply is done. **Steer**: the message goes into the running reply. The agent reads it after its current step (a tool call is never cut off) and before it continues. See [Steering](#steering). | Correct or add something while the agent works, without waiting or stopping the reply. |
| **Show AI Workspace in the sidebar** | Sidebar item. `/ai-workspace` still works when this is off. | Keep the sidebar tidy; admins can still open the full page. |
| **Show floating AI button** | Bottom-right robot icon on other Home Assistant pages. It slides up when another corner button is already there. | Open the same chat without leaving the page you are on. |
| **Show dictate button** | Microphone in the message box. On by default. | Hide it if you never dictate. |
| **Allow normal users** | Off by default. Non-admins get the floating chat only, read-only: the agent looks things up in Home Assistant with their own login but cannot switch or change anything. Own chats only; no Usage, Change History, tasks or approvals. | [Privacy](privacy.md). |
| **Assist without a user** | **Restricted** (default for new installations): Assist requests without a signed-in person (voice satellites, `conversation.process` in automations) get no Home Assistant tools. **Administrator tools**: they get the MCP connections, notes, config catalog and web search set up here, never shell or files. Installations from before 1.6.7 keep **Administrator tools** and get a repair notice. | [Privacy](privacy.md#voice-satellites). Allow it only if everyone near a satellite may control the whole house. |
| **Use HA Components** | Off by default. Only the message field and the agent and model pickers under it use Home Assistant’s own style. | Messages always use the standard look, which follows your theme. |
| **Cross chat** | Off by default. A question can use a short excerpt from another chat it is clearly about: the whole title, a rare name of the title (“SRM”, an entity_id) or several distinctive title words plus that chat's recent content. UI and everyday words (chat, agent, status, …), short follow-ups, a topic the current chat already covers and a chat attached in the last 10 turns bring none; at most one excerpt per message, a chat you name wins. That other chat is not changed. | Helps when you already discussed a room or automation in a different chat. |
| **Chats to keep** | Newest unpinned chats per person (default 30). Pinned chats are always kept. | Stops the history list growing forever. |

### Steering

With **Messages while a reply runs** set to **Steer**, a message sent during a reply shows as a chip above the message box (**Goes into this reply at the next step**). Once the agent has it, the chip becomes a normal message in the chat, marked **Steered into the reply**, just above the reply it went into.

- The running reply is never stopped or started over. Tool results and text so far stay.
- If the reply ends before the agent could take the message, it becomes the next queued message and goes out after the reply, once.
- The message waits in Home Assistant, not in the browser, so a reload or a locked phone does not lose it. Remove the chip to take it back while it waits.
- Text only. A message with attachments is always queued.

| Agent | Steering |
| --- | --- |
| Cloud agents (OpenAI, Claude API, Gemini, OpenRouter, Ollama, Azure, other compatible APIs) | Yes, after each tool step. A reply without tool calls has no step in between, so the message is queued. |
| Claude SDK (Runtime) | Yes. Claude Code reads the message at its next step. |
| Codex (Runtime) | Yes, with Codex `turn/steer`. |
| Cursor (Runtime) | Yes, with Cursor's run steering. If Cursor says the run cannot take it, the message is queued. |
| Assist agents, older Runtime | No. The message is queued as before. |

### Voice

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Speech to text** | Browser speech, or a Home Assistant engine such as Whisper. The microphone needs https:// or localhost. | Dictate instead of typing. Browsers block the microphone on a plain http:// address. |
| **Fallback speech recognition** | Automatic (default), None, or a Home Assistant speech-to-text engine. Used only while Speech to text is the browser and the browser cannot dictate (Brave, no Web Speech API, recognizer errors). Automatic picks a local engine such as faster-whisper (Wyoming) first. | Dictation keeps working in Brave: the chat records the microphone and the HA engine writes the text. The switch is remembered in that browser. |
| **Text to speech** | Piper, Google Translate, or a voice from an OpenAI-style agent. The speaker button works on http:// too. Off leaves replies as text. | Hear replies. OpenAI-style voices follow the language of the reply (German, French, and others). |
| **Speak replies automatically** | Off by default. When a voice is selected, each reply is read as it arrives. | Hands-free. Off still leaves the speaker button. |
| **Natural speech for text to speech** | On by default. Removes formatting such as lists, links, and symbols before reading. | Sounds like a person talking instead of reading out punctuation. |

### Cost and tokens

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Track usage and costs** | On by default. Records tokens and estimated cost. Sidebar **Usage** opens `/ai-workspace/usage`. | [See what you spend](cost.md). Off stops new records; history stays. Deleting a chat does not remove its usage. |
| **Show cost in chat header** | On by default. Tokens and cost under the chat title; for plan agents the plan usage (`5h 12% · W 16%`) instead of $. | Cost at a glance. Off hides only that line. |
| **Add Home Assistant usage sensors** | Off by default. Creates cost, token, and turn sensors. | [For your own dashboards and automations](cost.md#home-assistant-sensors). The Usage page does not need them. |

### Home Assistant answers

Collapsed by default. The defaults suit most homes.

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Config catalog** | Off by default. A local index of how automations, entities, and areas are connected. | [Why this is off by default](#config-catalog). |
| **Shorten long Home Assistant answers** | On by default. Very long lists are summarized before they go to the model. | [Saves tokens](mcp.md#shorten-long-home-assistant-answers) and keeps replies quick. |
| **Change History** | On by default. Records every configuration change the assistant made. | [See what changed](mcp.md#change-history). Automations, scripts, and scenes also get a YAML copy for [when Home Assistant will not start](mcp.md#if-home-assistant-will-not-start). |
| **Rollback for** | Days Rollback and Undo with agent stay available (default 7, 1–90). | After that the row stays in the log. Restoring an old snapshot can overwrite later work. |

### System prompt

Collapsed by default. See [System prompt](#system-prompt). Empty uses the built-in text.

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Remembered notes** | Off by default. Switch plus a text field. When the switch is on, the assistant reads the English bullets and can add to them when you say “remember this” or complain about a habit. When it is off, chat neither reads nor writes them. Maximum 2000 characters. | A small, visible, optional memory — not a hidden profile. Stored separately from the system prompt. When the field is full, the assistant must replace older lines. Nothing is deleted silently. YAML `notes: false` is the same as the switch off. |

## Connection settings

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Connection type / Server address / Access key** | Asked when you add AI Workspace, and again on **Add connection**. Leave the address empty to use the detected one. Built-in MCP Server: an empty key uses the login of the person chatting. HA-MCP: usually empty. Vibecode: agent key. | This is how the model reaches Home Assistant. See [MCP](mcp.md). |

## Agent settings

On each agent (**Add agent**, or the edit button on an agent row).

| Option | What it does | Why it matters |
| --- | --- | --- |
| **Copy key from** | Uses a key already stored by OpenRouter, OpenAI, Claude, Gemini, Ollama, or Azure in Home Assistant. That other integration stays as it is. | You do not paste the same key twice. |
| **API key** | Paste a key, or open **Get an API key** under the field for that provider’s console. Leave blank when editing to keep the saved key. | You do not have to hunt for the signup page. |
| **Model** | Lists the models your key can use, fetched from the provider (Cursor through the runtime). Without a key yet, or when the provider does not answer, it lists the models AI Workspace knows for that provider. You can also type any model id. | Newer or dated model ids, for example `claude-haiku-4-5-20251001`, work even when they are not in the list. |
| **Save tokens** (under **Advanced**) | Off by default. Sends a shorter prompt, less history, and shorter replies. Every agent has its own, Cursor included. | [What it changes](cost.md#save-tokens). Turn it on for an expensive model you use for quick questions. |
| **Keep the cache for an hour** (under **Advanced**, Claude agents only) | Off by default. Keeps the cached system prompt and tools for an hour instead of 5 minutes. | [When it pays off](cost.md#prompt-cache). Cheaper when your messages are minutes apart; a cache write costs 2× instead of 1.25× input. |
| **Allow internet** | Off by default. Cloud agents: adds `web_search` and `web_fetch` (public addresses only, never your local network). Cursor: keeps Cursor's web search, page fetch, and shell; off removes all three. Admin chats only. | Look up docs, prices, or release notes from the chat. See [Internet access](privacy.md#internet-access). |
| **Effort** | Default, Minimal, Low, Medium, High, Extra high or Max (Fast and High fast: the older Cursor choices). The agent's default effort, also the **Standard** of the chat's Effort picker. A level the model does not take moves to the nearest one it does; a model without effort gets none. | Higher thinks longer: better on hard questions, but slower and more tokens. Lower is cheaper and quicker. |
| **Runtime address / Runtime password** | On Cursor and Claude SDK agents. Leave the address empty when the form shows **Runtime found**. | Pairs Home Assistant with the AI Workspace Runtime. See [Runtime token](../README.md#runtime-token). |
| **Add to Assist** | On adds a Voice assistants pipeline for this agent. Off removes it again and keeps the agent in AI Workspace only. | Use the same model from Home Assistant’s Assist dialog. |
| **Add Speech-to-text / Text-to-speech** | OpenAI, OpenRouter, OpenAI-compatible, and Gemini. Grok (xAI) has Text-to-speech only (26 voices, 1× to 1.5×, no model to pick). OpenAI-style is on by default. Defaults: OpenAI `gpt-transcribe` and the Realtime voice `gpt-realtime-2.1-mini` (falls back to `gpt-4o-mini-tts` until 2027-01-06), Gemini `gemini-transcribe-1` and `gemini-3.8-flash-tts`, OpenRouter `openai/gpt-transcribe` and `google/gemini-3.8-flash-tts`. The voice list follows the model. Gemini uses native generateContent (not Whisper / `/audio/*`). A speech model on its way out gets a repair that switches it on confirm. Gemini and Grok stay off on agents you already added. Uses this agent’s key. Off removes that engine. | Listen and speak with the same key. Cursor, Claude, Azure, and Ollama have no speech API of their own. |

## Always check the house first

A model that is not told otherwise answers from what it guesses. For a house that means invented automations, wrong counts, or “the light is off” while it is on — said with confidence. Asking “use a tool” in the prompt is not enough on its own.

So every agent with tools looks at Home Assistant first when you ask for live house data: a cloud model must call a Home Assistant tool before it answers a question about devices, states, history, counts, lists, or weather, so they come from your instance. After that first call it decides freely. Runtime agents (Cursor, Claude, Codex) cannot be forced to call a tool; their standing instructions tell them to look up live house data and to answer general questions (plant care, gardening, watering math from numbers you gave) directly, without a lookup.

It may write one status line before the first tool call, or when it starts a change — a natural complete sentence in your language that names what it is about to do, not a generic filler. Only when it really calls a tool in that answer, and at most one such line per turn; nothing between later tool calls. Links point only to real Home Assistant items a tool returned; plants, products, and other things without an entity stay plain text.

A wrong answer about the house costs more than one extra tool call, so this is always on and not on the agent form. Greetings, thanks, and messages with images or files are never forced. To turn it off for one agent anyway, set `check_house: false` on that agent in YAML.

## Config catalog

MCP tools answer “what is on?” well, but not “what is wired to what?”. To find every automation that switches the kitchen light, the model would otherwise load automations one by one. That is many tool calls and tokens.

The **Config catalog** keeps a local index of entities, areas, automations, and dashboards: each automation’s triggers, what it acts on, and what it depends on. One lookup answers “what uses the kitchen light?” or “what starts the balcony irrigation?”.

- It updates when entities, areas, or automations change, and every 15 minutes.
- It holds no live state, history, or traces. Lists, counts, and on/off still come from MCP.
- Only admins get it.
- It adds one extra tool and a few lines of prompt to every message, so it is **off by default**. Turn it on if you often ask how automations are connected.

## YAML configuration

The integration is still configured in the UI. If you add an `ai_workspace:` block to `configuration.yaml`, those keys are applied on **Home Assistant start**.

- Keys you omit keep whatever is already saved (or the UI default on first import).
- If you include `connections:` or `agents:`, that list **replaces** the current rows of that kind. Leave those keys out to keep managing connections and agents in the UI.
- Put API keys in `secrets.yaml` and use `!secret`.
- YAML changes need a restart. The UI still works after that; YAML wins again on the next start.

`low_token` takes `"off"`, `medium` (Save tokens), or `extreme` (chat only). Quote `"off"` (YAML `off` would be read as false). Full copy-paste example: [configuration.example.yaml](configuration.example.yaml).
