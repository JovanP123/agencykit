---
name: agent-maker
description: Create and manage scheduled agents that run on this computer as OS-level jobs (Windows Task Scheduler or macOS launchd), with persistent refined memory and messaging (Telegram, WhatsApp, email, Discord, Slack). Use when the user wants to make, schedule, edit, list, run, stop, pause, resume or delete an agent or recurring automated job ("make an agent that every Monday at 9...", "every day at 8 check X and message me", "what agents are running", "kill my news agent").
argument-hint: "[status|run|kill|pause|resume|logs|memory|remove|doctor|setup] [name|--all]  or describe a new agent"
allowed-tools: Bash(python "${CLAUDE_SKILL_DIR}/engine/agentctl.py" *) Bash(python3 "${CLAUDE_SKILL_DIR}/engine/agentctl.py" *)
---

# Agent Maker

Agents are scheduled jobs that run on this computer even when Claude Code is closed. Each one does what can be scripted in a script, and uses Claude (`claude -p`, headless) only for the parts that need judgment. Agents keep a refined memory on disk and can send messages.

## The CLI

`CTL` below stands for the full command:

- Windows: `python "${CLAUDE_SKILL_DIR}/engine/agentctl.py"`
- macOS: `python3 "${CLAUDE_SKILL_DIR}/engine/agentctl.py"`

Each call copies the engine to `~/.agentskill/engine`. The scheduled jobs use that copy, so they keep working when the plugin updates.

**First use on a computer:** if `~/.agentskill/engine` does not exist, run `CTL setup` before anything else. If setup says claude was not found, tell the user to install Claude Code and log in.

**Unattended login:** a normal Claude login can expire. If it does, every scheduled run fails. When `CTL auth status` shows no token, tell the user to run these two commands in their own terminal, not in this chat, so the token never enters the conversation:

1. `claude setup-token`. This prints a long-lived token. It needs a Claude subscription.
2. `python ~/.agentskill/engine/agentctl.py auth set-token` on Windows, or `python3 ...` on macOS. This asks for the token without showing it.

API-key users run `auth set-api-key` instead. Bring this up once, at setup or at the first agent creation, not on every command.

## What the user typed

Arguments: `$ARGUMENTS`

1. **No arguments**: run `CTL status`. Show the table, then list the available commands in one short line.
2. **First word is a command**: run it right away and show the output as is. Do not interview the user first.

| Typed | Run |
|---|---|
| `status`, `list`, `ls` | `CTL status` |
| `run <name>` | `CTL run <name> --bg`. Without `--bg` the run blocks; use it only if the user wants to wait for the result. |
| `kill <name>`, `stop <name>`, `kill --all` | `CTL kill <name>` or `CTL kill --all` |
| `pause <name>`, `disable <name>`, `pause --all` | `CTL pause ...` |
| `resume <name>`, `enable <name>`, `resume --all` | `CTL resume ...` |
| `logs <name> [n]` | `CTL logs <name> -n <n>`. Summarize the result as a short table: time, status, cost, delivered. |
| `memory <name>`, `memory --shared` | `CTL memory ...` |
| `output <name>` | Read the newest `~/.agentskill/agents/<name>/runs/*/output.md`. |
| `remove <name>`, `delete <name>` | Confirm first. Then run `CTL remove <name>`. Add `--delete-data` only if the user says to delete the data too. |
| `edit <name> ...` | Follow "Editing an agent" below. |
| `channels ...`, `auth status`, `doctor`, `setup`, `install <name>` | Pass through as typed. |

3. **Anything else**: the user is describing a new agent. Follow "Creating an agent".

`kill` stops a run in progress, including its script and Claude. `pause` stops future runs but does not stop a run in progress. To halt everything, run `kill --all`, then `pause --all`.

## Data layout (`~/.agentskill`)

```
engine/                   stable engine copy used by the scheduled jobs
agents/<name>/            agent.json, memory.md, script.*, state.json, runs.jsonl, runs/<timestamp>/
shared/memory.md          memory shared by all agents (max 600 words)
config/channels.json      message channels and their secrets (never commit, never echo)
config/settings.json      absolute paths to python and claude, detected at setup
config/auth.json          long-lived token or API key for unattended runs (secret)
logs/engine.log           engine errors
```

