# agent-maker

A Claude Code plugin for building agents that live on your computer. Each agent is

```
triggers  ->  inputs  ->  agent (script first, Claude only where judgment is needed)  ->  outputs
```

and each part can be a list. Agents keep running when Claude Code is closed, on Windows (Task Scheduler) and macOS (launchd).

Examples:
- *Every morning at 8:00, news-scraper reads three RSS feeds and logs everything new. It proposes the 5 best stories to me on Telegram. I reply "2 and 4, make 4 funnier", and script-maker wakes up once per chosen story and writes a video script into my Scripts folder.*
- *When a new `.mp4` lands in `Downloads/raw`, transcribe it and email me a summary.*
- *Every Friday, summarize my GitHub notifications into a Google Sheet.*

## What it can do

| | |
|---|---|
| **Triggers** | schedule (daily or weekdays at a time) · a ping from another agent · a chat message to the agent's bot · a new or changed file in a folder · login/startup · webhook (local, or public via a cloudflared tunnel) |
| **Inputs** | web pages and APIs · RSS feeds · folders · other agents' logs · Google Sheets. "Only new" inputs remember what they've already seen. |
| **Outputs** | Telegram · WhatsApp · email · Slack · Discord · other agents · files in a folder · logs (JSONL, CSV, SQLite) · Google Sheets and Docs |
| **Agent to agent** | Each wire runs in one of three modes: `always` (pass everything on), `agent` (the agent decides), or `approval` (it asks you first, and you reply with numbers or plain words). Each wire also chooses between one run per item and one run with the whole list. |
| **Conversations** | Write to an agent's bot and it answers in the thread. It remembers the conversation and its own refined memory. |
| **Inevitable** | If the computer was off or asleep at the scheduled time, the agent runs once afterwards and knows how many runs it missed. |
| **Memory** | Each agent has a `memory.md` with a word limit. Every run rewrites it more precisely instead of appending. All agents also share one memory file. |
| **Control** | A status panel, a wiring graph, run, kill, pause, resume, queue, logs and memory. You can also send `/status`, `/stop`, `/pause` and similar from chat. |
| **Durable** | Every trigger is an event queued on disk, so nothing is lost on reboot. |

## Requirements

| | Windows 10/11 | macOS 12+ |
|---|---|---|
| Claude Code | installed and logged in | same |
| Python | 3.9+ as `python` (python.org or Miniconda) | 3.9+ as `python3` (Xcode CLT or Homebrew) |
| Optional | `websocket-client` for two-way Slack/Discord, `google-api-python-client google-auth` for Google, and `cloudflared` for a public webhook URL. `/agent-maker deps` installs the Python packages. | same |

Agent runs that use Claude are billed to **your own** Claude subscription or API key.

## Install

In Claude Code:

```
/plugin marketplace add GITHUB_USER/agent-maker
/plugin install agent-maker@agent-maker
```

Run `/reload-plugins` (or restart Claude Code), then:

```
/agent-maker setup
```

Setup installs the engine in `~/.agentskill` and registers a login job. It also starts the **hub**, a small background process that listens for messages, files and webhooks.

**Make unattended runs reliable.** A normal Claude login can expire, and every unattended run would then fail. Run these in a terminal:

```
claude setup-token                                       # prints a long-lived token (Claude subscription)
python ~/.agentskill/engine/agentctl.py auth set-token   # Windows; macOS: python3 ...  (input is hidden)
```

If you use an API key instead, run `auth set-api-key`.

> If `/agent-maker` is not recognized, use the full name `/agent-maker:agent-maker`.

### Update

```
claude plugin marketplace update agent-maker
claude plugin update agent-maker@agent-maker
```

Then run `/agent-maker setup` again. Your agents, memories and channels in `~/.agentskill` are not touched.

## Usage

Describe what you want:

```
/agent-maker every weekday at 8:00 check these feeds: <urls>. Log every new story, and send me the
             5 best on Telegram so I can pick which ones go to a script-writing agent.
             Inevitable. Here's the bot token: ...
```

Claude asks about anything missing: the trigger, the inputs, where each output goes, approval or automatic forwarding, one run per item or one per list, and permissions. It then writes the agents, tests the channels, runs them once with real data and shows you the wiring.

