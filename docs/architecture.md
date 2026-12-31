# Architecture

How Clark is put together, for someone who wants to read or change the code. New to Clark? Read
[how-it-works.md](how-it-works.md) first: it has the ideas and the words used here, without code.

Paths start at the repository root. Tables are in [data-model.md](data-model.md), decisions (`D-` and letters) in
[decisions.md](decisions.md), configuration and ports in [environment.md](environment.md), trust boundaries in
[security.md](security.md).

**Where to start in the code**

| To change | Look in |
|---|---|
| What an Agent does in a turn | `core/src/clark/agent/`, below: [A text message](#a-text-message) |
| Speech | `core/src/clark/voice/`, below: [A voice turn](#a-voice-turn) |
| What wakes an Agent | `core/src/clark/trigger/`, below: [A scheduled task](#a-scheduled-task) |
| Screen control | `core/src/clark/agent/device_loop.py`, below: [A device action](#a-device-action) |
| Memory and search | `core/src/clark/memory/`, below: [Memory](#memory) |
| A screen of the app | `clients/ui/shared/` for its look, `core/src/clark/ui_api/` for its data |
| A message between the parts | `shared/src/clark/protocol/`; the Kotlin side is generated from it |

Three ideas explain most of the code:

1. **Postgres is the source of truth.** Processes hand work to each other through rows, not through calls. Realtime
   only wakes a reader; the reader then reads the rows, and also reads every 30 s in case a wake was lost
   (`core/src/clark/kernel/live.py`).
2. **One supervisor owns the processes** of the Main Computer and restarts what ends (`core/src/clark/supervisor/`).
3. **Clark's own listeners bind 127.0.0.1.** Other devices reach Clark only through a Cloudflare tunnel.

## Processes and ports

The table of processes is `core/src/clark/supervisor/processes.py`. The supervisor starts `python -m <module>` for
each.

| Process | Module | Port | Work |
|---|---|---|---|
| supervisor | `core/src/clark/supervisor/` | – | Starts, watches and restarts the rest; started by Task Scheduler |
| `agent:<slug>` | `core/src/clark/agent/` | – | One per enabled Agent: takes its tasks and runs model turns. Core is the Agent with `human_channel` |
| `system` | `core/src/clark/system/`, `core/src/clark/trigger/`, `core/src/clark/notifier/` | 56326 (webhooks) | Triggers, phone notifications, periodic work, daily backup |
| `ui-api` | `core/src/clark/ui_api/` | 56337 `/ui` | The apps' views and operations |
| `device-link` | `core/src/clark/device_link/` | 56330 `/devices` | One socket per device; relays voice and control |
| `voice` | `core/src/clark/voice/` | 56331 `/device/<id>`, `/core` | Voice conversations |
| `memory` | `core/src/clark/memory/` | 56335 `/mem` (MCP), 56336 (loopback) | Memory tools, embedding, extraction, ingestion |
| `computer-use` | `core/src/clark/computer_use/` | 56340 `/control` | Screen control of the Main Computer |
| `browser` | `core/src/clark/browser/` | 56339 | Clark's own browser |
| `mcp-host` | `core/src/clark/mcp_host/` | 56334 | Shared MCP servers; runs only while the setting `mcp.shared` names any |
| `device` | `clients/windows/src/clark/device/` | – | This computer as a device; runs only while signed in; uses no database |
| `llm` | llama.cpp server | 56325 | Local models |
| `tunnel` | cloudflared | 56327 (metrics) | Publishes four paths (three for an invited person: no `/mem`) |
| `wsl:clark-db` | `wsl.exe` | – | Keeps the WSL distribution of the Local database running |

The Local database (Supabase in WSL) uses 56320–56329; the full port list is in [environment.md](environment.md).
Outside the Main Computer run the Android phone and watch app (`clients/android/`), the Windows app
(`clients/ui/desktop/`, screens in `clients/ui/shared/`), the `device` process alone on a laptop, and a Cloudflare
Worker that forwards the public memory address to the tunnel (`worker/clark-mem/`). A second Worker
(`worker/clark-hub/`, D-HQ) stands in front of every tunnel: it passes `clark.aston4215.com` to the owner's Main PC and
`clark.aston4215.com/<ten characters>` to an invited person's, gives a new Main PC its address, and sends the pushes of
a Main PC without a Firebase account of its own.

## Who talks to whom

```mermaid
flowchart LR
  apps[Windows and Android apps] -->|/ui| hub[clark-hub]
  devices[Devices] -->|/devices| hub
  hooks[Webhook senders] -->|/hooks| hub
  mcpc[MCP clients] --> worker[clark-mem] -->|/mem| hub
  hub --> tunnel
  tunnel --> uiapi[ui-api] & link[device-link] & system & memory
  link --> voice
  link --> cu[computer-use]
  agents[agent processes] --> voice
  agents --> link & cu & browser & memory & mcphost[mcp-host]
  uiapi & link & system & memory & voice & agents --> db[(Postgres)]
```

On the Main Computer the Windows app and `device` skip the tunnel and connect to 127.0.0.1.

| Connection | Authentication | Code |
|---|---|---|
| App → `ui-api`, device → `device-link` | The owner's hosted Supabase token: signature, expiry, second factor (`aal2`), and `sub` equal to the owner in `devices.auth`; a removed device is refused. Sent in the first message, within 10 s | `shared/src/clark/common/hosted.py`, `core/src/clark/kernel/owner.py` |
| Agent, `device-link` → `voice`; Agent → `computer-use`, `browser`, `mcp-host`, `device-link` `/control` and `/ask` | Header `X-Clark-Key` equal to keyring `control.key`; a request with an `Origin` is refused | `control_key_ok` in `shared/src/clark/common/config.py` |
| Agent → `memory` 56336 | `X-Clark-Key` equal to keyring `mem.loopback_key` | `core/src/clark/memory/server/` |
| MCP client → `memory` 56335 | OAuth access token of the hosted project, for a client the owner granted | `core/src/clark/memory/server/app.py` |
| Sender → webhooks 56326 | A secret per trigger, in the header `X-Clark-Token` or as an HMAC of the body; Google Calendar by its channel token | `core/src/clark/trigger/hooks.py` |
| Core process → database | One `service_role` key for all; the header `x-clark-actor` names the process for the audit log. Keys of a narrower role per process exist and are off until the owner switches them on ([data-model.md](data-model.md#process-roles)) | `core/src/clark/kernel/db.py`, `core/src/clark/supervisor/processes.py` |

## A text message

1. The app sends the operation `chat.send` with an id it chose. `ui-api` inserts the `messages` row under that id, so
   a retry inserts nothing new (`core/src/clark/ui_api/feed.py`).
2. The insert wakes `agent:core`. Its scheduler reads what is waiting, opens a task and claims it
   (`core/src/clark/agent/run/scheduler.py`).
3. The run builds the transcript and calls the Agent's models in order until one answers
   (`core/src/clark/agent/run/task_run.py`, `core/src/clark/providers/`). Tool calls are recorded in `tool_calls`
   before they run and again after they end.
4. The answer streams into `message_spans` as it is written (`core/src/clark/agent/spans.py`). `ui-api` wakes, reads
   the feed again and sends each app the view once whole, then only what changed (D-GU).
5. The end of the run, its result and the messages that follow are written in one transaction (`task_finish`).

A new message from the owner interrupts Core's current run. Core gives work to other Agents by the same `messages`
rows; the result returns as a message.

## A voice turn

1. The device sends the talk request over its `device-link` socket, which relays it to `voice`
   (`core/src/clark/device_link/relay.py`).
2. `voice` opens the conversation and gives the device short-lived speech tokens. With a cloud provider the device
   talks to that provider directly; with a local model the audio passes through `voice`.
3. The final text arrives as an utterance. `voice` inserts it as a `messages` row and tells Core over `/core`
   (`core/src/clark/voice/server.py`, `core/src/clark/agent/voice.py`).
4. Core runs a turn as for text and streams its words to `voice`, which cuts them into sentences and has each spoken
   as soon as it is complete (`core/src/clark/voice/sentences.py`, `core/src/clark/voice/speech.py`).
5. The device reports what was heard. When the owner cuts in, speech and the run stop, and what was not heard is
   marked `unheard`.

Times per turn are kept in `voice_turns`; measurements are in `docs/research/voice-latency.md` (in git history, see [decisions.md](decisions.md)).

## A scheduled task

1. `system` finds the due trigger (`core/src/clark/trigger/loops.py`, `core/src/clark/trigger/schedule.py`).
2. It writes an `events` row whose unique `dedup_key` names the occurrence, and only then moves the trigger's cursor.
   A crash in between repeats the write, and the key drops the duplicate (`core/src/clark/kernel/events.py`).
3. The Agent's process wakes, opens a task from the event and runs it like any other.
4. A failed event is opened again with a growing delay.

Mail, calendar, webhook, file, device, notification and health triggers write the same kind of event.

## A device action

1. The Agent calls `device_task`. The tool checks the Agent's permitted devices and the emergency stop
   (`core/src/clark/agent/tools/device.py`).
2. It opens a control socket: to `computer-use` for the Main Computer when that answers, otherwise to `device-link`,
   which passes the messages to the device. One controller holds a device at a time.
3. If the owner is using the device, a notice is shown for 3 s first. The owner can take it back at any moment, which
   ends the session.
4. The loop reads the screen (element tree and screenshot), asks a model for the next act, sends it, and reads again
   (`core/src/clark/agent/device_loop.py`).
5. The `device_sessions` row gets the outcome. Stored credentials are named by reference; their values are put in just
   before the act is sent and are not in the model's input.

## Memory

- **Write.** Agents write through the loopback tools, outside clients through MCP. Folders and Drive are ingested by
  the worker: a file is parsed in a child process and cut into chunks (`core/src/clark/memory/worker/ingest.py` and
  the `ingest_*.py` beside it, `core/src/clark/documents/`).
- **Work after the write.** The worker embeds with bge-m3, so a new memory is soon found by meaning. In a separate
  loop a model extracts entities and relations (`core/src/clark/memory/worker/`). Rows are claimed with a lease, so a
  dead worker's rows come free.
- **Read.** Search joins word, vector and entity matches in SQL and reranks them
  (`core/src/clark/memory/server/tools.py`). A memory above the caller's allowed sensitivity is treated as not
  existing.

## Where state lives

| Place | What |
|---|---|
| Postgres | Agents, tasks, messages, events, memory, settings, audit log |
| Windows Credential Manager, service `clark.core` | Secrets ([security.md](security.md)) |
| `%LOCALAPPDATA%\Clark` | `config.json` (mode, addresses, data folder), browser profile, ChatGPT sign-ins, app settings |
| The data folder (`data_dir` in `config.json`, else `data/` in the checkout) | Logs, Agent workspaces, models, backups |

## Failure

- **A process ends.** The supervisor starts it again after 1 s, doubling to 30 s; there is no limit on attempts
  (`core/src/clark/supervisor/`). Children die with the supervisor (job object). Task Scheduler starts a dead
  supervisor again.
- **A process hangs.** Its heartbeat goes stale for longer than `tasks.stall_seconds`, and the supervisor kills and
  restarts it.
- **A task's process died.** A sweep every 30 s opens stalled tasks again (`task_claim_stalled`). A `tool_calls` row
  without an end means "may have happened"; the Agent is told so instead of the call being repeated blindly.
- **Realtime drops.** The channel is joined again, and a join counts as a wake. The 30 s read covers the gap.
- **The database is down.** Processes retry. The Local stack is probed and restarted (`core/src/clark/supervisor/`).
- **A socket drops.** Clients reconnect with a growing delay; device-link and ui-api need the token again.
- **Emergency stop** (`system_state.emergency_stop`). Any app or device can set it. Executors cancel their runs, and
  `device-link`, `computer-use` and `browser` refuse work. These three fail closed: if the stop cannot be read, it
  counts as on (`follow_estop` in `core/src/clark/kernel/live.py`). The processes keep running.