## Creating an agent

### 1. Interview the user

Ask only what is missing. Use AskUserQuestion when several points are open.

- **What it does**: the goal and what a good result looks like.
- **When it runs**: days and time(s). Use 24h local time. Several entries are allowed.
- **Inevitable?** If yes and the computer was off or asleep at the scheduled time, the agent runs once at the next startup, login or wake. That run knows how many runs it missed. If no, a missed run is only logged as `missed`.
- **Where the result goes**: the user decides this per agent and usually gives credentials at creation time. Examples: a Telegram bot token for a bot made for this agent, a WhatsApp Cloud API token, or a Slack or Discord webhook. Ask for them if they were not given. Register them as a channel named after the agent, such as `<name>-telegram`; see Channels. Test the channel before installing the agent. Reuse an existing channel only if the user says so. The user can also choose file only.
- **What it may do**: this decides the allowed tools; see Permissions.
- **Starting memory**: facts the agent should know from the first run.
- Optional: a model (default `sonnet`; `haiku` for trivial tasks, `opus` for hard reasoning), `wake_to_run` (Windows only), and `max_budget_usd`.

### 2. Split the work: script first, Claude for the rest

Script everything that is deterministic: fetch URLs and APIs, read files, compute, diff against the last run, and filter. Claude costs money and is slower. Use it only for judgment, such as summarizing, writing, deciding, or handling messy input.

- `mode: "script"`: no Claude. stdout, or the `ak.done(msg)` message, is the result.
- `mode: "hybrid"`: the script runs first. `ak.done(msg)` finishes without Claude, for example when nothing changed. `ak.handoff(context)` passes the data to Claude. This is usually the right choice, and `ak.done("")` when there is nothing new saves the most cost.
- `mode: "llm"`: Claude only, for when nothing can be scripted.

Script helper (`import agentkit as ak`, already on PYTHONPATH):
`ak.done(msg)`, `ak.handoff(context)`, `ak.send(text, channel=None, subject=None)`, `ak.memory()`, `ak.set_memory(text)`, `ak.shared()`, `ak.set_shared(text)`, `ak.missed_runs()`, `ak.trigger()`, `ak.agent_dir()`, `ak.run_dir()`, `ak.config()`.

Python scripts are preferred because they work on both systems. `.ps1` and `.cmd` work on Windows only, `.sh` on macOS only, and `.js` needs Node. Use only the Python standard library unless the user agrees to install a package. Scripts that keep their own data, such as the last seen items, store it as a file in `ak.agent_dir()`.

### 3. Write the files

Run `CTL new <name> [--script py]`. The name uses lowercase letters, digits and dashes. Then edit `~/.agentskill/agents/<name>/agent.json`:

```json
{
  "description": "One line: what this agent does",
  "enabled": true,
  "inevitable": false,
  "schedule": [{"days": "daily", "time": "08:00"}, {"days": ["MON", "FRI"], "time": "18:30"}],
  "mode": "hybrid",
  "prompt": "The task for Claude. Be specific about the output: format, length, what is worth reporting.",
  "script": "script.py",
  "model": "sonnet",
  "allowed_tools": ["Read", "Write", "Edit", "Glob", "Grep"],
  "mcp_servers": {},
  "deliver": ["<name>-telegram"],
  "deliver_result": true,
  "notify_on_error": true,
  "memory_max_words": 250,
  "timeout_minutes": 30,
  "max_turns": 40,
  "max_budget_usd": null,
  "wake_to_run": false
}
```

Write the script, and seed `memory.md` with the starting facts. The memory is a compact description, not a log.

### 4. Install and test

1. `CTL install <name>` validates the config and registers the OS job.
2. `CTL run <name>` runs it once now, in the foreground so you see the result. Show the user the output.
3. Fix any problems. Re-run `install` after every `agent.json` change, because the schedule, inevitable and enabled settings reach the OS only through `install`.
4. Finish by showing `CTL status`.

