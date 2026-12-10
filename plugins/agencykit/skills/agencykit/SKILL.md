---
name: agencykit
description: Create and manage agents that run on this computer as OS-level jobs (Windows Task Scheduler or macOS launchd) plus an always-on hub. Each agent has triggers (schedule, another agent's ping, a chat message, a new file, login, webhook), inputs (URLs, RSS, folders, other agents' logs, Google Sheets) and outputs (Telegram/WhatsApp/email/Slack/Discord, other agents, folders, logs, Sheets/Docs), with refined memory and human-in-the-loop approvals. Use when the user wants to make, wire, schedule, edit, list, run, stop, pause, resume or delete an agent or automated pipeline ("make an agent that every Monday at 9...", "when news-scraper finds something, wake script-maker", "what agents are running", "kill my news agent").
argument-hint: "[status|graph|run|kill|pause|resume|queue|logs|output|memory|remove|doctor|setup] [name|--all]  or describe a new agent"
allowed-tools: Bash(python "${CLAUDE_SKILL_DIR}/engine/agency.py" *) Bash(python3 "${CLAUDE_SKILL_DIR}/engine/agency.py" *)
---

# agencykit

An agent is **triggers, then inputs, then the agent, then outputs**, and each part can be a list. Agents run on this computer even when Claude Code is closed. Each agent scripts what can be scripted and uses Claude (`claude -p`, headless) only for judgment. Agents keep a refined memory and can talk with the user.

## The CLI

`CTL` stands for the full command:

- Windows: `python "${CLAUDE_SKILL_DIR}/engine/agency.py"`
- macOS: `python3 "${CLAUDE_SKILL_DIR}/engine/agency.py"`

Each call copies the engine to `~/.agency/engine`. The OS jobs use that copy.

**First use on a computer:** if `~/.agency/engine` does not exist, run `CTL setup` first. If setup says claude was not found, tell the user to install Claude Code and log in.

**Unattended login:** a normal Claude login can expire, and every unattended run then fails. When `CTL auth status` shows no token, tell the user to run these two commands in their own terminal, not this chat, so the token never enters the conversation:

1. `claude setup-token`
2. `python ~/.agency/engine/agency.py auth set-token` (`python3` on macOS). This asks for the token without showing it.

API-key users run `auth set-api-key` instead. Bring this up once, not on every command.

## What the user typed

Arguments: `$ARGUMENTS`

1. **No arguments**: run `CTL status`, show it, then list the commands in one short line.
2. **First word is a command**: run it right away and show the output as is. (Usually a plugin hook already ran the simple commands without you, so you only see this when the hook is unavailable.)

| Typed | Run |
|---|---|
| `status`, `list`, `ls` | `CTL status` |
| `graph` | `CTL graph`: how agents, channels and outputs connect |
| `run <name> [input]` | `CTL run <name> --bg`, plus `--input '<json or text>'` if given |
| `dry-run <name> [input]`, `test <name>` | `CTL run <name> --dry-run [--input ...]`. Add `--no-claude` if the user wants it free. Show the "would have done" list. |
| `kill <name>`, `stop <name>`, `kill --all` | `CTL kill ...` |
| `pause <name>`, `pause --all` / `resume <name>`, `resume --all` | `CTL pause ...` / `CTL resume ...` |
| `queue <name> [--clear]` | `CTL queue ...` |
| `triggers <name>` | `CTL triggers <name>`: the agent's trigger table. To change it, see "The trigger table". |
| `logs <name> [n]` | `CTL logs <name> -n <n>`. Summarize as a short table: time, trigger, status, cost, delivered. |
| `output <name>`, `memory <name>`, `memory --shared` | Pass through. |
| `remove <name>` | Confirm first. Add `--delete-data` only if the user says so. |
| `edit <name> ...` | Follow "Editing an agent". |
| `namespaces`, `ns` | `CTL namespaces` |
| `channels ...`, `webhook <name>`, `tunnel ...`, `google ...`, `deps`, `auth status`, `doctor`, `setup`, `install <name>` | Pass through. |
| `teardown` | Confirm first. It stops everything and removes all OS jobs, but keeps the data. |

