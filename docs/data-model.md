# Clark data model

A reference for the database, for people who change the code. The schema is the SQL in `supabase/migrations`; this page
explains it. The way of a message or a task through these tables is easier to follow in
[architecture.md](architecture.md#a-text-message).

| Looking for | Go to |
|---|---|
| What a table holds | [Tables](#tables) |
| `messages` and `memories`, which are views | [Physical tables and views](#physical-tables-and-views) |
| What a process may read and write | [Process roles](#process-roles) |
| A trigger's settings, and what its `problem` means | [Trigger specs and cursors](#trigger-specs-and-cursors), [Reading `problem`](#reading-problem) |
| A database function | [Functions](#functions) |
| What wakes a process | [Realtime](#realtime) |

Every table is in `public` with row level
security on and no policies, so only the service key and the process roles below read them. Deletion is real and
follows the declared cascades; `audit_log` is append-only.

## Physical tables and views

The logical `messages` and `memories` interfaces below are service-only, security-invoker views, and read
projections only (D-EI). The one write through a view is an insert into
`messages`: its INSTEAD OF INSERT trigger `messages_write` checks the routing and label rules and splits the row into
`message_content` and `message_delivery`. Every other write names the physical table: an update or delete through
`messages` and any write through `memories` is refused by Postgres (`cannot update view ...`). Two table triggers keep
the rules the view's triggers held: `message_delivery_guard` allows `cut` and `unheard` only on Core's
`conversation` messages to the owner, and `memory_subtype_exclusive` refuses an id in both `memory_facts` and
`document_chunks`. Realtime publishes tables, not views: a subscriber names the physical table and its filter (a
delivery change has no routing column, so a watcher of messages also watches `message_delivery` unfiltered).

| Physical owner | Responsibility |
| --- | --- |
| `message_content` | Identity, routing, generated message body, output kind/severity, streaming and transcript position; index `message_content_item_idx` on `item_id` |
| `message_delivery` | Read/cut/unheard status and notification ladder state; indexes on `call_id` and `ladder_event` |
| `memory_content` | Stable memory identity, content, hash, embedding, provenance, category, sensitivity and source (D-GC); graph foreign keys target it |
| `memory_facts` | Fact status, time bounds, supersession and derived-document provenance; indexes on `superseded_by` and `derived_from` |
| `document_chunks` | Document membership, chunk sequence and source epistemic status; index on `superseded_by` |
| `memory_processing` | Separate embedding/extraction claims, retries, failures and completion |
| `segment_members` | Membership of canonical `transcript_items` in conversation segments; no copying on replacement |

`document_store` preserves a URI/writer document's ID and increments `revision` when its chunk content changes.
Replacing a revision invalidates its extraction claim and replaces its indexed chunks and derived facts.
`ingest_store` commits document content and source-version tracking together; source removal takes the same
source lock. Local renames preserve IDs when an unambiguous filesystem identity and version match.

Worker completion requires a current, unexpired claim token. Renewal cannot revive an expired claim.
Task completion similarly requires a run ID; the old unfenced overloads are removed.
`span_cut` atomically updates delivered transcript text, later span offsets, message delivery and the cut note.
The first trim preserves `content.generated_text`; repeated text is located by `item_offset`, never a last-match search.
Ambiguous legacy positions are left untrimmed and the explicit cut note still records what the owner heard.
Historical transcript copies are retained because equal text is insufficient evidence of identity.

## Process roles

There is a database role per kind of process. They are off: a process uses the service key
unless the owner switched its role on (`python -m clark.setup db-roles`, keyring `db.roles`) and the stack signs its
keys with a secret of its own (`own-secret`, keyring `db.jwt_secret`). The supervisor then signs a key naming the role
at each start of the process and gives it in the environment, from which `kernel/db.py` takes it at once.

| Role | Process | May |
| --- | --- | --- |
| `clark_mcp_host` | `mcp-host` | Read `mcp_servers` and `settings`; write `heartbeats`, as every role |
| `clark_screen` | `browser`, `computer-use` | Read the emergency stop and set it, not clear it (`device_stop`); report an error to Core |
| `clark_agent` | every Agent but Core | Its work: tasks, messages, sessions, the ledger, triggers, device sessions. Not: decide an approval, write `agents`, `agent_routes` or `settings`, read a memory table or `mem_clients` |
| `clark_core` | Core | An Agent's, and calls, routes, `agent_define_core` and `approval_decide_voice` |

The roles pass row level security (`bypassrls`) and are bounded by grants on tables, columns and functions: a missing
grant is error 42501, where a missing policy would be an empty answer. Realtime alone is silent about a missing select,
so `process_roles_test.sql` names every table each role watches. Two rules are triggers for these roles only:
`approvals_role_guard` (no role decides an approval by an update) and `message_content_role_guard` (none writes a
message as the owner). Seven functions run as their owner, so that a role may call them without the tables they write:
`agent_define_core`, `approval_decide_voice`, `device_claim_check`, `device_hold`, `device_stop`, `memory_bundle`,
`task_cancel`. Two of them allow a role less than the service key, by the request's `role` setting: `device_stop` only
sets the stop for `clark_screen`, at no later time than now, and `device_hold` only lengthens the owner's hold for an
Agent.

A role is not bounded by row: an Agent's key reaches the tasks and messages of every Agent. It also reads any memory:
`memory_bundle` takes its limits and sensitivities from the caller, and the key names no Agent to look them up by. A
check there alone would close nothing, as `session_segments` and `transcript_items` hold what every Agent was given.
Nor does a role hold a hostile Agent with a shell, which runs as the owner's Windows user and can read the keyring.

`own-secret` ignores Ctrl+C. If it is killed, the stack may sign with a secret that was not stored, and Clark stays
paused: `own-secret-undo` repairs both.

A new table or function gives these roles nothing; grant what a process needs in its migration and add it to the test.
`test_stack.py --role clark_agent --pytest core/tests/agent` runs Clark's code with the role's key and lists every
refusal. Roles belong to the cluster and a backup holds only their grants, so a restore makes the roles first.

## Tables

| Table | Holds | Rules |
|---|---|---|
| `agents` | One row per Agent: `slug`, `name`, `system_prompt`, `model` (D-DY: one pair `{provider, model}` with provider `anthropic`, `openai`, `google` or `local`, keys from `api_keys`; an `openai` pair with `base_url` also names `credential`, a keyring entry name under `clark.core`; null = not configured, the Agent waits), `permissions` (a JSON object of `bash`: true/false, `google_accounts`: list of emails, and since step 8 `devices` (device ids) and `credentials` (names), `health` (true/false, the health tools and triggers; off unless exactly `true`), and since hardening plan 2 `approval` (tool names that wait for the owner, an MCP tool as `mcp.<server>.<tool>`; not `task_done`, `task_failed`, `tell_manager`), `paths` (folders the file tools may use) and `mcp` (names of MCP servers): lists of strings; since D-EU `device_paths` (an object of device id to the folders the file tools may use on that device); and `oversee` (D-GH: `team` or `all`, whose work the Agent sees; absent = none; Core cannot grant it); the Agents page (agent.add|edit) refuses an unknown key or a wrong type, and a stored value that fails this is listed as `[invalid permissions: ...]` and grants nothing it should not: `bash` only for `true`), `workspace`, `human_channel`, `enabled`, `group_id` (the Agent's group, set null when the group goes), `parent_id` (D-GH: the superior; never on Core, no cycle, set null when the parent is deleted; only a migration or SQL sets it, nothing in the app or in Core's tools does. Null only sends the Agent's error reports and notices to Core: for messages and work it still needs a route to and from Core, unlike an Agent whose `parent_id` is Core), `created_by` (D-EN: `owner`, the default, or `core` for an Agent Core created through `agent_define_core`; the owner editing its permissions sets it back to `owner`). A model Core writes may name only `{provider, model}`, both non-empty (no `base_url`, no credential); the `device_paths` Core grants stay within Core's own, per device and per path; `model_gone` (D-FQ: since when the provider's list no longer has the Agent's model; the Agent waits; cleared when `model` changes or the model is back) | At most one row with `human_channel` (Core). Seeded with Core (`slug = 'core'`), its prompt seeded by the migration (D-GB). |
| `agent_routes` | The owner's route table `(from_agent, to_agent)`; a parent and its child by `parent_id` need no row (D-GH); a null `parent_id` is not Core here | Cascades with either agent. |
| `messages` | Owner and Agent messages in threads; `from_agent`/`to_agent` null means the owner; `kind` (`message`, `error`, `result`, `notice`) | Agent to Agent (`message`, `result`) needs a route or a stored parent and child (`agent_reaches`), else `no route from <slug> to <slug>`. `kind = 'error'` (D-R) goes only from an Agent to Core or a superior of its own (D-GH; Clark writes it to `agent_superior`) and needs no route, else `error reports go only from an agent to a superior`. The one exception to `agent_superior`: the result of a task the owner started that cannot be delivered goes to Core. `kind = 'result'` (D-S) is a task's result sent back to its requester; a task started by a result, an error or a notice sends no result back. `kind = 'notice'` (D-X) goes only from an Agent to Core or a superior of its own and needs no route, else `notices go only from an agent to a superior`. `label` (`report`, `conversation`, `critical`) only on Core to owner rows. `priority` (`normal` or `high`, null = normal; only on a `report`), and the ladder columns `ladder_state` (`gate` waiting for the voice-report gate, `speaking`, `calling`), `ladder_tries`, `laddered_at`, `ladder_result` (`heard`, `cut`, `failed`, `declined`), `call_id` (the call carrying it, set null) and `ladder_event` (the `report_ladder` event speaking it; a Core span carries the event of its turn). `ladder_speak(core, ids, body, key)` inserts the event (once per key) and marks the rows in one call. `streaming` (default false) is true while Core is still writing the span (its `body` then holds only the first text and the rest is in `message_spans` until `span_finish`); `item_id` is the `transcript_items` row that holds the span's text (set null when the item goes), so a cut edits that item and no other; index `message_delivery_unread_idx` covers the unread rows. Voice columns: `spoken` (an owner message that came by voice) and `device_id` (the device it came from, set null) only on owner rows; `cut` and `unheard` (a Core `[Conversation]` span nobody heard, which counts as a new report) only on Core `conversation` rows; the guard refuses them elsewhere. `approval_id`: the pending approval that a Core high report announces on the ladder (D-EV); only Core's high reports may carry it. It is deleted with the approval (on delete cascade), and the unique index `message_content_approval_idx` allows one report per approval. |
| `tasks` | Every unit of work: owner Agent, parent, origin message, `state` (`open`, `running`, `waiting`, `done`, `failed`), `heartbeat_at`, `restarts`, `result`, `stall_reported`; `run_id` (the run that holds the task, see "Functions"); `body` (a subtask's text); index `tasks_parent_idx` on `parent_id` | `waiting` is a task with a pending approval or an open subtask: it does not beat and the stall sweep skips it. A task is closed (`done`/`failed`) exactly when it has a result. `stall_reported` is set by the supervisor once its stall report to the Agent's superior is written (when `restarts` reaches `tasks.report_after_restarts`); the task keeps being retried. A message starts at most one task: unique `origin_message_id` where set; likewise an event starts at most one task: unique `origin_event_id` where set. |
| `events` | Something that happened for an Agent and may start a task (D-W): `agent_id`, `source` (`gmail`, `calendar`, `calendar.upcoming`, ...), `body`, `payload`, `state` (`new`, `taken`, `failing`), `attempts`, `last_error`, `retry_at`, `backlog_reported`; index `(agent_id, created_at)`; `trigger_id` (the trigger that produced it, set null when the trigger is deleted) and `dedup_key` (unique, chosen by the source; backfilled with `id::text`) | Cascades with the agent. A source inserts with `Db.insert_new(..., "dedup_key")`, so a repeat delivery stores nothing. `history_prune()` deletes a finished event (`taken`, no task of it `open`, `running` or `waiting`) 30 days after `created_at`. |
| `triggers` | What wakes an Agent: `agent_id`, `kind` (`gmail`, `calendar`, `schedule`, `webhook`, `device`, `notification`, `manual`, `file_watch`, `monitor`, `health`), `spec` and `cursor` (per kind, see "Trigger specs and cursors" below; the cursor is the source's own state, always per trigger, D-AQ: triggers sharing one outside connection each keep that connection's state and the connector groups the reads), `created_by` (null = the owner), `enabled`, `problem` (the last reported problem text; see "Reading `problem`" below) | Cascades with the agent; `created_by` is set null when that agent is deleted. |
| `sessions` | One model session of an Agent, optionally for a task, with provider and model | |
| `transcript_items` | The provider-neutral transcript of a session (`system`, `user`, `assistant`, `thinking`, `tool_call`, `tool_result`); `segment` is set by a trigger to the session's newest `session_segments.seq` (0 when none); index `(session_id, segment, id)` | Cascades with the session. `history_prune()` deletes the rows of a session that ended more than 90 days ago. |
| `session_segments` | Context segments of a session: `(session_id, seq)`, `summary` (what came before, written by a model), `bundle` (the memory bundle read when the segment started), `started_at`. A turn replays only the newest segment; a new segment copies the last turns as new items and nothing is deleted. `segment_replace(session, summary, bundle, item ids)` makes one in one transaction; `memory_bundle(settings.memory.bundle)` reads the bundle (facts, episodes, entities, contradictions) | Cascades with the session. |
| `tool_calls` | Every tool call, logged as started before it runs and finished after; `id` is the idempotency key; `run_id` is the run that began or ended it; index `tool_calls_session_idx` on `session_id` | An unfinished row after a restart means "may have happened". The trigger `tool_calls_lease` refuses a begin or an end whose `run_id` is not the task's (`task <id> lost its lease`). `history_prune()` deletes the rows of a session that ended more than 90 days ago. |
| `api_keys` | The key pool (D-DY): `id`, `provider` (`anthropic`, `openai`, `google`, `elevenlabs`, `azure`), `kind` (`api_key`, or `token` for a subscription: an Anthropic setup-token token, or (D-EK) an OpenAI ChatGPT sign-in whose tokens are in its Codex folder, `%LOCALAPPDATA%\Clark\codex\<id>` on Windows (the data folder may be exFAT, which cannot be made owner-only) and `<data>/codex/<id>` elsewhere, not the keyring nor a backup), `label` (1-60 characters, unique per provider), `priority` (unique per provider, deferred; 1 = first), `region` (Azure only, `^[a-z0-9]+$`), `broken` (null or `unauthorized`), `created_at` | Never a value: those are keyring `key.<id>`. Row level security on, no policy; published to Realtime. Written by Settings → Accounts and keys (audited as `key.add`, `key.move`, `key.replace`, `key.rm`, `key.budget` with provider, label and kind); processes set `broken`. Reordered with `api_key_move(id, position)`. |
| `key_usage` | One row per counted use of an API key (D-FY): `key_id` (cascade), `at`, `amount` (dollars; characters for `elevenlabs`, hours for `azure`; null when the model has no known price), `model` (null for voice); index `key_usage_key_idx` | `history_prune()` deletes rows older than 40 days. Not published to Realtime (a row per model call). |
| `key_budgets` | The owner's budgets of an API key: `(key_id, span)`, `span` `five_hour`, `week` or `month`, `amount` (more than 0, in the key's unit), `refresh_at` (one refresh; the others follow from it) | Cascades with the key. |
| `key_windows` | What the provider last said of a subscription: `(key_id, span)`, `percent`, `resets_at`, `read_at` | Cascades with the key. |
| `model_prices` | Dollars per million tokens by model id, one row per `provider` (`anthropic`, `openai`, `google`): `models` (jsonb), `read_at` | From models.dev, once a day. |
| `model_limits` | A limited key's reset time: `(provider, model, credential)`, where `credential` is the `api_keys` id since D-DY (`''` for a keyless entry), `until`, `reason`, `created_at` | Read by every Agent process, so one 429 holds the key for all of them and a restart does not forget it. Only a real limit is stored, never an auth failure. Removing or replacing a key on Settings → Accounts and keys deletes its rows. |
| `model_lists` | One row per provider (`anthropic`, `openai`, `google`), D-FQ: `models` (newest first: `{id, name, context, released, seen}`), `whole` (the provider's whole list: not Claude Code's short one, nor Codex's, which may be its bundled one; only a whole list says a model is gone), `read_at` (the last read that worked), `failed_at` and `error` (the last read, when it failed: the exception's class name, never its text) | In Realtime. |
| `usage` | One row per model call: `at`, `agent_id` (cascade), `task_id` and `session_id` (set null; indexes `usage_task_idx`, `usage_session_idx`), `provider` (the provider, not the adapter: `anthropic`, `google`, `openai`, `local`), `model`, `input`, `output`, `cache_read`, `cache_write` | `input + cache_read + cache_write` is the prompt. The Usage views (`usage.page`) sum it. The `anthropic` provider (Agent SDK) reports one row per turn. Memory extraction runs for no Agent: its rows have no agent, task or session (D-FW). `history_prune()` deletes the rows of a session that ended more than 90 days ago; a row of no session stays. |
| `message_spans` | The text a streaming span gained: `(message_id, seq)`, `text` | Cascades with the message. `span_finish` joins the rows into the message body and deletes them. Published to Realtime. |
| `approvals` | An owner approval for a tool listed in `permissions.approval`: `agent_id`, `task_id` (cascade), `session_id`, `tool`, `args` (validated), `summary` (one English line), `state` (`pending`, `approved`, `denied`, `executing`, `executed`, `failed`, `outcome_unknown`), `decided_via` (`cli`, `android`, `windows`, `wear`, `voice`), `evidence_message_id` (the owner's spoken message a voice decision rests on, set null; `approval_decide_voice(id, approve, message)` refuses a message that is not the owner's, not spoken, not newer than the request or more than 120 s old), `outcome`, `reported_at`, times | No expiry. The stored arguments run at most once. Published to Realtime. Audit: `approval.request`, then `approval.<state>` (details: tool, agent, via; never the arguments). |
| `agent_groups` | An Agent Group: `name` (unique), `duty`, `manager_agent_id` (set null) | Audit: `group.add`, `group.edit`, `group.rm`. |
| `mcp_servers` | A generic MCP server: `name` (`^[a-z0-9][a-z0-9-]{0,19}$`, unique), `transport` (`stdio`, `http`), `command`, `args`, `url`, `env_keys` (names only), `enabled`, `tool_pins` (D-EM: tool name -> `{hash, description, parts, definition}`, the SHA-256 of the definition the owner pinned (`tool_hash`; `parts`: each part's own hash, to name what changed; `definition`: all that the hash covers as lines, to show what changed; a pin from before one of these was kept has none); null = not adopted yet, an Agent's next listing pins every tool it sees; a server added on the Connections page starts with `{}`; written by Accept there (`mcp.pin`) and by that adoption only) | Never a secret: env values and OAuth tokens are keyring `clark.core` `mcp.<name>.env.<KEY>`, `mcp.<name>.oauth.tokens` and `mcp.<name>.oauth.client` (each with the `server_url` it belongs to, and no sign-in for another one; an entry from before this names none and is still used; long values in parts, `<entry>.<generation>.<i>`, marker last). Audit: `mcp.add`, `mcp.edit`, `mcp.rm`. |
| `settings` | Key/value settings | Seeded: `tasks.stall_seconds` 120, `tasks.report_after_restarts` 3, `agents.loop_report_after` 20, `google.pubsub` (`project`, `topic`, `subscription`, `account`), `hooks.public_url`, `schedules.default_timezone` (`Asia/Seoul`), `google.accounts` (connected account emails, `[]`; the keyring cannot list its entries), `devices.auth` (`url`, `publishable_key`, `owner_user_id`; a null owner means every device is refused), `fcm` (`project`, `account`), `notify.busy_calendars` (`[]` = the `google.pubsub` account's `primary`) and `notify.home` (`null` or `{lat, lon, radius_m}`), `notify.ladder_seconds` (300, the wait before a high report is told by voice), `notify.quiet_hours` (`null`, or `{"from": "23:00", "to": "07:00"}` in the owner's time zone: no report is spoken unasked and none rings), `home.setup_hidden` (whether Home's "Set up Clark" list is hidden; true where the owner had already written to Clark), `call.ring_seconds` (30), `call.retry_seconds` (300), `call.silence_seconds` (20), `call.connect_seconds` (15), `notify.places` (`[]`, a list of `{name, lat, lon, radius_m}`, edited on the Devices page, Places tab; a radius below 100 m is accepted with a warning, a name has no length bound). The numbers trigger reports and recovery and never block; `google.pubsub`, `hooks.public_url`, `schedules.default_timezone` and `google.accounts` are configuration. `voice.stt` and `voice.tts`, each `[{"provider": "local"}]`; the owner adds cloud entries on Settings → Voice. `mcp.shared` (`[]`): the names of the stdio MCP servers that run once, in `mcp-host`, for every Agent. `backup.at` (`"04:00"`, local time) and `backup.keep` (3): the daily encrypted backup's time and how many files are kept. `memory.bundle`: `{"facts": 40, "episodes": 30, "days": 7, "entities": 20, "contradictions": 10}`, how much of the memory a new context segment starts with. |
| `devices` | The owner's devices: `id` (made by the device), `name`, `platform` (`android`, `windows`, `wear`), `worn` (a watch on the wrist; null = its sensor has not spoken, and for every other device), `fcm_token`, state flags `screen_on`, `locked`, `earphones`, `at_home` (null = unknown) with `state_at`, `hardware_hash` (hex sha256 of `<platform>:<hardware id>`; Windows: MachineGuid and the user SID, so two Windows profiles are two devices), `capabilities` (what the app build supports: `voice`, `control`, `notifications`, `location`, `files`, `health`), `foreground_app`, `last_input_at`, `network` (`wifi`, `cellular`, `ethernet`, `bluetooth` = a watch on its phone's network, `none`; Windows sends none), `battery` (0 to 100) and `place` (the named place the device is in; empty = none), `control` (a controller may drive the device now; default false) and `unlock` (`none`, `ready`, `paused`: whether the phone can unlock itself for Clark; default `none`), and `connected_at` / `disconnected_at` (connected = `connected_at` set and `disconnected_at` null or older), `owner_until` (the owner's take-back hold: while it is in the future, `device_task` is refused with `owner_in_use`; set to the take-back time plus 180 s, moved later by each `last_input_at` report, cleared by a report of locked or, but for a watch, screen off, unless it comes within 10 s of the take-back), `owner_since` (when that hold was set), `created_at` | Published to Realtime. |
| `conversations` | Voice conversations: `id`, `device_id` (the device that opened it, cascade), `opened_at`, `closed_at`, `close_reason`; `call_id` (the call it answers, set null), `opened_by` (the voice report it was opened for, set null when that message goes; `voice`'s restart recovery counts it unheard). | A unique index on `(true)` where `closed_at is null` allows one open conversation. Published to Realtime. |
| `calls` | The live phone-style call: `origin` (`ladder`, `core`), `reason` (`core` calls), `state` (`ringing`, `waiting`, `connected`, `ended`), `result` (`answered`, `declined`, `cancelled`, `stopped`; null until ended), `tries`, `ring_until`, `next_at` (when `waiting`), `dropped` (`waiting` after an answered call lost its link, until it rings again: the devices show no missed call), `device_id` (the answering device, set null), `answered_at`, `conversation_id`, `end_requested_at` (a hang-up or `call_end` on a connected call), `ended_reason` (`owner`, `call_end`, `dropped`, `stopped`, `declined`, `cancelled`), `ended_at`. | A unique index on `(true)` where `state <> 'ended'` allows one live call. Every transition is a service-role function: `call_ring(ids)` (join or start a ladder call; NULL under the emergency stop), `call_start(reason)` (refuses `emergency_stop`, `call_live`, `conversation_open`), `call_answer(call, device, at)` (counts only when `at` <= `ring_until` and now <= `at` + `call.connect_seconds`; one winner), `call_decline`, `call_drop` (a connected call back to `waiting` with `next_at` now, or finished when an end was requested), `call_finish(call, reason, result)`, `call_end_request`. Published to Realtime. |
| `talk_requests` | A device asks Core to start or end a conversation: `action` (`start`, `end`), `device_id` (cascade), `created_at`, `handled_at`, `about` (jsonb, what the talk is about), `result` (`opened`, `offline`, `failed`). | Published to Realtime. |
| `voice_turns` | One row per spoken turn: `conversation_id` (cascade), `message_id` (set null), `stt`, `tts` (the providers used), `marks` (jsonb, milliseconds from speech end, null when absent: `final`, `core_signalled`, `first_sentence` (the first piece sent to TTS: a first clause, cut at its first comma, D-DZ), `first_audio_sent`, `first_sound`). | `history_prune()` deletes the turns of a conversation closed more than 30 days ago. |
| `health_samples` | One health value: `kind` (`heart_rate`, `blood_oxygen`, `blood_pressure`, `steps`, `sleep`, `asleep`), `start_at`, `end_at`, `value` (heart rate: the average of a 5-minute bucket; blood pressure: the upper value; steps: the day's count so far; sleep: minutes; asleep: 1 or 0 from `start_at` on), `low`, `high` (heart rate: the bucket's extremes; blood pressure: `low` is the lower value), `source` (`health_connect`, `watch`), `device_id` (set null: a removed device's values stay), `external_id` (its name on the device); unique `(device_id, external_id)`, so a repeated read changes the row; index `(kind, start_at)`. Readers take one row per start: Health Connect's before the watch's, of a day's steps the larger | Never pruned. `health_clear()` (op `health.clear`, audit `health.clear`) deletes all rows. Row level security on, no policy; not published. |
| `removed_devices` | Tombstones of devices removed on the Devices page: `id` (the device id) and `removed_at`. `device-link` refuses a removed device until the owner signs in again after `removed_at`, and then deletes the row | Row level security on, no policy: only the service key reads it. Not published to Realtime. |
| `notify_state` | One row (`id = 1`): the notifier's `state` (jsonb) and `changed_at`. `state` is `{version, reports: {count, through}, emergency: [{id, body, created_at}], core_down, home}`: `reports` counts the unread `[Report]` messages and `through` is the newest one's `created_at` (null when none); `emergency` lists the unread `[Emergency]` messages; `core_down`: Core's heartbeat has been older than 60 s for 60 s; `home` is `notify.home`; `version` rises by one on each change. Since protocol 4 `emergency` is `critical` (the unread `[Report:critical]` messages), `reports` also has `high` (the unread high reports), and the state has `stop` (the emergency stop), `approvals` (`[{id, agent, summary, created_at}]`, pending, oldest first) and `places` (`notify.places`). Streaming rows are not counted. The Pydantic model is `NotifyState` in `shared/src/clark/protocol/contracts.py` | Only the notifier writes it. Published to Realtime. |
| `heartbeats` | Last heartbeat per `(kind, id)`, for example `('process', 'agent:core')`; `('disk', 'slow')` is the last write the local database's drive took 5 s or more for (`supervisor/disk.py`); kind `alive` (`('alive', 'system')`, `('alive', 'device-link')`) is written from the process's work path, and the supervisor restarts a process whose `alive` beat, or for an Agent whose `process` beat, is older than `tasks.stall_seconds` (spec §5.5). `tunnel`, `llm`, `device` and `wsl:clark-db` write none: the supervisor writes their `process` beat while each one answers (`supervisor/beats.py`), for display only. Kind `key` (`('key', <api_keys.id>)`): when the key last served a call; removed with the key | Not published to Realtime. |
| `system_state` | One row: `emergency_stop`, `changed_at`, `device_stop_at`, `stop_set_at` (below), `core_stop_at` (the owner's last Stop of Core's turn, `chat.stop`), `health_cleared_at` (the last "Delete all health data"; a sample that ended at or before it is not stored again) | |
| `audit_log` | Append-only record of actions | UPDATE, DELETE and TRUNCATE are refused. `history_prune()` never touches it. |
| `memories` | Long-term memory, a read-only view over `memory_content`, `memory_facts` and `document_chunks` (D-CC to D-CF): `content`, `content_hash` (generated: md5 of the content with white space runs collapsed, trimmed, NFC, lower case), `embedding` (bge-m3, 1024, null until the `memory` process embeds it), `epistemic_status` (`confirmed_fact`, `owner_statement`, `external_info`, `inference`), `occurred_at`, `valid_from`, `valid_to`, `status` (`active`, `superseded`, `contested`), `superseded_by`, `writer` (`owner`, `agent:<slug>`, `client:<client_id>`), `source` (`{uri, note}`), `document_id` and `seq` (a document's chunk), `extracted_at`, `extract_problem` | Written only through `memory_write`. A document's chunks cascade with it; `superseded_by` is set null when the newer memory is deleted. Indexes: HNSW cosine on `embedding`, GIN on `to_tsvector('simple', content)` and trigram on `content`, `content_hash` of active rows, unique `(document_id, seq)` of chunks, `created_at` of rows missing an embedding or extraction. Also `claimed_by`, `claimed_at` (the memory process's claim; one older than 10 minutes is free), `retry_tries`, `retry_at` (a failed embedding or extraction waits `30 * 2^(tries-1)` s, at most an hour), `derived_from` (the document whose extraction made this memory; cascades with it; such memories are inserted extracted and never judged). Since D-GC: `category` (`profile`, `person`, `relation`, `event`, `work`, `finance`, `health`, `preference`, `place`, `device`, `system`, `rule`, `document`, `uncategorized`) and `sensitivity` (`normal`, `personal`, `sensitive`, `secret_ref`: it only says where a secret is), both required and without a default; `source_kind` (`conversation`, `email`, `calendar`, `document`, `device`, `notification`, `web`, `agent`, `owner_ui`, `import`), `source_ref` (the id of the message, mail, calendar event, document or task; a file's path) and `extraction_method` (`owner_dictation`, `conversation`, `llm_extraction`, `consolidation`, `import`, `agent_write`), null for a memory written before it. |
| `documents` | A document written as chunks: `title`, `uri`, `writer`, `description` (the extractor's two sentences), `extracted_at`, `extract_problem`, `claimed_by`, `claimed_at`, `retry_tries`, `retry_at` (the same claim and backoff as `memories`; a document is extracted once, its chunks are only indexed) | Deleting it deletes its chunks and the memories derived from it. A document written with a `uri` replaces the same writer's earlier documents with that `uri`; unique index `documents_uri_writer_key` on `(uri, writer)`. |
| `entities` | The entity graph's nodes: `name`, `type` (`person`, `organization`, `place`, `device`, `account`, `project`, `other`, D-GC), `aliases`, `embedding` (bge-m3 of the name), `merged_into` | A merged entity keeps only `merged_into`; its links, relations and names moved to the other (`entity_merge`). |
| `memory_entities` | `(memory_id, entity_id)`: the entities a memory mentions | Cascades with either side. |
| `relations` | `subject_id`, `predicate` (`^[a-z][a-z0-9_]{0,63}$`), `object_id`, `memory_id` (the memory asserting it), `valid_from`, `valid_to` | Cascades with its memory or either entity. Relations of a superseded memory are left out of search's graph. |
| `contradictions` | Review items: `memory_a` (the newer, or the stale memory), `memory_b` (null exactly for `stale`), `kind` (`conflict`, `duplicate`, `stale`), `reason`, `resolved_at`, `resolution` (the note of `memory_resolve`; `memory_near_duplicate` also records `duplicate` pairs). At most one open `stale` item per memory (`contradictions_stale_open_idx`) | Cascades with either memory. |
| `mem_clients` | OAuth clients the owner granted on the consent page (D-CL): `client_id` (unique), `client_name`, `created_at`, `rights` (`text[]` of `read`, `write`, `delete`; clients granted before keep all three, a new grant gets `read` and `write`; read on every call) | Made only by `POST /mem/grants` with the owner's `aal2` session; the `memory` process's MCP server (`clark.memory.server`) refuses a client token without a row. Revoking is deleting the row (Memory → Clients, Remove). Row level security on, no policy. |
| `device_sessions` | One row per drive of a device (step 8): `device_id` (cascade), `agent_id` (cascade), `task_id` (set null), `goal`, `recipe`, `started_at`, `ended_at`, `stop_at` (the owner asked this session to stop), `outcome` (`done`, `failed`, `taken_back`, `stopped`, `offline`, `locked`, `in_use`, `denied`, `model_failed`, `control_off`, `needs_input`, `abandoned`, `idle` (no action for 300 s), `owner_in_use` (a claim refused by the take-back hold), `not_worn` (a watch taken off as the session started) and `busy` (a call or an alarm on the phone or watch as it started)), `result`, `steps` (jsonb: each batch with `on`, the names of its elements, shown to the owner on the Devices page) | Unique index `device_sessions_one_open`: one open session (`ended_at` null) per device. The trigger `device_sessions_claim_check` refuses an insert of an open row while the device's `owner_until` is in the future (error `55000`, `owner_in_use`), so the hold cannot go stale between a read and the claim. Service role only. Published to Realtime. |
| `device_recipes` | Saved steps for an app: `platform` (`windows`, `android`, `wear`), `app`, `name`, `params`, `steps`, `created_at`, `used_at`, `final` (jsonb `{app, host, expect: {role, name}}`: the last targeted step's element, checked after a replay; null on older recipes, which always hand over to the model); unique `(platform, name)` | Service role only. |
| `credentials` | The index of what the keyring holds: `name` (`^[a-z0-9][a-z0-9._-]{0,63}$`, the key), `apps`, `sites` (lower-case domains only), `parts` (one or more of `user`, `password`, `totp`), `created_at`, `updated_at` | Never a value: those are keyring `cred.<name>`. Service role only. |
| `ingest_sources` | A folder the memory process reads (D-DE): `kind` (`local`, `drive`), `location` (an absolute path, or a Drive folder id), `account` (Google account; drive only), `enabled`, `cursor` (jsonb: Drive's `page_token`, or a rescan time), `problem` (why the source cannot be read), `created_at`; unique `(kind, location, account)` and, for a local folder, `location` alone | Row level security on, no policy; published to Realtime (the process reloads on a change). A source covers its folder and every subfolder. |
| `ingest_files` | One row per file of a source: `source_id` (cascade), `key` (the path, or the Drive file id), `version` (local: `<mtime_ns>:<size>`; Drive: the file's version), `document_id` (set null), `problem`, `seen_at`; primary key `(source_id, key)` | Row level security on, no policy. A changed version replaces the file's document; a removed file deletes it; a subfolder or file that cannot be read keeps its rows and documents (the source gets a `problem`). Index on `document_id`. |

Settings added later: `compute` (D-CH: the device of each local model use, `{}` until
setup fills it) and `memory.model` (D-DY: the extractor's provider/model pair,
`null` = Core's `model`).

### Device protocol 4 tables and files

- `device_queues`: `device_id`, `queue_id` and `last_seq`, the newest queued message
  device-link handled for a device. A `hello` with another `queue` id (new install, deleted file) resets `last_seq`,
  so a fresh queue is never mistaken for duplicates. Not published; only the service key reads it.
- `device_accept` takes `file_result` (D-EU) and stores nothing of it: device-link hands
  the answer to the waiting `/ask` and drops its `data` before the call, so file contents never reach a row.
- `system_state.device_stop_at`, `system_state.stop_set_at` and the function `device_stop(set, at)`. `stop_set_at` is
  the time of the last stop SET from any source: the app's emergency stop (`estop.set`) and a device each call
  `device_stop` with their own `at`, and computer-use writes it for Ctrl+Copilot during its hold. A stop SET always
  applies (raising the stop is never refused as stale). A CLEAR applies only when its `at` is newer than both
  `device_stop_at` (the last tap in an app or on a device) and `stop_set_at`; a stale clear is dropped and the stop
  stays on. `at` and `stop_set_at` can come from different clocks (the device that was tapped, and the PC that ran
  computer-use); both keep network time, and a skew can only make a clear fail (the safe side) or let one queued
  within the skew through. It moves `changed_at` only when the stop really changes.
- `phone_notifications`: the newest notification per phone and `key`: `package`, `app`,
  `title`, `text`, `can_reply`, `posted_at`, `received_at`, `removed_at` (when a `notifications_shown` message
  of the device no longer listed the key; null again when it is posted again). Kept `PHONE_NOTIFICATION_DAYS` (3) days; the `system`
  process prunes hourly with `phone_notifications_prune(days)`. Not published; only the service key reads it.
- Trigger kind `notification`: `spec.app` (`app`: a package name, or `*` for any app; the Agent must list a phone or watch), one event per
  posted notification key and post time. An Agent whose `permissions.devices` lacks the device gets the event dropped. A trigger
  whose Agent has no phone or watch left gets a problem from `system` (`trigger.loops.phones`, within 30 s). The
  event's `payload` holds `device_id`, `key`, `package`, `can_reply`, `message` (a hash of package, title and text) and
  `posted_at`: `device_accept` fires no trigger for a `message` another device already woke it for, posted within 2
  minutes of this one.
- `device_accept` stores `health` messages (samples in, `removed` ids out, `health_cleared_at` respected); of a
  `health_result` it stores nothing, and device-link hands the value to the waiting `/ask` only. A health event's
  `payload` is `kind`, `start` (when the run began) and `at` (the newest sample), never the value.
- Event source `report_ladder`: the event that tells high reports by voice, dedup key `report_ladder:<ids>:<max ladder_tries>`.
- Files: the device's offline queue `data/device/outbox.json` (taps and results with a `seq`, a random `queue` id and
  atomic writes; deleted up to the acknowledged `seq`) and `data/runtime/duck.json` (the audio sessions lowered by
  ducking and their levels, so a crash can restore them at the next start).
- Folder `data/runtime/ingest/` (plan 5): a Drive file downloaded for parsing lives here only while it is parsed; the
  `system` process deletes leftovers older than an hour every hour (`clark.documents.cache.prune_ingest`).
- Audit action `device.takeover` (written by device-link, target the adopted device id, details `{from}` the new id):
  a `hello` with no row whose platform and `hardware_hash` match an existing row adopts that row's id, so triggers,
  permissions and history keep pointing at the same device (the oldest if several).

## Audit triggers

Every trigger is `after` and calls `audit_write`; a failure inside one is a warning, never
an undone write. Details never hold content or secrets.

| Table | Event | Action | Target |
| --- | --- | --- | --- |
| `agents` | insert, update, delete | `agent.add`, `agent.edit`, `agent.rm` | `slug` |
| `credentials` | insert, update, delete | `cred.add`, `cred.edit`, `cred.rm` | `name` |
| `devices` | delete | `device.rm` | `id` |
| `memories`, `documents`, `entities` | delete | `memory.rm`, `document.rm`, `entity.rm` | `id` |
| `mem_clients` | insert, delete | `mem.grant`, `mem.revoke` | `client_id` |
| `agent_routes` | insert, delete | `route.add`, `route.rm` | `from->to` agent slugs |
| `settings` | update of `value` | `setting.set` | `key` (details: old and new value) |
| `triggers` | insert, delete; update of kind, agent, spec or enabled | `trigger.add`, `trigger.rm`, `trigger.edit` | `id` |
| `system_state` | update of `emergency_stop` | `estop.set`, `estop.clear` | none |
| `device_sessions` | insert; update that sets `ended_at` | `device.session.start`, `device.session.end` | `id` |
| `tool_calls` | update that finishes a call with an effect | `tool.call` | the tool |
| `approvals` | insert; update of `state` | `approval.request`, `approval.<state>` | `id` |
| `agent_groups` | insert, update, delete | `group.add`, `group.edit`, `group.rm` | `name` |
| `mcp_servers` | insert, update, delete | `mcp.add`, `mcp.edit`, `mcp.rm` | `name` |
| `mem_clients` | update of `rights` | `mem.client_rights` | `client_id` (details: old and new rights) |
| `ingest_sources` | insert, delete | `ingest.add`, `ingest.rm` | `location` |

Written by functions and code, not by a table trigger: `device.takeover` (device-link), `approval.voice_refused` (Core's `approval_decide` when it refuses: target the approval id, details `reason` and, when one was bound, the evidence `message` id), `event.retry` and `event.drop` (`event_retry`, `event_drop`;
target the event id), `task.cancel` (`task_cancel`; target the task id, details `reason` and `descendants`), `task.note` (`task_note`; target the task id, no details), `relation.add` and `relation.rm` (`memory_relation_add`, `memory_relation_rm`; target the relation id, details the subject, object and memory ids and the predicate), `entity.edit` (`entity_edit`; target the entity id, details the name, type and aliases before and after, no memory content), `memory.confirm` (`memory_confirm`; target the memory id, details `evidence`, the message id, no memory content), `entity.type` (target the entity id, details the type `before` and `after`) and `monitor.call` (a monitor call of an MCP tool without `readOnlyHint`; target
`mcp.<server>.<tool>`, details `{trigger}`).
Plan 5 adds: `mem.call` (the `memory` process's MCP server, one per external client call: target the client id, details `kind` tool, resource or
prompt, `name`, `outcome` ok, refused, limited or error; never content), `memory.resolve` (`memory_resolve`, also the
automatic resolve of a near-duplicate; target the pair id, details `kind`, `keep`, `other`), `memory.retry` (`memory_retry`,
`document_retry`; target the id or `all`, details the count), `ingest.rescan` (`ingest_rescan`; target the source id or
`all`), `device.open_link` (the device loop, one per `open_link`; target the session, details `host` only, never the
path or query) and `device.look` (`device_look`; target the device id, details the Agent slug, never the screen).

The settings `backup.at` and `backup.keep` are listed under `settings` above.

## Trigger specs and cursors

The Agents page (trigger.add) and the Agent tools validate `spec` (`core/src/clark/trigger/store.py`); an unknown field is refused. A
source writes only the cursor column, under that account's or trigger's lock.

| Kind | `spec` (default) | `cursor` |
|---|---|---|
| `gmail` | `account` (required), `label` (`INBOX`), `from` (optional list of sender addresses or `@domain`; absent: everyone) | `history_id` (history read up to; set when the trigger is first seen, so older mail never fires), `last_message_ms` (newest delivered `internalDate`, for the catch-up after a 404 on the history), `started_ms` (the trigger's start or re-enable; the catch-up delivers no mail older), `watch_renewed_at`, `watch_labels` (the labels the account's one watch was set with, so a changed set renews it) |
| `calendar` | `account` (required), `calendar` (`primary`), `before_minutes` (optional non-empty list of positive numbers: lead times), `on` (optional list of `created`, `changed`, `cancelled`: which changes fire; absent: all, `[]`: only the lead times) | `sync_token`, `synced_at`, the push channel: `channel_id`, `resource_id`, `token_sha256` (the channel token itself is never stored), `expires_at`, and `upcoming` (`[{id, start, summary}]`, only with `before_minutes`; an all-day event never fires) |
| `schedule` | exactly one of `cron` (5 fields) or `at` (ISO datetime; without an offset it is in `timezone`), and `timezone` (default: setting `schedules.default_timezone`) | cron: `last_slot` (starts at the row's `created_at`, so nothing fires for the past); `at`: `{"done": true}` once it has fired (it fires once even if already past at creation) |
| `webhook` | `auth`: `hmac` (default) or `token` | empty; the secret is only in keyring |
| `device` | `field` (required: any field of the `State` message in `shared/src/clark/protocol/contracts.py` except `last_input_at`, plus the derived `in_use`: the booleans `screen_on`, `locked`, `earphones`, `at_home`, `control`, `in_use`, the text `unlock`, `foreground_app`, `network`, the number `battery` and `place`), `device` (a device id, a UUID; default any device), `value` (a boolean for the boolean fields; `none`, `ready` or `paused` for `unlock`; `wifi`, `cellular`, `ethernet`, `bluetooth` or `none` for `network`; a package or process name for `foreground_app`, none = any change; a place name for `place`; default any change), `below` or `above` (battery only: exactly one, a percent 1 to 99; fires once when the level crosses it) and `on` (`enter` or `leave`, for `place` only, fires once on that transition; the place must exist in `notify.places`), and with `place` `between` (optional `["HH:MM", "HH:MM"]`, the end left out, over midnight when it is before the start) with its `timezone` | empty |
| `manual` | none | empty; Fire on the Agents page (trigger.fire) makes one event, every call a new one |
| `file_watch` | `folder` (required, inside the Agent's `permissions.paths`), `glob` (`*`; several patterns with a bar between them, as `*.jpg\|*.png`), `on` (optional list of `created`, `changed`, `removed`; absent: all) | `seen` (path to `[mtime, size]`; the first scan is the baseline), `gen` (per-path generation counter that keeps dedup keys stable on re-delivery and unique on a real repeat) |
| `monitor` | `server` (in the Agent's `permissions.mcp`), `tool` (not in `permissions.approval`), `args` (object), `every` (seconds, positive) | `sha256` of the last result, `called_at`; the first result after creating or enabling is the baseline |
| `health` | `kind` (`heart_rate`, `blood_oxygen`, `blood_pressure`, `steps`, `sleep`) with exactly one of `above` or `below` (positive; `steps`: `above` only) and, for `heart_rate`, `for_minutes` (at most 1440); `sleep` takes `value` (`asleep`, `awake`) instead. The Agent needs `permissions.health` | `enabled_at` (set when enabled again); a run that began before it, or before the trigger was made, does not fire (steps excepted) |

`file_watch` and `monitor` are checked at creation and again before each event. The executor of the receiving Agent
makes the monitor calls (it holds the MCP sessions). A folder that is gone gives one problem and no `removed` events;
the watch resumes against the stored `seen` when it returns.

`value` is typed by the field (see the table); anything else is refused. `in_use` is the D-J rule (screen on, unlocked,
input within `IN_USE_INPUT_SECONDS` plus one report interval, 180 s) computed by device-link from the device row, and it
is re-evaluated on a timer when input ages past the window with no new message (no timer runs with no device
connected); `last_input_at` itself is not a trigger field because a raw time has no useful equality. A `place` trigger
fires only on a real transition: a device with no stored place fires nothing on its first report, and a place removed
from `notify.places` leaves its triggers unable to fire. The Agent tool lists all the fields. A trigger
on `unlock` with `value` `ready` is how an Agent waits for a phone to become controllable.

`gmail` and `calendar` need `account` in setting `google.accounts` and in the receiving Agent's
`permissions.google_accounts`. The slots a schedule missed while Clark was not running become one event that lists
them all.

Enabling a trigger again starts it from now (D-AR): a `BEFORE UPDATE OF enabled`
trigger on `triggers` clears `problem` and resets `cursor` whenever `enabled` goes from false to true, by any path.
`gmail` and `webhook` get `{}` (gmail then starts at the account's current history); `calendar` loses `sync_token`
and `synced_at` and keeps its channel fields, so the next channel pass opens a new channel from the calendar as it
is now and stops the old one; `health` gets `enabled_at` = the enable time; a cron `schedule` gets `last_slot` = the enable time; an `at` whose time has passed
gets `{"done": true}`, one still ahead gets `{}`. Sources write the cursor compare-and-set (the update matches the
cursor they read), so a read in flight leaves a reset made meanwhile alone.

An edit (`trigger.edit`, `store.edit`) writes `spec` and `cursor` together. The cursor stays while the trigger reads the
same thing (another sender filter, interval or note); else the trigger starts from now, with `edited_at` in the cursor so
that it differs from an empty one. A `calendar` whose lead times change keeps its channel fields; one moved to another
calendar stops its channel, and a `gmail` moved to another account stops the old account's watch when no other trigger reads
it; `file_watch` keeps `gen`.

Removing an Agent (agent.rm, D-AS) first removes each of its triggers as trigger.rm does (webhook
secret out of keyring, Calendar channel stopped, the account's Gmail watch stopped when it was the last gmail
trigger), then deletes the row, then its process's `heartbeats` row (keyed by name, no foreign key), its log files
and, only when it used the default workspace `data/agents/<slug>`, that folder and Claude Code's session folder for
it (`clark.kernel.proc.remove_agent_files`).

## Keyring entry `google:<email>`

JSON `{refresh_token, scopes}` (hardening plan 3): `scopes` lists the scopes Google granted at sign-in, read by
`clark.kernel.google.granted_scopes`; an entry from before the field has none until its next token refresh, which
stores them. Opening the Connections page causes one; until it has ended, the page shows Allow beside each of Mail,
Calendar and Drive. Nothing else about the entry is in a table, a log or an audit row.

## Reading `problem`

The Agents page shows the problem in the line under the trigger, in red. A new problem text is also reported
once to the Agent's superior as an `error` message; the same text is not reported again, so a run of identical failures is one
report. The column holds one text. Each writer below sets its text only when the column is empty or already holds
one of its own texts (it then replaces it, which is a new report when the text changed), and clears only its own
texts. Two exceptions: the permission text replaces any other text, since nothing is delivered while it stands; and
the Gmail watch and history-read texts replace `Gmail notifications stopped`.

| Text starts with | Kinds | Writer: sets it when | Writer: clears it when |
|---|---|---|---|
| `No permission for <account>: Agent '<slug>' does not hold it` | gmail, calendar | `events.permitted` finds the account missing from the Agent's `permissions.google_accounts`, at the start of every watch or channel pass (every change to a trigger of the kind and the 30 s safety read) and before every event. Events found meanwhile are dropped, not stored | The same check finds the account listed again, so a restored permission clears within 30 s |
| `Gmail notifications are not read: connect the Pub/Sub account` | gmail | `gmail.pull` finds no Pub/Sub account (the Connections page); retried hourly | `gmail.pull` has an account and has opened the stream |
| `Gmail notifications stopped (<reason>)` | gmail | The Pub/Sub stream (or creating its subscription) failed; retried hourly. It is set on every gmail trigger, and the account-level watch and history-read texts below replace it, so an account's own failure always reaches Core | A notification for any account arrives (the subscription is shared; opening the stream alone proves nothing: it fails later). The clear only matches this exact text, so a text another writer stored meanwhile stays |
| `The Gmail watch for <account> failed (<reason>)` | gmail | `gmail.keep_watches` failed: the first call for a new trigger (`GET /profile`, which gives its starting history id) or `users.watch` | The next successful `keep_watches` pass for the account (every change to a gmail trigger and the 30 s safety read) |
| `Reading the Gmail history of <account> failed (<reason>)` | gmail | `gmail.read_account` (on a notification, hourly, and every 30 s after a failure) failed: the history read, the fallback search, a message read or storing an event. The notification is acknowledged at once and its read runs as its own task (a stuck account never holds a callback thread); the cursor has not moved | The next successful `read_account` for the account |
| `The Calendar channel for <account> (<calendar>) failed (<reason>)` | calendar | `calendar.keep_channels` could not open or renew the trigger's push channel | The next successful `keep_channels` pass for the trigger |
| `Syncing the Calendar of <account> (<calendar>) failed (<reason>)` | calendar | `calendar.sync_trigger` (on a push and hourly) failed; the push is answered 503, the sync token has not moved | The next successful `sync_trigger` for the trigger |

`<reason>` is Google's error reason or the exception type, never a token. Because only one text is kept, a second
source's failure while another source's text stands is not reported until that text clears.

## Functions

- Event retries (hardening plan 3):
  - `event_fail(p_task, p_run, p_error, p_release default true)` counts one failure of the event's task: releases it
    `open` with `retry_at = now() + least(30 * 2^attempts, 3600)` s (not released, `p_release` false: only counted; the
    stall sweep reopens it), and sets `state` `failing` from the second failure.
  - `event_retry(id)` sets `retry_at = now()` (audit `event.retry`); `event_drop(id)` closes the event's task as failed
    "Dropped by the owner" (audit `event.drop`), or records a failed task for an event with none. It refuses a task
    that is running and beating, waiting, or holding a pending or approved approval or an open subtask. A running
    task whose heartbeat is stale is dropped.
  - `event_backlogs(p_over)` returns the Agents with more than `p_over` events in state `new`, once per backlog.
  - `agent_wake` (recreated) also returns `held` (task ids waiting for `retry_at`) and `next_retry`.

- `task_close(p_id, p_state, p_result, p_run)`: closes a task as `done` or `failed` with
  its result, only for the run that holds it (else `task <id> lost its lease`).
- `tasks_claim(p_ids, p_run)`: a run takes `open` or `running` tasks (`state = running`, a heartbeat, `run_id`), all or none;
  false when one is closed. `task_beat(p_id, p_run)`: a heartbeat, false when the run no longer holds the task.
  `task_release(p_id, p_run)`: gives the task back (`open`); a stale run's release does nothing, and `run_id` stays so a
  device task's late end still lands.
- `task_claim_stalled(p_older_than)`: running tasks whose heartbeat is older than the interval go back to `open`
  with `restarts + 1`, returned to the caller (the supervisor's stall sweep). Rows locked by another sweep are
  skipped. `waiting` tasks are never swept.
- `task_finish(p_id, p_state, p_result, p_message, p_run)`: inserts the result message (`p_message`: `from_agent`, `to_agent`, `body`, `kind`, `thread_id`;
  checked by the messages guard) and closes the task, in one transaction. A refused message leaves the task open.
- `task_wait(p_id, p_run)`: moves a task to `waiting` and returns true only when it
  has a pending approval or a child that is not closed; false otherwise (the caller then goes on). `task_unwait(p_id)`:
  back to `open`, which wakes its Agent. `approval_decide(p_id, p_approve, p_via)`: decides a `pending` approval
  (refused for a closed task) and unwaits its task. `approval_take(p_id, p_run)`: moves
  `approved` to `executing` for the run that holds the task, once. Both `task_wait` and `approval_decide` lock the
  task row first.
- `trigger_cursor_store(p_id, p_old, p_new)`: sets a trigger's `cursor` only while it is still `p_old` (D-AR) and says
  whether it did. A function because a watched folder's cursor is too long for a URL's filter.
- `task_split(p_parent, p_agent, p_title, p_body)`: creates a child task for the
  parent's Agent or an Agent it reaches (`agent_reaches`; else `no route from <slug> to <slug>`), at most 12 levels deep
  (D-GH, else `a subtask may be at most 12 levels deep`). The trigger `task_child_closed`
  (it locks the parent row `for no key update`) calls `task_unwait` on
  the parent when its last child closes, by any close path.
- The Agent tree (D-GH): `agent_above(p_agent)` lists the stored
  parents above one, nearest first (Core only when it is one of them); `agent_superior(p_agent)` is the nearest of them that is on, else Core;
  `agent_reaches(p_from, p_to)` is true for a route, or a stored parent and child either way (a null `parent_id` does not make Core the parent). `errors_waiting(p_seconds)`
  returns the `error` messages older than that which no task has taken in, whoever they are for. `work_report(p_days)`
  returns the audit's material: per Agent, tasks done and failed, restarts, median duration, event tasks closed
  without a word (done, no subtask, and no `message_send`, `tell_manager` or (its old name) `tell_core` call of its own went through; Core: it sent
  no message while the task was open) and tokens, plus random samples of the silently closed (up to 10 per group) and the failed (up to 3
  per Agent). The tool of the same name takes 1 to 30 days.
- `task_cancel(p_id, p_reason)` (D-EP): closes the task and its open descendants as
  `failed` with `{"reason": "Cancelled by the owner: <reason>"}`, `run_id` cleared, and denies their pending approvals
  (`decided_via = 'cli'`); returns `{"cancelled": n}`. Refuses a closed or unknown task. The parent of the task wakes
  through `task_child_closed`; the scheduler ends the run that held a cancelled task. It locks the whole tree first, so a child that closed meanwhile
  keeps its result and a concurrent child close can abort the cancel with a deadlock error (`40P01`): the caller may
  retry. Refuses a blank reason. The same migration makes `task_split` lock its parent and refuse a closed one.
- `task_note(p_id, p_text)` (D-EP): adds the user item
  `{"text": "Note from the owner:\n<text>", "note": "owner"}` to the task's newest open session (a task that never ran
  gets its session now, from its Agent's model pair). A running task goes back to `open` with `run_id` null, so its
  run ends and the next one reads the note; an open one is touched, which wakes its Agent; a waiting one keeps
  waiting. Refuses a closed task (retry it) and a Core task (tell Core).
- `agent_define_core(p_id, p_row)` (D-EN): Core's only way to write an Agent. `p_id` null
  inserts a row with `created_by = 'core'`; otherwise it updates the given keys (`name`, `system_prompt`, `model`,
  `permissions`, `group_id`, `enabled`) of a row Core created, never Core's own. Given permissions must stay inside
  Core's: known keys only, `bash`/`web` no higher, memory level no higher (absent = `write`), `memory_sensitivity` no
  higher unless the memory level is `none` (absent = no limit, D-GC), `google_accounts`,
  `devices`, `credentials`, `mcp` subsets, each path equal to or under one of Core's `paths` (`path_under`), the
  `approval` list holding Core's own and, on an update, the old one; an inserted slug matches `^[a-z0-9][a-z0-9_-]*$`.
  `kernel/agents.py` checks the same before calling it.
- `path_under(p_path, p_root)` (D-EN): `p_path` is `p_root` or below it, compared as
  written: `/` read as `\`, case-folded, false for any `..` segment, a prefix only on a segment boundary.
- `agent_wake(p_agent)`: one wake as one call: the Agent's row, `emergency_stop`, the
  inbox (`agent_inbox`'s rows, whole) and its open and running tasks. Also `core_stop`
  (`system_state.core_stop_at`): a new value ends Core's running turn.
- `span_finish(p_id, p_unheard)`: joins a message's `message_spans` into its body, clears
  `streaming`, sets `unheard` when asked, deletes the spans.
- `segment_replace(p_session, p_summary, p_bundle, p_copy)` and `memory_bundle(p)`:
  see `session_segments` above. With `sensitivities`, the bundle names an entity only when a memory of those
  sensitivities names it, by a link or a relation, as the memory tools do. The insert trigger `transcript_item_segment` takes the session's advisory lock shared,
  `segment_replace` takes it exclusive.
- `db_now()`: the database's clock, for heartbeat ages measured on one clock.
- `history_prune()` (run daily by `system`): deletes finished `events` and the
  `voice_turns` of closed conversations after 30 days, and the `transcript_items`, `tool_calls` and `usage` of sessions
  ended more than 90 days ago (a transcript goes whole), and `key_usage` rows after 40 days; returns the counts as
  jsonb. `audit_log` is never pruned.
- `key_spent(p)`: for each `{key_id, span, since}` of the array `p`, `used` (the key's use since then) and `unpriced`
  (the models in it that had no price).
- `agent_inbox(agent)`: the Agent's unhandled work as `(kind, id, created_at)` rows, oldest
  first: messages to it and its events that no task references yet (`origin_message_id` / `origin_event_id`).
- `setting_set(p_key, p_value)`: sets an existing setting, storing a null `p_value` as the
  JSON null. PostgREST turns a JSON null in a table update into SQL NULL, which `settings.value` (NOT NULL) refuses;
  the Devices page's home clear calls it to store `null` in `notify.home`. A key no migration seeded raises
  `unknown setting <key>` (D-EQ).
- Memory:
  - `memory_write(p)`: one memory (`content`, `epistemic_status`, `writer`, `occurred_at`, `valid_from`, `valid_to`,
    `source`, `supersedes`) returns `{"id"}`; an exact duplicate of an active memory (same `content_hash` and the same
    three dates, under an advisory lock on the hash) returns `{"id": <old>, "merged": true}`. `supersedes` marks that
    memory `superseded` by this one; a `confirmed_fact` only when `writer` is `owner`, else `only the owner can
    supersede a confirmed fact`. With `document: {title, uri, chunks: [{seq, content}]}` it writes the document and
    one memory per chunk and returns `{"id": <document>, "memories": [...]}`.
    Since D-GC: `category` (absent = `uncategorized`), `sensitivity` (absent = `sensitive` for `health`
    and `finance`, else `normal`) and `origin` (`source_kind`, `source_ref`, `extraction_method`; the `memory` process
    fills it from the caller and its task, never the model). Content that starts with "Work rule:" by the owner or
    `agent:core`, not `external_info`, is category `rule`; `rule` by anyone else is refused. A duplicate gives the old
    memory its first category and only ever raises its sensitivity. A document's chunks are category `document`.
  - `memory_search(p)`: `query_text`, `query_embedding` (optional), `limit` (10), `after`, `before`,
    `include_superseded` (false), `statuses`, `writers` (a trailing colon is a prefix), `categories`, `source_kinds`,
    `sensitivities` (what the caller may see, set by the `memory` process; an empty list finds nothing), `documents` (include, exclude,
    only), `hops` (2; 0 = no PPR leg) and `mode` (all, any). Method N1+ppr of D-CI: vector, `simple` full text and
    trigram legs over memories and, without a time filter, document chunks; a personalized PageRank leg
    (`memory_ppr`) from the entities named in the query or near it by name vector and those of the top 10 fused
    rows, over the entities within `hops` relation steps (`memory_ppr(seeds, hops)`); each leg is its own query with its
    filters, reading its index (HNSW, GIN full text, GIN trigram), 50 candidates (never below `limit`); RRF k = 60, superseded and contested rows x 0.5. Rows are jsonb with `score` and
    `ranks` (`vector`, `fulltext`, `trigram`, `ppr`: the row's rank in each leg that found it). The reranker runs in
    the `memory` process (`clark.memory.server.tools`), not here.
    Vector leg ceiling: `hnsw.iterative_scan = relaxed_order`, `hnsw.ef_search = 1000`, `hnsw.max_scan_tuples` 20000
    (the default) bounds an iterative scan; near-identical vectors can leave graph nodes unreachable, so a selective
    filter over them may leave the vector leg short (the lexical legs still find them). The trigram leg sets
    `pg_trgm.word_similarity_threshold` to 0.3 (the `%>` operator reads it; its default is 0.6).
  - Claims and backoff: `memory_claim_embed(by, limit)` and
    `memory_claim_extract(by, limit)` claim a page of rows (a claim is a column, so it outlives one transaction; one
    older than 10 minutes is free; no embedding is returned), `memory_embedded(id, embedding)`, `memory_failed(id,
    problem)` (one more try, the next one `30 * 2^(tries-1)` s away, at most an hour), `memory_next_retry()` (when the
    process must look again though nothing changes) and `memory_retry(id)` (null = every row; ends the wait, audit
    `memory.retry`). A trigger clears the claim, wait and problem when a row's embedding or extraction is written.
  - Documents: `document_claim_extract(by, limit)` (documents whose chunks are all
    embedded, due and unclaimed), `document_apply_extraction(p)` (description and episodes become `external_info`
    memories derived from the document, with their entities, relations and links; a rerun replaces them),
    `document_failed(id, problem)` and `document_retry(id)`. `memory_write` inserts a document's chunks already
    extracted.
  - `memory_resolve(p_id, p_keep, p_note, p_writer)`: settles an open
    `conflict` or `duplicate` pair; the kept memory is `active` (`contested` while another open conflict still names it),
    the other is `superseded` by it, the note goes to `contradictions.resolution`; a non-owner cannot supersede what the
    owner wrote. `memory_near_duplicate(p_id, p_cosine)` records a `duplicate` pair with the nearest active memory of
    the same status and overlapping validity at or above the cosine, unless both have an `occurred_at` and they differ,
    and supersedes the older when both have one writer and the same `occurred_at` (or none); with one date unknown the
    pair stays open for the owner; chunks and derived memories are never checked.
    `memory_bundle`'s contradictions are the open `conflict` and `stale` items with `kind`, `a_id` and `b_id` (`b_id` and
    `b` null for `stale`). `p.sensitivities` limits every part of the bundle; a pair with a
    hidden side is left out whole (D-GC).
    `memory_resolve` keeps the memory of a `stale` item and supersedes nothing.
  - `memory_relation_add(p)` and `memory_relation_rm(p_id)` (D-ER): a relation added by
    hand. Subject and object are found by `type` and name or alias (case-insensitive, not merged away) or created (with
    the name vector the caller sends). Without `memory_id` it writes the short memory "subject predicate object"
    (`p.writer`, `p.epistemic_status`) with its extraction finished and its embedding pending; with `memory_id` that
    memory's extraction must have finished. An identical relation (same ends, predicate and validity) is returned, not
    added again. With `p.sensitivities` (the memories the caller may see), an end that only
    other memories name is refused, unnamed, and an identical relation in another memory is not found: the caller's own
    is added beside it.
    `memory_relation_rm` deletes one relation (its memory stays). Audit `relation.add`, `relation.rm`
    (target the relation id, details the subject, object and memory ids and the predicate).
  - `entity_edit(p)` (D-ER): `name`, `type`, `add_aliases`, `remove_aliases` of an
    entity not merged away. A rename moves the old name into `aliases` and stores `p.embedding` (the new name's
    vector; null when absent); a name or alias that another unmerged entity of the resulting type has
    (case-insensitive) is refused with "merge instead". Audit `entity.edit` (target the id, details `before` and
    `after`: name, type, aliases).
  - `memory_confirm(p_id, p_message_id)` (D-ER): an active or contested fact becomes
    `confirmed_fact`, then `memory_recheck` (a contested `memory_b` becomes active). `p_message_id` must be an owner's
    message (`from_agent is null`); null comes only from the owner's own Confirm on the
    Memory page. Audit `memory.confirm` (target the memory id,
    details `evidence`, the message id).
  - `memory_flag_stale(p_uri, p_reason)` (D-ES): one open `stale` item for each active or
    contested fact whose `memory_content.source->>'uri'` is `p_uri` and that is not derived from a document (an open
    one takes the newer reason); it changes no status. Called by `document_store` when a stored document's digest
    changes (`source changed: <title>`) and by `memory_delete` when it deletes a `documents` row (`source removed:
    <title>`); `ingest_move` rewrites those `source` uris to the new one. `memory_apply_extraction` keeps a stale item
    when it replaces the memory's open pairs. Index `memory_content_source_uri_idx` on `source->>'uri'`.
  - `ingest_source_rm(id)`: locks the source and its file rows, deletes
    their documents (`memory_delete` restores what the chunks superseded), then the source. `ingest_rescan(id)` clears
    the stored version of the files with a problem and wakes the process (audit `ingest.rescan`).
  - `device_hold(device, seconds)` (rpc): sets `devices.owner_since` to now and `owner_until` to `seconds` later,
    whatever the device reported (the side key's own screen-off may arrive first); false when there is no such device.
    Called with an Agent's process role it never makes `owner_until` earlier.
  - `memory_context(p_id)`: what the extractor sees beside a memory: its five nearest
    active memories by vector (itself left out; none before it is embedded) and the candidate entities found as
    `memory_search`'s entity leg finds them, with the memory's content as the query. Null when the memory is gone.
  - `memory_apply_extraction(p)`: the extractor's entities (`ref`: an entity id or
    `new:<n>`), relations and judgments for one memory in one transaction, replacing its earlier links, relations
    and open pairs (entities left unused by a rerun are deleted); sets `extracted_at`. `category` fills an
    `uncategorized` memory (never `rule` or `document`) and may raise its sensitivity (D-GC). `duplicate` records a pair;
    `supersedes` marks the other memory superseded (a `confirmed_fact` only by an owner's memory, else it is a
    conflict); `contradicts` records a `conflict` and marks this memory `contested`, and the other too unless it is a
    `confirmed_fact`. A judgment naming the memory itself is refused. On a rerun a pair the owner resolved is kept
    and not made again, and the memories the earlier run marked contested (this one and the other side of its open
    conflicts) get the status the open conflicts left give them. Two limits for a later re-extract or resolve
    feature: a supersession made by an earlier extraction is not undone on a rerun (nothing tells it apart from a
    `memory_write` supersedes; record extraction supersessions first), and resolving a pair does not itself change
    the status of its memories.
  - Read by the `memory` process's MCP server through plain table reads (no function): `memory_get`, `memory_conflicts` (open
    `contradictions`, oldest first), `entity_get`, `entity_list`, `document_get`.
  - `memory_delete(p_id)`: deletes a memory, or a document with its chunks; a
    document whose last chunk goes is deleted too. A memory a deleted one superseded comes back `contested` when an
    open conflict with a surviving memory marks it (a `confirmed_fact` only as `memory_a`), else `active`. It
    reads and writes the physical tables (`memory_facts`, `document_chunks`,
    `memory_content`, `documents`), not the `memories` view: through the view, removing an ingest source of 150
    documents took 6.6 s and reached PostgREST's 8 s `statement_timeout`.
  - Every memory function writes the physical tables. A memory's open job is its
    unfinished `memory_processing` row: `embed` until it has an embedding, then (a fact only) `extract`; a claim, a
    problem and a retry live on that row, and the view shows them as `claimed_by`, `extract_problem` and so on.
    Helpers: `memory_fact_add` (a fact with its two jobs), `memory_supersede`, `memory_recheck` (active or
    contested from open conflicts) and `memory_restore` (what a deleted memory superseded). `memory_embedded`,
    `memory_failed`, `memory_apply_extraction` and `document_apply_extraction` check the caller's claim themselves;
    the unfenced definer helpers behind them are gone. `memory_apply_extraction` needs the claim of the `extract` job.
  - `entity_merge(p_from, p_into)`: moves relations, links and names of `p_from` to `p_into`; relations between the
    two are dropped.

All functions are executable by the service role only, but for those granted to a process role, and run with
`search_path = public, pg_temp`. A new
function gets the grant by default: role `postgres` (which runs the migrations) has default privileges that grant
execute on new functions to `service_role` only, and execute was revoked from `public`, `anon` and `authenticated`
on every existing function, trigger functions included (a trigger runs without the caller's execute privilege). A
new migration's function needs no revoke or grant line. The baseline (`010000`, D-HR) sets these default
privileges before it makes the first function.

## Realtime

Published: `message_content`, `message_delivery`, `message_spans`, `events`, `triggers`, `tasks`, `system_state`,
`agents`, `settings`, `devices`, `notify_state`, `memory_content`, `memory_processing`, `conversations`, `calls`,
`talk_requests`, `approvals`, `ingest_sources`, `documents`, `api_keys`, `device_sessions`, `mcp_servers`,
`key_budgets`, `key_windows`, `tool_calls`. Realtime
is only a wake-up signal; every
consumer catches up by query (usually through the views).