## Editing an agent

Change `agent.json`, the script, or `memory.md`, then run `CTL install <name>`. To change where an agent delivers, add a new channel (see Channels) and update `deliver`.

## Permissions (allowed_tools)

Runs are unattended and use `--permission-mode dontAsk`, so any tool not listed is denied. The agent's own MCP tools are always allowed. Pick the smallest set that works:

- Read-only: `["Read", "Glob", "Grep"]`
- Web research: add `"WebSearch", "WebFetch"`
- Files: add `"Write", "Edit"`. The working folder is the agent's folder; use absolute paths for other folders.
- Specific commands: `"Bash(git status:*)"`, `"Bash(python:*)"`. Never allow a bare `Bash` or `PowerShell` unless the user explicitly asks for it.
- Extra MCP servers go under `mcp_servers` (same shape as Claude Code's `mcpServers`). They are allowed automatically.

## Memory

- `memory.md` is per agent and holds at most `memory_max_words` words. It is a **refined description**: each run rewrites it more specifically through the `update_memory` MCP tool. It never grows into a log. If a run leaves it over the cap, the engine restores the previous version.
- `shared/memory.md` is shared by all agents (600 words max). Agents update it with `update_shared_memory`.
- `runs.jsonl` is the run history: ok, error, missed, skipped or stopped, with cost and delivery.

## Channels

Each agent normally gets its own channel, named `<agent>-<type>`. Secrets stay in `~/.agentskill/config/channels.json`. Never echo them back, and never put them anywhere else.

- **Telegram**: the user gives a bot token from @BotFather.
  1. Run `CTL channels telegram-chat-id <token>`.
  2. If it finds no chat, ask the user to send the bot `/start`, then run the command again.
  3. If it finds exactly one chat, use it. If it finds several, ask the user which one.
  4. Run `CTL channels add <agent>-telegram --type telegram --set bot_token=<token> --set chat_id=<id>`.
- **WhatsApp** (Meta WhatsApp Cloud API): the user needs three things from the Meta app's WhatsApp page:
  - a permanent System User access token
  - the phone number ID
  - the recipient's number in international format, without `+`

  Register them with `CTL channels add <agent>-whatsapp --type whatsapp --set access_token=<t> --set phone_number_id=<id> --set to=<number>`. Meta delivers free-form text only within 24h of the recipient's last message to the business number. Less frequent agents need an approved template with one body variable: add `--set template=<name>`, plus `--set template_lang=<code>` if the language is not `en_US`. Tell the user about this limit.
- **Email**: for Gmail, use an app password: `CTL channels add <agent>-mail --type smtp --set host=smtp.gmail.com --set port=587 --set user=<addr> --set password=<app-pw> --set to=<addr>`
- **Discord or Slack**: `CTL channels add <agent>-discord --type discord --set webhook_url=<url>`. Use `--type slack` for Slack.
- Always run `CTL channels test <channel>`.

The final result goes to every channel in `deliver`, unless it is exactly `NOTHING_TO_REPORT`. Mid-run, Claude can use the `send_message` MCP tool, and scripts can use `ak.send`.

## How scheduling works

- **Windows**: each agent is a task in Task Scheduler under `\AgentSkill\`. It runs `pythonw.exe` with no window, as the user, while the user is logged on. Inevitable agents also get `StartWhenAvailable`.
- **macOS**: each agent is a LaunchAgent, `~/Library/LaunchAgents/com.agentskill.<name>.plist`, that runs while the user is logged in. launchd starts jobs missed during sleep once on wake. A paused agent's plist is removed.
- The login/wake job (`_reconcile`; on Mac `com.agentskill.reconcile`) logs missed runs. It also starts catch-up runs for inevitable agents, which covers a computer that was powered off.
- A run that starts more than 15 minutes late is a catch-up. Inevitable agents run **once**, with `MISSED_RUNS=n`. A non-inevitable agent logs the run as missed and does not run.
- Runs use `--setting-sources project,local`, so the user's own hooks and plugins do not affect them. Each run's files are in `runs/<timestamp>/`.