| Command | What it does |
|---|---|
| `/agent-maker` or `status` | Panel: every agent's state (RUNNING, ready, paused), triggers, queue, next and last run, outputs, and the hub |
| `/agent-maker graph` | How agents, channels, inputs and outputs connect |
| `/agent-maker run <name> [input]` | Run now, optionally with an input payload |
| `/agent-maker kill <name>` / `kill --all` | Stop a run in progress (script and Claude) |
| `/agent-maker pause <name>` / `resume <name>` / `--all` | Stop or restart runs. Events wait in the queue while an agent is paused. |
| `/agent-maker queue <name> [--clear]` | Show or drop waiting events |
| `/agent-maker logs <name>` / `output <name>` / `memory <name>` | Run history, latest result, what it remembers |
| `/agent-maker edit <name> <change>` | Change triggers, inputs, outputs, prompt, schedule, and so on |
| `/agent-maker remove <name>` | Unregister it (asks before deleting data) |
| `/agent-maker webhook <name>` / `tunnel on` | Get the webhook URL and token, or make it public |
| `/agent-maker doctor` | Health check |

To stop everything: `kill --all`, then `pause --all`. In an agent's chat you can send `/status`, `/run`, `/stop`, `/pause`, `/resume` and `/help`.

You can run the same commands from a terminal: `python ~/.agentskill/engine/agentctl.py status` (`python3` on macOS).

## Channels

Each agent normally gets its own bot or channel. Claude asks for the credentials when you create it.

| Channel | Send | Receive (chat with the agent) | What you need |
|---|---|---|---|
| Telegram | yes | yes | A bot token from [@BotFather](https://t.me/BotFather). Send the bot `/start` once. |
| Email | yes (SMTP) | yes (IMAP, checked every minute) | For Gmail: an [app password](https://myaccount.google.com/apppasswords) |
| Slack | yes (webhook or bot) | yes (Socket Mode) | Two-way needs a Slack app with an app token and a bot token |
| Discord | yes (webhook or bot) | yes (gateway) | Two-way needs a bot with the Message Content intent |
| WhatsApp | yes (Cloud API) | no | A Meta app, a permanent token and the phone number ID. Plain text is only delivered within 24h of your last message; otherwise it needs a template. |

Tokens are stored only in `~/.agentskill/config/` on your computer. Agents only accept chat messages from you: your Telegram chat, your email address, or your Slack/Discord user ID.

## How it works

```
~/.agentskill/
  engine/              stable copy of the engine used by the OS jobs and the hub
  agents/<name>/       agent.json, memory.md, script.py, runs.jsonl, threads/, data/ (logs), runs/<time>/
  queue/<name>/        waiting events (one JSON file each)
  shared/memory.md     memory shared by all agents
  config/              channels.json, auth.json, webhooks.json (secrets), settings.json
  logs/engine.log
```

- **Schedule triggers** are real OS jobs: Task Scheduler tasks in `\AgentSkill\`, or LaunchAgents `com.agentskill.<name>`. They fire even if the hub isn't running.
- **The hub** starts at login. On macOS, launchd keeps it alive. It runs the message listeners, the folder watcher and the webhook server on `127.0.0.1:8787`, starts agents with queued events, and logs missed runs after sleep. It restarts itself when the config or the engine changes.
- **A run** takes one event: the engine gathers the inputs, runs the script, then, only if needed, runs `claude -p` with the agent's tool allowlist (`--permission-mode dontAsk`) and a built-in MCP server (messaging, memory, emitting items, pinging agents, proposals). Then it dispatches the outputs. Each run's event, inputs, prompt and output are saved in `runs/<time>/`.

### Limits

- Agents run only while you are logged in, because Claude's login belongs to your user account. Missed inevitable runs happen right after you log in.
- WhatsApp is send-only, and the Slack/Discord listeners need the `websocket-client` package.
- macOS can't wake the computer for a job without admin rights (`wake_to_run` is Windows-only).
- Linux is not supported yet.

## Uninstall

```
/agent-maker teardown                       # stops all runs and the hub, removes every OS job
claude plugin uninstall agent-maker@agent-maker
```

Your agents and settings stay in `~/.agentskill`. Delete that folder to remove everything, or run `/agent-maker setup` to bring it all back.
