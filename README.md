# agencykit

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
| **Triggers** | schedule (daily or weekdays at a time, or every N minutes) · a ping from another agent · a chat message to the agent's bot · a new or changed file in a folder · login/startup · webhook (local, or public via a cloudflared tunnel) |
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
| Optional | `websocket-client` for two-way Slack/Discord, `google-api-python-client google-auth` for Google, and `cloudflared` for a public webhook URL. `/agencykit deps` installs the Python packages. | same |

Agent runs that use Claude are billed to **your own** Claude subscription or API key. Each agent has a daily limit, `max_daily_usd` (default $5). Once it's reached, the agent's Claude runs wait until midnight and you're told once.

## Install

In Claude Code:

```
/plugin marketplace add petrovskijovan/agencykit
/plugin install agencykit@agencykit
```

Run `/reload-plugins` (or restart Claude Code), then:

```
/agencykit setup
```

Setup installs the engine in `~/.agency` and registers a login job. It also starts the **hub**, a small background process that listens for messages, files and webhooks.

**Make unattended runs reliable.** A normal Claude login can expire, and every unattended run would then fail. Run these in a terminal:

```
claude setup-token                                       # prints a long-lived token (Claude subscription)
python ~/.agency/engine/agency.py auth set-token   # Windows; macOS: python3 ...  (input is hidden)
```

If you use an API key instead, run `auth set-api-key`.

> If `/agencykit` is not recognized, use the full name `/agencykit:agencykit`.

### Claude desktop app

agencykit works in the desktop app's **Code** tab, which runs a Claude Code session on your computer. It does not work in the regular chat, because chat runs code in a cloud sandbox that cannot create scheduled jobs on your machine.

1. Open the **Code** tab and choose a local folder.
2. Run the install commands above, then `/agencykit setup`.
3. Check that the Claude Code CLI is on your PATH. Scheduled runs call `claude -p` directly, without the app. In a terminal, run:

   ```
   claude --version
   ```

   If the command is not found, install Claude Code from https://claude.com/claude-code and log in with `claude`. Without the CLI, agents that only run scripts still work, but any run that needs Claude fails.
4. Set up the long-lived token as described above.

The app does not need to stay open. Agents run from Task Scheduler or launchd, and the hub runs on its own.

### Update

```
claude plugin marketplace update agencykit
claude plugin update agencykit@agencykit
```

Then run `/agencykit setup` again. Your agents, memories and channels in `~/.agency` are not touched.

## Usage

Describe what you want:

```
/agencykit every weekday at 8:00 check these feeds: <urls>. Log every new story, and send me the
             5 best on Telegram so I can pick which ones go to a script-writing agent.
             Inevitable. Here's the bot token: ...
```

Claude asks about anything missing: the trigger, the inputs, where each output goes, approval or automatic forwarding, one run per item or one per list, and permissions. It then writes the agents, tests the channels, runs them once with real data and shows you the wiring.

| Command | What it does |
|---|---|
| `/agencykit` or `status` | Panel: every agent's state (RUNNING, ready, paused), triggers, queue, next and last run, outputs, and the hub |
| `/agencykit graph` | How agents, channels, inputs and outputs connect |
| `/agencykit run <name> [input]` | Run now, optionally with an input payload |
| `/agencykit dry-run <name> [input]` | Run without effects: lists the messages, outputs, pings and memory changes it would make. Add "without Claude" to stop at the prompt for free. |
| `/agencykit kill <name>` / `kill --all` | Stop a run in progress (script and Claude) |
| `/agencykit pause <name>` / `resume <name>` / `--all` | Stop or restart runs. Events wait in the queue while an agent is paused. |
| `/agencykit queue <name> [--clear]` | Show or drop waiting events |
| `/agencykit triggers <name>` | The agent's trigger table: every row that wakes it, the next run, and who may edit it |
| `/agencykit logs <name>` / `output <name>` / `memory <name>` | Run history, latest result, what it remembers |
| `/agencykit edit <name> <change>` | Change triggers, inputs, outputs, prompt, schedule, and so on |
| `/agencykit remove <name>` | Unregister it (asks before deleting data) |
| `/agencykit webhook <name>` / `tunnel on` | Get the webhook URL and token, or make it public |
| `/agencykit doctor` | Health check |
| `/agencykit namespaces` | Every namespace with its agent count, hub state and webhook port |

The simple commands (`status`, `graph`, `run`, `kill`, `pause`, `resume`, `queue`, `logs`, `output`, `memory`, `webhook`, `doctor`) run instantly: a plugin hook runs them directly and shows the output, without asking Claude. Anything that needs judgment or a confirmation (creating, editing, `remove`, `teardown`, channels) goes to Claude. On Windows the hook needs Git Bash, which Claude Code normally uses already.

To stop everything: `kill --all`, then `pause --all`. In an agent's chat you can send `/status`, `/run`, `/stop`, `/pause`, `/resume` and `/help`.

### The trigger table

An agent's triggers form its **trigger table**. You can change it by asking Claude ("move the quiz to 7:30", "add a one-off run on Friday at 9") or from a terminal: `triggers <name> at 2026-12-12T09:00 --payload '{...}'`, `triggers <name> add '<row>'`, `triggers <name> remove <n>`.

Agents can edit it too. An agent may change the schedule rows of any agent that lists it in `trigger_editors`, including itself. For example, a quiz agent that follows active recall books each next review itself with a growing interval, and the review's card is the run's input:

```json
"inevitable": true,
"trigger_editors": ["quizer"],
"triggers": [{"type": "schedule", "at": "2026-12-12T09:00", "payload": {"card": "...", "interval_days": 1}}]
```

### Checklists

Agents can send checklists you tick off. On Telegram each item is a button under the message: tap it to tick it, tap again to untick it. Taps are handled by the hub, so they cost nothing. The agent reads what you ticked next time it runs, for example to carry unfinished tasks over to tomorrow's plan. On other channels the list arrives as text.

```
Thu 10.12 - today's plan (~120 min)
Deadlines: web project in 12 days
[ ☑ Web: build the nav bar (40m) ]
[ ☐ OS: LRU vs FIFO, 3 frames (30m) ]
```

### Namespaces

A namespace is a separate set of agents with its own hub, webhook port, channels, shared memory and OS jobs. Use one to keep work and personal agents apart, or to try things without touching your real agents. Put `--ns <name>` before any command:

```
/agencykit --ns work setup        # create the namespace and start its hub
/agencykit --ns work status
/agencykit --ns work every Friday at 17:00 ...
```

Without `--ns` every command acts on the default namespace, which is the one you already have. Agents in different namespaces cannot wire to each other. A namespace without its own `auth set-token` uses the default namespace's token. `/agencykit --ns work teardown` removes only that namespace's jobs.

You can run the same commands from a terminal: `python ~/.agency/engine/agency.py status` (`python3` on macOS).

## Channels

Each agent normally gets its own bot or channel. Claude asks for the credentials when you create it.

| Channel | Send | Receive (chat with the agent) | What you need |
|---|---|---|---|
| Telegram | yes | yes | A bot token from [@BotFather](https://t.me/BotFather). Send the bot `/start` once. |
| Email | yes (SMTP) | yes (IMAP, checked every minute) | For Gmail: an [app password](https://myaccount.google.com/apppasswords) |
| Slack | yes (webhook or bot) | yes (Socket Mode) | Two-way needs a Slack app with an app token and a bot token |
| Discord | yes (webhook or bot) | yes (gateway) | Two-way needs a bot with the Message Content intent |
| WhatsApp | yes (Cloud API) | no | A Meta app, a permanent token and the phone number ID. Plain text is only delivered within 24h of your last message; otherwise it needs a template. |

Tokens are stored only in `~/.agency/config/` on your computer. Agents only accept chat messages from you: your Telegram chat, your email address, or your Slack/Discord user ID.

## How it works

```
~/.agency/
  engine/              stable copy of the engine used by the OS jobs and the hub
  agents/<name>/       agent.json, memory.md, script.py, runs.jsonl, threads/, data/ (logs), runs/<time>/
  queue/<name>/        waiting events (one JSON file each)
  shared/memory.md     memory shared by all agents
  config/              channels.json, auth.json, webhooks.json (secrets), settings.json
  logs/engine.log
  namespaces/<ns>/     the same layout for each extra namespace (it uses the shared engine)
```

- **Schedule triggers** are real OS jobs: Task Scheduler tasks in `\Agency\` (`\Agency-<ns>\` for other namespaces), or LaunchAgents `com.agency.<name>` (`com.agency.<ns>.<name>`). They fire even if the hub isn't running.
- **The hub** starts at login. On macOS, launchd keeps it alive. It runs the message listeners, the folder watcher and the webhook server on `127.0.0.1:8787` (other namespaces get the next free port), starts agents with queued events, and logs missed runs after sleep. It restarts itself when the config or the engine changes.
- **A run** takes one event: the engine gathers the inputs, runs the script, then, only if needed, runs `claude -p` with the agent's tool allowlist (`--permission-mode dontAsk`) and a built-in MCP server (messaging, memory, emitting items, pinging agents, proposals). Then it dispatches the outputs. Each run's event, inputs, prompt and output are saved in `runs/<time>/`.

### Safety

- **Daily budget per agent** (`max_daily_usd`, default $5). Each Claude call also gets what's left as its own limit.
- **Agents that book their own runs** can't book them closer than `min_agent_gap_minutes` (default 10), so a runaway rescheduling loop stays cheap.
- **Login alerts.** If Claude's login stops working, failed runs say how to fix it, `status` and `doctor` warn, and the hub messages you once a day on one of your channels. It also warns a month before a `setup-token` token turns a year old.
- **Dry runs** (`run <name> --dry-run`) show what an agent would do without sending, writing or pinging anything.

### Tests

```
python -m unittest discover tests     # or: python -m pytest tests
```

The tests use a temporary folder and never touch `~/.agency` or your scheduled tasks.

### Limits

- Agents run only while you are logged in, because Claude's login belongs to your user account. Missed inevitable runs happen right after you log in.
- WhatsApp is send-only, and the Slack/Discord listeners need the `websocket-client` package.
- macOS can't wake the computer for a job without admin rights (`wake_to_run` is Windows-only).
- Linux is not supported yet.

## Uninstall

```
/agencykit teardown                       # stops all runs and the hub, removes every OS job
claude plugin uninstall agencykit@agencykit
```

Your agents and settings stay in `~/.agency`. Delete that folder to remove everything, or run `/agencykit setup` to bring it all back.

## License

MIT. See [LICENSE](LICENSE).