**Namespaces:** if the arguments start with `--ns <ns>`, the rest is about that namespace. Put `--ns <ns>` right after `agency.py` in every CTL call for it, and replace `~/.agency` with `~/.agency/namespaces/<ns>` in the paths below. A namespace is a separate system: its own agents, channels, hub and shared memory. Agents cannot wire across namespaces, so a pipeline's agents must share one. If CTL says the namespace is not set up, run `CTL --ns <ns> setup` once (that creates it).

3. **Anything else**: the user is describing a new agent, or a pipeline of several. Follow "Creating agents".

**Stopping:**
- `kill` stops a run in progress, including its script and Claude.
- `pause` stops new runs. Events keep queueing but do not run.
- To halt everything: `kill --all`, then `pause --all`.
- `queue <name> --clear` drops waiting events.

The user can also send these commands in an agent's chat: `/status`, `/run`, `/stop`, `/pause`, `/resume`, `/help`.

## Model

```
triggers ──> [inputs gathered] ──> script (deterministic) ──> Claude (judgment, only if needed) ──> outputs
```

**Triggers** wake the agent. An agent can have several; together they are its **trigger table** (numbered rows, see `CTL triggers <name>`).

| type | config | woken when |
|---|---|---|
| `schedule` | `"days": "daily"` or `["MON", ...]`, `"time": "HH:MM"`; or `"every_minutes": N` (N divides a day: 1, 2, 5, 15, 60, ...); or `"at": "YYYY-MM-DDTHH:MM"` with an optional `"payload"` | at that time, every N minutes aligned to midnight, or once at that local time with the payload as the run's input. This is an OS job, so it works even if the hub is down. `inevitable: true` means one catch-up run after downtime. |
| `agent` | `"from": "<agent>"` (documentation; the sender's output does the wiring) | another agent pings it |
| `message` | `"channel": "<channel>"` | the user writes to the agent's bot. This is a conversation: the agent sees the thread and replies there. |
| `file` | `"path"`, `"pattern": "*.mp4"`, `"recursive": false` | a file is created or modified in the folder, once its size is stable |
| `startup` | none | once per login |
| `webhook` | none | `POST http://127.0.0.1:8787/hook/<agent>` with its token. `CTL webhook <name>` shows the token. An optional public URL comes from `CTL tunnel on`. |

Every trigger becomes an **event** in `~/.agency/queue/<agent>/`, so nothing is lost on reboot. One run handles one event, in order. The event's `payload` is the run's main input.

**Inputs** are fetched by the engine before each run. They are named, and scripts read them with `ak.inputs()`. Claude sees them in its prompt.

| type | config | gives |
|---|---|---|
| `url` | `"url"` | page text (HTML stripped) or JSON |
| `rss` | `"url"`, `"only_new": true`, `"max_items": 50` | feed items: id, title, link, published, summary |
| `folder` | `"path"`, `"pattern"`, `"only_new": true` | files: path, size, modified |
| `log` | `"agent"`, `"log"`, `"only_new": true` | records another agent (or this one) appended |
| `sheet` | `"spreadsheet_id"`, `"range"` | rows (service account; see Google) |

`only_new` cursors advance only when a run succeeds.

**Outputs** take a run's **result** (its final text; exactly `NOTHING_TO_REPORT` means silent) and its **items** (records emitted with `ak.emit` or the `emit_items` tool).

| type | config | does |
|---|---|---|
| `channel` | `"channel"`, `"send_result": true` | sends the result. A run woken by a message replies in that chat instead. |
| `agent` | `"agent"`, `"mode"`, `"batch"` | wakes another agent; see below |
| `folder` | `"path"`, `"filename": "{date}-{slug}.md"` (also `{time}`, `{n}`, `{agent}`) | one file per item (`content`/`text` field, or JSON) |
| `log` | `"name"`, `"format": "jsonl"`, `"csv"` or `"sqlite"` | appends items to `agents/<name>/data/<log>.*` |
| `sheet` | `"spreadsheet_id"`, `"range"`, `"columns": [...]` | appends rows |
| `doc` | `"document_id"` | appends the result |

Items go to every item output, unless `emit(items, to=["log:news"])` names some. Output names are `type:target`, or an explicit `"name"`. If nothing is emitted, item outputs get `{"text": result}`.

**Agent-to-agent outputs.** Decide both settings with the user, per wire:
- `mode`:
  - `always`: after every run, the emitted items, or else the result, are passed on.
  - `agent`: the agent decides, by calling `trigger_agent` / `ak.trigger` when warranted.
  - `approval`: the agent proposes candidates in its chat with `propose` / `ak.propose`. The user answers with numbers, `all` or `none`, and the engine forwards the choice without Claude. Or the user answers in words ("only #2, and make it funnier"): that wakes the agent, which forwards with `trigger_agent`. Approval needs a `message` trigger on the proposing agent.
- `batch`: `item` gives one run of the target per item, in a queue. `list` gives one run with the whole list.

Ping chains stop after 10 hops, to prevent loops.

## Creating agents

### 1. Interview the user

Ask only what is missing. Use AskUserQuestion for several points. For a pipeline, design all the agents together and show the wiring before writing anything.

- **What it does**, and what a good result looks like.
- **Triggers**: when or by what it wakes. For schedules, ask whether it is **inevitable** (one catch-up run after downtime, or skip it).
- **Inputs**: what data it needs every run (feeds, pages, folders, another agent's log, a sheet).
- **Outputs**: where results go. For each agent-to-agent wire, ask the **mode** and the **batch**. If the user wants to chat with the agent or approve its choices, it needs a `message` trigger on a two-way channel.
- **Channel credentials**: the user gives them per agent at creation (see Channels). Ask for them if missing. Name the channel `<agent>-<type>` and test it.
- **What it may do**: the allowed tools (see Permissions).
- **Starting memory**: facts it should know from the first run.
- Optional: a model (default `sonnet`; `haiku` for trivial tasks, `opus` for hard ones), `max_budget_usd` (per run), `max_daily_usd` (per day, default $5), and `wake_to_run` (Windows only).

### 2. Split the work: script first, Claude for the rest

Script everything deterministic: parse feeds, filter, dedupe against the log, compute, format. Claude costs money and is slower. Use it for judgment: choosing, summarizing, writing, chatting.

- `mode: "script"`: no Claude.
- `mode: "hybrid"`: the script runs first. It finishes with `ak.done(msg)`, or calls `ak.handoff(context)` to pass the rest to Claude. This is usually right, and `ak.done("")` when there is nothing new costs nothing.
- `mode: "llm"`: Claude only.

Script helper (`import agencykit as ak`):
- `ak.event()` and `ak.inputs()`
- `ak.emit(items, to=None)`, `ak.trigger(agent, payload)`, `ak.propose(agent, items, question)`
- `ak.send(text, channel=None)`, `ak.done(msg)`, `ak.handoff(context)`
- `ak.read_log(log, agent=None)`, `ak.memory()` / `ak.set_memory(text)`, `ak.shared()` / `ak.set_shared(text)`
- `ak.missed_runs()`, `ak.trigger_type()`, `ak.agent_dir()`, `ak.run_dir()`, `ak.config()`
- `ak.trigger_table(agent=None)`, `ak.schedule_at(when, payload=None, agent=None)`, `ak.edit_triggers(add=None, remove=None, agent=None)`
- `ak.send_checklist(title, items, channel=None)` and `ak.checklists(last=5)`: see Checklists

Claude gets the same through MCP tools: `emit_items`, `trigger_agent`, `propose`, `close_proposal`, `read_log`, `send_message`, `update_memory`, `update_shared_memory`, `trigger_table`, `edit_trigger_table`, `send_checklist` and `checklists`.

**Checklists:** `send_checklist` sends a message the user ticks off. On Telegram each item is a button under the message text: a tap ticks it, another tap unticks it. The hub handles taps, so no run starts and nothing is spent. Other channels get the list as text. The agent reads the ticks later with `checklists` (MCP) or `ak.checklists()`. Keep items short, under about 40 characters, so they fit on a phone. Use it for daily plans, to-dos and routines.

Python scripts work on both systems. `.ps1` and `.cmd` work on Windows only, `.sh` on macOS only, and `.js` needs Node. Use the standard library unless the user agrees to `CTL deps` (pip). In script mode, a chat reply is the script's `ak.done(...)` message.

### 3. Write the files

Run `CTL new <name> [--script py]` for each agent. Names are lowercase letters, digits and dashes; `hub`, `login` and `reconcile` are reserved. Then edit `~/.agency/agents/<name>/agent.json`. Here is an example pair, not to be created unless asked:

```json
{
  "description": "Finds new AI video news daily and asks which deserve a script",
  "inevitable": true,
  "triggers": [
    {"type": "schedule", "days": "daily", "time": "08:00"},
    {"type": "message", "channel": "news-scraper-telegram"}
  ],
  "inputs": [{"type": "rss", "name": "feed", "url": "https://example.com/feed.xml", "only_new": true}],
  "outputs": [
    {"type": "log", "name": "news"},
    {"type": "agent", "agent": "script-maker", "mode": "approval", "batch": "item"}
  ],
  "mode": "hybrid",
  "script": "script.py",
  "prompt": "Pick the 5 most promising items for a video and propose them to script-maker. When the user replies, forward what they chose, adjusted as they asked.",
  "model": "sonnet",
  "allowed_tools": ["WebFetch"],
  "memory_max_words": 250
}
```

Here `script-maker` would have `"triggers": [{"type": "agent", "from": "news-scraper"}]` and, for example, a folder output and a channel output.

Other fields, with their defaults: `enabled` (true), `mcp_servers` ({}), `notify_on_error` (true), `thread_max_messages` (20), `timeout_minutes` (30), `max_turns` (40), `max_budget_usd` (null, per run), `max_daily_usd` (5.0; null = no daily limit), `wake_to_run` (false), `trigger_editors` ([]), `min_agent_gap_minutes` (10).

Write the scripts. Seed `memory.md`, which is a compact description, not a log.

### 4. Install and test

1. Install the downstream agents first: `CTL install <name>`. This validates the agent, registers the schedule with the OS, and makes the hub pick up its listeners.
2. Dry-run first: `CTL run <name> --dry-run [--input '<json>']` runs the script and Claude with real inputs but sends, writes and pings nothing. It lists what it would have done (messages, outputs, pings, memory and trigger-table changes), and leaves no run log and no state. `--no-claude` stops at Claude's prompt and costs nothing. Its files are in `runs/<time>-dry/`.
3. Then test with real data:
   - `CTL run <name> --input '<json>'` runs it in the foreground. Use `ping <name> --payload '<json>' --from <agent>` to test as if another agent sent it.
   - Then check the downstream agents with `CTL logs <name>` and `CTL output <name>`.
4. For chat agents, ask the user to send the bot a message and watch `CTL logs`.
5. Finish with `CTL graph` and `CTL status`.

## The trigger table

An agent's `triggers` list is its trigger table. `CTL triggers <name>` shows it as numbered rows with the next scheduled run and who may edit it.

- **The user** edits any row:
  - `CTL triggers <name> at 2026-12-12T09:00 --payload '<json>'` adds a one-off run.
  - `CTL triggers <name> add '<row json>'` adds any row.
  - `CTL triggers <name> remove <n> [n ...]` removes rows by number.

  Each edit validates the table and re-registers the OS job.
- **Agents** edit only schedule rows, and only of agents whose `trigger_editors` lists them. Put the agent's own name there to let it reschedule itself. They use the `edit_trigger_table` tool, or `ak.schedule_at` / `ak.edit_triggers` in scripts.
- **Learning schedules** (active recall, spaced repetition): give the quiz agent `"trigger_editors": ["<itself>"]` and `"inevitable": true`. Each run reads its payload (which card, the current interval), quizzes, then books the next review with `schedule_at(now + interval, {...})`. It widens the interval when recall was good and shortens it when it was not.
- Agents cannot book runs closer than `min_agent_gap_minutes` (default 10) to now or to each other, nor `every_minutes` below it. Several items due at once go in one row with a list payload. The user is not limited.
- One-off rows that have passed are dropped at the next edit. Up to 200 can be pending. The OS holds the next 40 of them, and later ones move up after each run.

## Cost and login safety

- **Daily budget:** `max_daily_usd` (default $5) caps what an agent's runs may cost per day. Each Claude call also gets the remaining amount as its limit. Once the cap is reached, runs that need Claude are skipped (logged as `skipped`) until midnight, and the user is told once on the agent's channel. Script-only runs are free and never blocked. `CTL doctor` shows each agent's spending today.
- **Login failures:** when a run fails because Claude's login expired or is invalid, the error tells the user how to fix it. `CTL status` and `CTL doctor` keep warning until a run succeeds, and the hub sends the warning once a day to one of the user's channels. It also warns a month before a `setup-token` token turns a year old.

## Editing an agent

Change `agent.json`, the script or `memory.md`, then run `CTL install <name>`. The hub restarts itself within about 10 seconds to pick up the changes.

## Permissions (allowed_tools)

Runs use `--permission-mode dontAsk`: any tool not listed is denied. The agency MCP tools are always allowed. Keep the list minimal:

- Read-only: `["Read", "Glob", "Grep"]`
- Web: add `"WebSearch", "WebFetch"`
- Files: add `"Write", "Edit"`. The working folder is the agent folder.
- Specific commands: `"Bash(git status:*)"`. Never a bare `Bash` or `PowerShell` unless the user explicitly asks.

Agents woken by email or a webhook can be reached by outsiders: email senders can be forged, and a webhook can be made public through a tunnel. Give such agents only harmless tools, and tell the user why.

## Memory

- `memory.md` is per agent and capped at `memory_max_words`. Each run rewrites it more specifically through `update_memory`. If a run leaves it over the cap, the engine restores the previous version.
- `shared/memory.md` is shared by all agents (600 words max).
- A chat thread keeps its last messages per channel (`threads/<channel>.jsonl`). Anything lasting belongs in memory.

## Channels

Secrets live only in `~/.agency/config/`. Never echo them. Name channels `<agent>-<type>` and always run `CTL channels test <channel>`.

- **Telegram (two-way)**: the user gives the bot token from @BotFather.
  1. Run `CTL channels telegram-chat-id <token>`.
  2. If it finds no chat, ask the user to send the bot `/start`, then run it again.
  3. If it finds several chats, ask which one.
  4. Run `CTL channels add <agent>-telegram --type telegram --set bot_token=<t> --set chat_id=<id>`.

  Only messages from that chat wake the agent.
- **Email**: send-only with `--type smtp --set host=smtp.gmail.com --set port=587 --set user=<addr> --set password=<app-pw> --set to=<addr>`. For two-way, add `--set imap_host=imap.gmail.com`. Replies from `to`, or from `allowed_from`, wake the agent; the mailbox is checked every 60 seconds.
- **Slack**:
  - Send-only: `--set webhook_url=<url>`.
  - Two-way: a Slack app with Socket Mode on, an app token (`xapp-`, `connections:write`) and a bot token (`xoxb-`, `chat:write`, `channels:history`), subscribed to `message.channels` events, and invited to the channel. Add it with `--type slack --set bot_token=... --set app_token=... --set channel_id=C... --set allowed_user_ids=U...`. Then run `CTL deps`.
- **Discord**:
  - Send-only: `--set webhook_url=<url>`.
  - Two-way: a bot with the Message Content intent on, invited to the server. Add it with `--type discord --set bot_token=... --set channel_id=... --set allowed_user_ids=...`. Then run `CTL deps`.
- **WhatsApp (send-only)**: `--type whatsapp --set access_token=<permanent token> --set phone_number_id=<id> --set to=<number>`. Meta delivers free-form text only within 24h of the user's last message. Otherwise it needs an approved template (`--set template=<name>`). Tell the user.

## Google Sheets/Docs

1. The user creates a Google Cloud service account, enables the Sheets and Docs APIs, and downloads a JSON key.
2. Run `CTL google set-key <path.json>`. It prints the account's email.
3. The user shares each Sheet or Doc with that email as Editor.
4. Run `CTL deps`.

## How it runs

- **Schedule triggers** are OS jobs: Task Scheduler `\Agency\<name>` on Windows, or a LaunchAgent `com.agency.<name>` on macOS (`\Agency-<ns>\<name>` and `com.agency.<ns>.<name>` in other namespaces). Inevitable agents catch up once after downtime (`MISSED_RUNS=n`). A non-inevitable agent whose run is late logs it as missed.
- **The hub** handles everything else. It starts at login: from the `\Agency\_login` task on Windows, and from `com.agency.login` plus the KeepAlive job `com.agency.hub` on macOS. It runs the message listeners, the folder watcher and the webhook server, starts agents with queued events, and logs missed runs after sleep. `CTL status` shows whether it is running.
- Runs use `--setting-sources project,local`, so the user's own hooks and plugins do not affect them.
- Each run's files are in `agents/<name>/runs/<time>/`: `event.json`, `inputs.json`, `prompt.md`, `output.md` and `items.jsonl`.
