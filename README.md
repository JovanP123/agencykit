# agent-maker

A Claude Code plugin that turns a description like *"every weekday at 8:00, check my GitHub notifications and send me a summary on Telegram"* into an agent that runs on your computer as a real OS job. It uses Windows Task Scheduler or macOS launchd, and it keeps running when Claude Code is closed.

- **Scripts first, Claude second.** Each agent does the predictable work in a script: fetching, filtering, comparing. It calls Claude only for the parts that need judgment, which keeps runs cheap.
- **Inevitable agents.** If the computer was off or asleep at the scheduled time, the agent runs once at the next startup, login or wake, and knows how many runs it missed. Non-inevitable agents just log the missed run.
- **Memory that stays small.** Each agent has a `memory.md` with a word limit. Every run rewrites it into a sharper description instead of appending to it. All agents also share one memory file.
- **Messaging.** Telegram, WhatsApp (Cloud API), email (SMTP), Discord and Slack. Each agent can have its own bot.
- **Control.** You can see which agents are running, stop a run, pause or resume an agent, read its logs and read its memory.

## Requirements

| | Windows 10/11 | macOS 12+ |
|---|---|---|
| Claude Code | installed and logged in (`claude` works in a terminal) | same |
| Python | 3.9+ as `python` ([python.org](https://www.python.org/downloads/) or Miniconda) | 3.9+ as `python3` (comes with Xcode Command Line Tools, or Homebrew) |

Each agent's Claude runs are billed to **your own** Claude subscription or API key.

## Install

In Claude Code:

```
/plugin marketplace add GITHUB_USER/agent-maker
/plugin install agent-maker@agent-maker
```

Or from a terminal:

```
claude plugin marketplace add GITHUB_USER/agent-maker
claude plugin install agent-maker@agent-maker
```

Restart Claude Code, or run `/reload-plugins`. Then run setup once:

```
/agent-maker setup
```

Setup copies the engine to `~/.agentskill/engine`, finds `python` and `claude`, and registers a small login/wake job.

**Then make unattended runs reliable.** A normal Claude login can expire, and scheduled runs would then fail. Run these in a terminal:

```
claude setup-token                                       # prints a long-lived token (Claude subscription)
python ~/.agentskill/engine/agentctl.py auth set-token   # Windows; macOS: python3 ...  (input is hidden)
```

If you use an API key instead, run `auth set-api-key`.

> If `/agent-maker` is not recognized, use the full plugin name `/agent-maker:agent-maker`. It works the same way.

### Update

```
claude plugin marketplace update agent-maker
claude plugin update agent-maker@agent-maker
```

Then run `/agent-maker setup` again. Your agents, memories and channels in `~/.agentskill` are never touched by updates.

## Usage

Create an agent by describing it:

```
/agent-maker every Monday and Thursday at 9:00, check https://example.com/jobs for new
             Python jobs and send me the new ones on Telegram. Inevitable.
```

Claude asks for anything missing. That can be the bot token, what counts as a new job, or what the agent may access. Then it writes the agent, tests the channel, does one test run and shows you the result.

Manage agents:

| Command | What it does |
|---|---|
| `/agent-maker` or `/agent-maker status` | Panel: every agent, running now or not, schedule, next run, last result |
| `/agent-maker run <name>` | Run now, in the background |
| `/agent-maker kill <name>` / `kill --all` | Stop a run in progress (script and Claude) |
| `/agent-maker pause <name>` / `pause --all` | Stop future runs |
| `/agent-maker resume <name>` / `resume --all` | Start scheduling again |
| `/agent-maker logs <name>` | Run history: status, cost, where it was delivered |
| `/agent-maker output <name>` | Latest result |
| `/agent-maker memory <name>` / `memory --shared` | What the agent remembers |
| `/agent-maker edit <name> <change>` | Change the schedule, task, channel, and so on |
| `/agent-maker remove <name>` | Unregister it (asks before deleting data) |
| `/agent-maker doctor` | Health check |

To stop everything at once: `/agent-maker kill --all`, then `/agent-maker pause --all`.

You can do the same from a terminal, without Claude:

```
python ~/.agentskill/engine/agentctl.py status        # Windows
python3 ~/.agentskill/engine/agentctl.py status       # macOS
```

## Setting up a message channel

Claude walks you through this when you create an agent. Here is what to have ready:

- **Telegram**: create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy the token. Send your new bot any message, so it can find your chat.
- **WhatsApp**: a Meta developer app with the WhatsApp product. You need a **permanent** access token (System User), the phone number ID and your number. Meta only delivers plain messages within 24h of your last message to the business number. Agents that run less often need an approved message template.
- **Email (Gmail)**: an [app password](https://myaccount.google.com/apppasswords). This needs 2-step verification.
- **Discord**: Server settings, then Integrations, then Webhooks, then New webhook, then Copy URL.
- **Slack**: create an app with an Incoming Webhook and copy the URL.

Tokens are stored only in `~/.agentskill/config/` on your computer.

## How it works

```
~/.agentskill/
  engine/              stable copy of the engine that the OS jobs call
  agents/<name>/       agent.json, memory.md, script.py, runs.jsonl, runs/<time>/output.md
  shared/memory.md     memory shared by all agents
  config/              channels.json and auth.json (secrets), settings.json
  logs/engine.log
```

- **Windows**: one Task Scheduler task per agent in the `\AgentSkill\` folder (open `taskschd.msc` to see them). Inevitable agents use *Run task as soon as possible after a scheduled start is missed*.
- **macOS**: one LaunchAgent per agent, `~/Library/LaunchAgents/com.agentskill.<name>.plist`. `com.agentskill.reconcile` runs at login to catch up after a shutdown.
- Each run executes the agent's script, then, if needed, `claude -p` with a per-agent tool allowlist (`--permission-mode dontAsk`). Claude also gets a small built-in MCP server for messaging and memory. Each run's prompt, output and raw result are saved in `runs/<time>/`.

### Limits

- Jobs run only while you are logged in, because Claude's login belongs to your user account. A run missed for that reason happens right after login if the agent is inevitable.
- macOS can't wake the computer to run a job without admin rights (`wake_to_run` is Windows-only).
- Linux is not supported yet.

## Uninstall

```
/agent-maker kill --all
/agent-maker remove <name> --delete-data       (for each agent)
claude plugin uninstall agent-maker@agent-maker
```

Then remove the login/wake job, and delete `~/.agentskill` if you want to remove everything:

- **Windows**: `schtasks /Delete /TN "\AgentSkill\_reconcile" /F`
- **macOS**: `launchctl bootout gui/$(id -u)/com.agentskill.reconcile && rm ~/Library/LaunchAgents/com.agentskill.reconcile.plist`
