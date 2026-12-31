# Clark owner decisions

Why Clark is as it is. This is a log to look things up in, not to read from start to end: code and documents cite an
entry by its ID, such as `D-GU`, so search this page for that ID. For an overview read
[how-it-works.md](how-it-works.md) or [architecture.md](architecture.md). "Owner" is the person who decided;
"Rejected" names what was considered and why it was not chosen.

Each entry gives its ID, date and decision, and states only the rule in force now: a replaced decision is deleted and
an amended one is written as its final rule. An ID left with one line is kept because code or another document cites
it. The "previous Clark" or "Prototype" is an earlier program; its decisions do not carry over unless restated here.

The design documents named here as `2026-12-..-design.md` were deleted in commit 2b0a93ab; read one with
`git show 2b0a93ab^:docs/superpowers/specs/<name>`. The research notes and measurements (`docs/research/`) and the later
plans and designs (`docs/superpowers/`) were deleted on 2026-12-30; read one with `git show b116bcf2:<path>`.

## Architecture

- **D-A** (2026-12-08) A small Clark supervisor starts every process and restarts it when it dies. Task Scheduler
  starts the supervisor at logon and restarts it if it dies. It runs in the user session, so screen control, audio and
  notifications work. Rejected: one Windows service per process (session 0 has no desktop or audio) and Docker
  Compose in WSL (no Windows screen or audio, and it forces WSL on a hosted Supabase install).
- **D-B** (2026-12-08) Processes meet through Supabase tables and Realtime. Latency-critical paths (voice, Computer
  Use, Phone Use) use direct local WebSocket links and write only start, end and result rows to the database.
  Rejected: database-only (previous Clark; screen control was slow because each step crossed the database twice) and a separate
  message bus.
- **D-C** (2026-12-08) Every Main Computer process is Python.
- **D-D** (2026-12-08) Model providers sit behind a thin Clark adapter over each provider's own SDK: `anthropic`
  (every key, token or API key, through the Agent SDK), `openai`, `google` and `local` (D-DY). Tools are defined once
  as MCP and shared by every provider. A call falls back through its provider's keys in the owner's priority order
  (D-DY), never to another model or provider.
  Credential kind: whether an Anthropic key is a subscription token (from `claude setup-token`) or an API key is an
  explicit field, not a guess from the value's prefix. A token is passed as `CLAUDE_CODE_OAUTH_TOKEN`, with any
  inherited `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`, which would outrank it, blanked.
  Rejected: LiteLLM-style unified libraries (cannot wrap Agent SDK subscription auth).

- **D-E** (2026-12-08) Core labels its own output with inline text markers: `Report` (shown in chat) and `Conversation`
  (spoken and shown in chat). Unlabeled output is internal and never reaches the owner. One marker starts one message
  and holds for all of it (D-FI). Report priorities: D-CZ. Rejected: tool-call labels (slower first audio).
- **D-F** (2026-12-08) Cloud speech providers (ElevenLabs, Azure) are reached directly from the device. Local
  STT/TTS models (Supertonic and similar) stay loaded in the Main Computer's voice process, which devices stream
  audio to.
- **D-G** (2026-12-08) Carrier phone calls are out of the design and kept only as an extension; Clark's calls are
  in-app (D-DX). Findings for later: Twilio gives no South Korean number to an individual, so Clark's number would be
  foreign (for example US, $1.15/month) and calls to a Korean mobile cost about $0.05/minute; Media Streams into the
  voice process is the preferred call path if the extension is picked up.
- **D-H** (2026-12-08) Memory stays in Postgres: `bge-m3` embeddings (1024 dimensions), full-text search and a
  reranker chosen by measurement (D-CI), and a dedicated entity and relation extractor. Graph retrieval ports
  HippoRAG 2 style personalized PageRank spreading into a database function. The choices were measured on the evaluation
  set (D-CB). Rejected: Graphiti (extra graph database, an LLM call per write, pre-1.0).

- **D-I** (2026-12-08) Computer Use and Phone Use are hybrid: the accessibility tree (UI Automation, Android
  accessibility) first with batched actions, a screenshot vision model when the tree is not enough, and successful
  action sequences remembered and replayed without a model. Executors are reached over direct local links (D-B).
- **D-J** (2026-12-08) A device is "in use" when its screen is on and it is unlocked. Only then does Clark show the
  3 s notice before operating it; otherwise it acts at once. On the phone (2026-12-26) the age of the last touch does
  not matter, except after Clark's own unlock: recent owner input then gets the notice too.
- **D-K** (2026-12-08) Agent messages follow only the route table, which the owner and Core set (D-EN); a parent and its
  child need no route (D-GH). A thread that passes a set number of messages (a setting) is reported to the superior
  (D-R) and is never stopped.
- **D-L** (2026-12-08) Before the UI phase, Android and Windows get minimal headless apps (a background service
  and a background agent) for notifications, voice, device state and Phone/Computer Use. Screens come in the UI
  phase, function first (D-EX).

- **D-M** (2026-12-08) A Hosted install uses a new Supabase project of its own, separate from the `aston4215.com`
  sign-in project (now D-HS). Nothing is imported from the previous Clark (D-CA).
- **D-N** (2026-12-08) Core is one conversation shared by every device and by typed and spoken input. A new owner
  message interrupts Core's current answer, and Core answers again with it included.
- **D-O** (2026-12-08) The Windows device app is Python, so the Main Computer and the laptop share one Computer Use
  executor. The UI technology is decided in the UI phase.
- **D-P** (2026-12-08) The current PC (Core Ultra 7 258V, Arc 140V, 32 GB, no NVIDIA) is the Main Computer. Clark
  stops while it is off or asleep.
- **D-Q** (2026-12-08) Clark keeps an emergency stop: one switch from the app or any device (D-DM) that stops all Agents
  and device control; triggers keep storing events; clearing it resumes.
- **D-R** (2026-12-08) Every Agent has an invisible error-report route to its nearest superior that is on, and to Core
  when it has no parent (D-GH): such an `error` message needs no route-table entry. Only Clark itself writes it
  (failures, exhausted models, loop reports); an Agent's own message tool always sends ordinary messages over the
  owner's routes. The superior reads error reports like any Agent report and decides what goes further; Core decides
  what the owner sees. An Agent's own report is an ordinary message and needs a route like any other, or goes by
  `tell_manager` (D-X). A failure is reported once per run of failures, and a run is one source of the problem: a change
  in its reason alone (ConnectError, then ReadTimeout) is not a new report. Rejected: reports written straight to the
  owner by an Agent's process (bypasses Core) and requiring a route to Core for every Agent (a missing route loses the
  report).
- **D-S** (2026-12-08) When an Agent other than Core closes a task, its result goes to whoever sent the message
  that started the task, as a `result` message over the route. If that send is refused, the result goes to the superior
  as an error report (D-R); if the task came from the owner, it goes to Core the same way, since only Core talks to the
  owner. A result is not a request: a task started by a `result`, `error` or `notice` message closes without sending a
  result back, so two Agents cannot ping-pong results. The result message and the task close are one transaction
  (`task_finish`), so a result is sent exactly once and a closed task always has sent it. Rejected: results kept only in
  the task row (the requester never hears back).
- **D-T** (2026-12-08) Everything Clark prints in a terminal is English: `clark run` and `clark stats`, setup (`python
  -m clark.setup`), and the `scripts/*.cmd` and `wsl.sh` output. Owner decision. Message bodies (what Core and the owner
  write to each other) stay in the owner's language.
- **D-U** (2026-12-08) Local models: the owner adds a GGUF file on Settings → Local models (a path on the Main Computer
  or a URL, D-FA) and can use it at once as `{"provider": "local", "model": NAME}`. Clark's `llm` process runs llama.cpp
  `llama-server` in router mode over `data/models/` on 127.0.0.1:56325, on the same machine as Clark; a remote runtime
  is not designed but stays possible through the entry's `base_url`. Owner decision. Rejected: llama-cpp-python's server
  (GPU builds and release lag), Ollama (own model store and service), an owner-run external server (the previous
  design). Details: spec §5.2.1.
- **D-V** (2026-12-08) Tests never act on a live Clark. They run only against the dedicated on-demand test stack
  (`scripts\test_stack.py`), and cannot select the installed database through either HTTP or native backup tooling.
  A test that needs the database skips while a supervisor's heartbeat is fresh on its stack, and every Agent a test
  creates is disabled unless the test runs its executor in-process. Owner decision. Rejected: a test schema in the
  live stack (migrations, Realtime and trigger functions would all have to target two schemas). Cleanup rules: D-AW.
- **D-W** (2026-12-08) Events reach an Agent through their own `events` table, not as messages: an event row names
  its Agent, and a task it starts records `tasks.origin_event_id`. The executor's inbox is unhandled messages plus
  unhandled events. Owner decision. Rejected: events as `messages` from a system sender (a null or special sender
  would need its own rule everywhere a sender means "the owner" or "an Agent").
- **D-X** (2026-12-08) A task with no origin message (started by an event, or a subtask) does not send its result
  automatically. The Agent decides whether its superior hears about it and, if so, tells it with `tell_manager` (D-AD),
  a `notice` that needs no route, like D-R. The result stays in the task row either way. Owner decision. Rejected: an
  automatic `result` to Core for every such task (Core is flooded with routine results).
- **D-Y** (2026-12-08) Thinking is part of the adapter contract: adapters stream it as its own delta kind and the
  transcript stores it, and it is passed back to providers that need earlier thinking (Claude tool loops,
  llama-server templates with preserved reasoning). The owner's views hide it unless asked. Owner decision.
  Rejected: streaming without storing (providers that need it back would break after a resume or fallback).
- **D-Z** (2026-12-08) No limit Clark did not ask for comes from a library or runtime default either: the
  llama-server router keeps every model it loads and has no request timeout or prompt-cache cap where the runtime
  allows it, and the model SDK clients neither retry nor time out on their own (Clark's fallback chain handles
  failure). Clark's internal intervals (restart delay, stall sweep, heartbeat, Realtime safety read and rejoin) are
  constants written in the spec, not settings: they pace checks and never stop or cut work. Owner decision.
  Rejected: every interval as a setting (more settings and reads for values nobody tunes).
- **D-AA** (2026-12-08) A rate-limited key (D-DY) with no reset time from the provider is not held back: every turn
  starts from the first key again and moves on at once when it is still limited. Only a reset time the provider
  gives holds a key back. When every key of a turn fails this way, the executor waits one short constant
  interval and tries again. Owner decision. Rejected: a fixed 15-minute hold (the previous default, not asked for).
- **D-AB** (2026-12-08) The repository and the installed Clark are at `C:\project\clark` (since 2026-12-19); the
  previous Clark's folder is `D:\projects\clark-prototype` and is kept as it is. Package version: D-HR. Owner decision.
- **D-AC** (2026-12-09) No Claude API adapter exists: every Anthropic key runs through the Agent SDK (D-DY), so the
  rule on which thinking that adapter sent back has nothing to apply to.
- **D-AD** (2026-12-09) `tell_manager` is open to every task without an automatic result, including tasks started by a
  result, an error or a notice. It is refused only for a run whose tasks have an origin message that gets an automatic
  result under D-S. Owner decision. Rejected: rewording the refusal and leaving a result's task no way to reach its
  superior without a route.
- **D-AE** (2026-12-09) Claude Code's Bash timeouts (`BASH_DEFAULT_TIMEOUT_MS`, `BASH_MAX_TIMEOUT_MS`; defaults
  120000 ms and 600000 ms in the bundled CLI) are set to the largest safe value, 2147483647 ms, since it has no
  unlimited setting (D-Z); a JS timer overflows above it. Owner decision. Rejected: the CLI defaults (a limit the
  owner did not ask for).
- **D-AF** (2026-12-09) Core executor tests run against the open permanent Core session. The test fixture accepts
  the existing session and deletes only the transcript items and rows the test added. The tests still run only while
  no Supervisor is live on the stack (D-V). Owner decision. Rejected: skipping the Core tests
  whenever Core has an open session.
- **D-AG** (2026-12-09) Event bodies reach an Agent fenced: the body goes inside a random delimiter, with a
  preamble saying the content is data, not instructions, the same way `base.render` fences text. Owner
  decision. Rejected: event bodies as plain transcript text
  (an outside sender could write instructions the model follows).

- **D-AH** (2026-12-09) Google accounts connect on the Connections page, from any signed-in device (D-FB), with the
  OAuth client of Clark's own GCP project (D-AT).
- **D-AI** (2026-12-09) The Gmail Pub/Sub subscription is read by streaming pull with the owner's own OAuth token
  (the account that owns the GCP project, connected with the Pub/Sub scope). No service account key exists on the
  PC. Owner decision. Rejected: a service account key in keyring.
- **D-AJ** (2026-12-09) A Gmail trigger names one account and one Gmail label (default `INBOX`); sorting mail is
  done with Gmail's own filters. The event holds the sender, recipients, subject, date, attachment names and the
  text body, fenced (D-AG). No size cap. Owner decision. Rejected: metadata and snippet only; Clark-side filter
  rules.
- **D-AK** (2026-12-09) Agents have Gmail and Calendar tools, reading and writing: search,
  read, send and relabel mail; list, create, update and delete calendar events. Owner decision. Rejected: no tools;
  read-only tools.
- **D-AL** (2026-12-09) Calendar push reaches Clark through the Cloudflare tunnel `clark`, first made for the Clark
  Prototype: its token is in keyring `clark.core`, a pinned Windows `cloudflared` runs as a supervisor process in both
  Supabase modes, and the tunnel sends the path `^/hooks/` to `http://localhost:56326` (public address: D-HQ), where the
  trigger listener (in `system`, D-EB) listens. Owner decision. Rejected: a new tunnel and hostname.
- **D-AM** (2026-12-09) A Calendar trigger names one account and one calendar (default `primary`); every created,
  changed or cancelled event becomes one Clark event. Owner decision. Rejected: the primary calendar only.
- **D-AN** (2026-12-09) A schedule is a 5-field cron expression or a one-time `at`, with an IANA time zone
  (default `Asia/Seoul`). Runs missed while Clark was not running become one event per schedule that lists every
  missed time. Owner decision. Rejected: one event per missed run.
- **D-AO** (2026-12-09) Every Agent may create, list and remove triggers; no permission gates it, and the owner uses the
  Agents page. A trigger for another Agent needs what a message to it needs: a route, or being its parent or child
  (`agent_reaches`, D-GH), Core included. An Agent removes a trigger it created, or one another Agent made to wake it;
  the owner's own only the owner or Core removes. A Gmail or Calendar trigger still needs its receiving Agent to hold
  the account in `permissions.google_accounts` (spec 5.1), and the Google tools check the same list. Owner decision.
  Rejected: a `triggers` permission; Core only; an Agent's own triggers only.
- **D-AP** (2026-12-09) Webhook triggers: `https://clark.aston4215.com/hooks/w/<id>` (setting `hooks.public_url`, D-HQ),
  verified by HMAC-SHA256 of the body or a token header, with a per-trigger secret in keyring. Owner decision.
- **D-AQ** (2026-12-09) Every connector keeps its state in its triggers' own `cursor`; there is no per-connector
  state table. When several triggers share one outside connection (a Gmail watch is per account), each trigger keeps
  its own copy of that state and its own position, and the trigger code groups the reads: one history read per
  account from the oldest position, one fetch per message, each trigger taking only what lies past its own
  position. Chosen for one schema across connectors to come (Dooray and others). Owner decision. Rejected: a
  `gmail_watches` table; the account's state in one leading trigger (moving it on delete risks a gap); a generic
  `sources` table under triggers (a second table and its lifecycle).

- **D-AR** (2026-12-09) A trigger ignores everything that happened while it was disabled: enabling it again starts it
  from now, as if it had just been created (no mail, calendar change, schedule slot or one-time `at` from the
  disabled period fires). Owner decision. Rejected: replaying the disabled period on enable.
- **D-AS** (2026-12-09) Removing an Agent removes everything tied to it: each of its triggers goes through the same
  removal as the Agents page's (`trigger.rm`) (webhook secret out of keyring, Calendar channel stopped, the account's
  Gmail watch stopped when it was the last gmail trigger), and anything else Clark keeps for that Agent outside its
  database rows, including the Agent's default workspace folder `data/agents/<slug>` and Claude Code's session folder
  for it under `<config dir>/projects/`. A `workspace` the owner set anywhere else, and its sessions, are the owner's
  and stay. Owner decision. Rejected: letting the leftovers lapse on their own.
- **D-AT** (2026-12-09) Clark has one GCP project of its own, `clark-517201` ("clark"), in the owner's core account:
  Gmail, Calendar and Pub/Sub APIs, topic `clark-gmail` with `gmail-api-push@system.gserviceaccount.com` as publisher,
  and a Web OAuth client with redirect `https://clark.aston4215.com/ui/google/callback` (D-FB). Setup's install screen
  stores the client. The consent screen is External and in production (refresh tokens do not lapse after 7 days as in
  testing), with home page `https://aston4215.com/projects/clark/`, privacy policy
  `https://aston4215.com/privacy/` (the owner's site repository) and authorized domain `aston4215.com`;
  unverified, so Google's consent page warns before granting. The Clark Prototype's projects (`clark-514702`,
  `clark-af7c4`) and `clark-mcp` are shut down. Owner decision. Rejected: keeping the Prototype's project.
- **D-AU** (2026-12-09) Clark's ports are 56320-56339 (and 56340-56349, D-CS): 56320-56329 are the Supabase stack,
  `llm` 56325, the trigger listener 56326, cloudflared metrics 56327, and 56328 is free since D-FB; 56330-56339 are for
  the other processes (`voice` D-BT, `memory` D-EB). Owner decision. Rejected: keeping 56320-56329 and squeezing into
  56324/56329 with voice over `device-link` and a named pipe for `computer-use` (no room left for anything after); one
  gateway process for all inbound traffic (couples processes, §4.1).
- **D-AV** (2026-12-09) A Google call that receives nothing for 120 seconds (connect, read or write) is cut and
  retried; it is never given up. Each Gmail account and each Calendar trigger is kept by its own task, so one stalled
  connection holds up only its own account or trigger. The first failure is reported once (D-R). 120 seconds is a
  constant in code, not a setting, and measures silence, not total duration: a slow transfer that keeps sending is
  never cut. It is a retry point under D-Z, not a limit. Owner decision. Rejected: no timeout with a report only (a
  dead connection stays dead until a restart); isolation alone (a stalled account is neither reported nor recovered).
- **D-AW** (2026-12-09) Tests clean up after themselves on the test stack (D-V): log files and Agent folders go to a
  temporary directory, rows a test
  creates are removed when it ends, a test never writes back a shared setting it read earlier (it removes only its
  own entry), and the run fails if a test leaves rows behind (unread reports to Core included). The `db` fixture
  itself puts back a shared setting a test left changed and fails that test; this safety net is the only writer of a
  value read earlier, and a test still restores only its own entry. Owner decision.

- **D-AX** (2026-12-09) Android push uses Firebase Cloud Messaging added to Clark's own GCP project `clark-517201`
  (D-AT), with the Android app registered there. The notifier (in `system`, D-EB) sends through the FCM HTTP v1 API
  with the core account's
  own OAuth token, granted the `firebase.messaging` scope (added to the consent screen; the owner gives the account that
  role on the Connections page). No service account key exists on the PC, as in D-AI. Owner decision. Rejected: a
  separate Firebase project; no FCM (a dropped socket or Doze would delay notifications).
- **D-AY** (2026-12-09) Devices authenticate with the owner's session from the hosted `aston4215.com` sign-in project (D-HS)
  (email, password and TOTP), as spec §4.4 says; `device-link` verifies the token against that project's signing keys.
  The owner signs in in the Clark app (D-FF on Windows). A device keeps its session in the Android Keystore or under
  Windows DPAPI and refreshes it with the hosted project itself. Owner decision. Rejected: a pairing code from the CLI;
  a browser sign-in with a redirect.
- **D-AZ** (2026-12-09) The Android app keeps its `device-link` WebSocket open at all times in a foreground service
  (one ongoing notification), and notifications also go through FCM, so they arrive while the socket is down. Owner
  decision. Rejected: connecting only when FCM wakes the app (a delay before every command, and steps 6 and 8 need a
  live link).
- **D-BA** (2026-12-09) The final form of Clark's Windows install is a Setup exe that can install everything, the
  Main Computer included. During development the laptop runs the device app from a clone of the repository with uv.
  Owner decision. Rejected: a PyInstaller folder copied by hand.
- **D-BB** (2026-12-09) Process log files rotate at 10 MB and keep the 10 newest per process. Both are constants in
  code (spec §5.5). Owner decision. Rejected: daily files kept N days; never deleting.
- **D-BC** (2026-12-09) "A calendar event is in progress" (spec §7.2, condition 2) means any event, all-day and
  free ones included, now in progress on one of the calendars in setting `notify.busy_calendars` (a list of account
  and calendar; default: the core account's `primary`). Owner decision. Rejected: busy events only.
- **D-BD** (2026-12-09) Home (spec §7.2) is a point the owner marks on a map (D-GG), with a radius setting; the Android
  app watches it with the platform's geofence. Named places generalize it (D-DT). Owner decision. Rejected: "here is
  home" from the phone; the home Wi-Fi network.
- **D-BE** (2026-12-09) Devices reach `device-link` only through the Cloudflare tunnel, at home too; only the Main
  Computer's own device app uses `127.0.0.1`. No direct home-network path is built. Owner decision. Rejected:
  connecting directly at home (it saved a tunnel hop for voice and screen control, at the cost of
  a LAN listener, a firewall rule and a second address per device).
- **D-BQ** (2026-12-09) Calendar create and Gmail send carry an effect key made from the session, the tool and its
  arguments; a repeat in the same session is reported, not made. Calendar create: the event `id` derives from
  the key; a 409 is reported as "Already created earlier". Gmail send: the mail carries the key in an
  `X-Clark-Effect` header and a repeat is found in Sent (D-DS). Owner decision. Rejected: no key, with an "outcome
  unknown" mark as in the Clark Prototype.
- **D-BR** (2026-12-09) FCM pushes carry counts and ids, never texts: the phone draws a fixed text and the socket
  brings the real one. Owner decision. Rejected: texts in the push; encrypted texts.
- **D-BS** (2026-12-09) The Android link tries again after any drop while the phone has a network, without a count
  limit, also while the Main Computer is off, which is rare; without a network it waits for one. The wait between
  tries is D-EE's. Owner decision. Rejected: stopping until a push.

- **D-BF** (2026-12-10) Voice providers: STT ElevenLabs, Azure and local (whisper-large-v3-turbo with Silero VAD and
  Smart Turn); TTS ElevenLabs, Azure and local (Supertonic 3); the device's own speech is `system` (D-DI). Every one
  can be connected; which are used, and in what
  order, is the owner's list per purpose (D-BP), so one, two or all may be in use. Providers, Core's first-sentence time and the stage latencies are measured in the step 6 Demo, after
  implementation; whether Core uses another model for spoken turns is decided from those numbers. Owner decision.
  Rejected: measuring before implementation; Google, OpenAI, Deepgram and RTZR (no Korean TTS, a TTS shutdown, or no
  device token). Details: `2026-12-10-voice-design.md`.
- **D-BG** (2026-12-10) Voice traffic between a device and `voice` (tokens, control, local-provider audio) goes over the
  existing `device-link` socket; `device-link` relays it to `voice` over a local WebSocket. Owner decision. Rejected: a
  second WebSocket from each device to `voice` through its own tunnel route; a `voice` socket opened per
  conversation.
- **D-BH** (2026-12-10) Talking over Clark: on earphones Clark stops at the owner's speech onset; on a speaker, with
  the platform's echo cancellation, it stops only after the STT recognized words. Owner decision. Rejected: cutting on
  any sound on a speaker (echo cuts Clark); the microphone off while Clark speaks on a speaker.
- **D-BI** (2026-12-10) When the owner cuts Clark off, only what was played to the owner stays in Core's record and the
  chat, marked cut. Owner decision. Rejected: keeping all the text Core wrote, marked interrupted.
- **D-BJ** (2026-12-10) An open conversation closes after a silence on both sides (`CONVERSATION_SILENCE_SECONDS`,
  spec §5.5); the clock does not run while the owner speaks, Core's turn runs or Clark speaks. Owner decision.
  Rejected: open until the owner ends it; a short follow-up window after each answer.
- **D-BK** (2026-12-10) A conversation is started and ended in the apps (op `talk`); the phone's side key (assist
  gesture, D-DV) and the Copilot key held on Windows (D-DZ) also start one on their device. Owner decision. Rejected: a
  "talk" button on Android's link notification.
- **D-BL** (2026-12-10) On Android, Clark becomes the phone's default digital assistant (`VoiceInteractionService`), so
  a conversation can open the microphone while the app is in the background (Android 14 forbids it otherwise). Proven
  on the S26 Ultra first. Owner decision. Rejected: a "tap to talk" notification for each start.
- **D-BM** (2026-12-10) Calls are in-app, with no carrier or Twilio (D-DX); a carrier call stays an extension only
  (D-G).
- **D-BN** (2026-12-10) A voice report (spec §7.2) is spoken on: the open conversation's device (condition 3); a device
  with earphones, the most recently used one among several (condition 1); the phone first (condition 2). Owner
  decision.
- **D-BO** (2026-12-10) With no open conversation, Core's `[Conversation]` answer to a typed owner message is shown in
  the chat only, never spoken and not counted as a new report; voice reports are only for turns Core started itself
  (events, Agent results and reports). An answer to a spoken message with no open conversation: D-BW. Core's input
  says whether a conversation is open and whether each owner message
  was spoken. Owner decision. Rejected: speaking such an answer whenever the voice-report gate allows it.
- **D-BP** (2026-12-10) Settings `voice.stt` and `voice.tts` are ordered lists of provider entries, any subset of the
  providers, each provider at most once, edited on Settings → Voice (`voice.edit`); a keyed provider takes its keys from
  the key pool (D-DY). A missing key or a failure skips to the next entry and is reported once. Default: the local
  provider only. Owner decision. Rejected: dedicated reorder commands (`clark voice providers`, `clark voice set`);
  requiring every provider's key.
- **D-BT** (2026-12-10) `voice` listens on `127.0.0.1:56331` (`VOICE_PORT` in `clark.protocol.voice_link`);
  `device-link`'s relays and `agent:core` connect to it. Builder's call (voice
  design §4.4). Rejected: a port chosen at start and published in a row (one more moving part for a fixed listener).
- **D-BU** (2026-12-10) The devices tell `voice` when the owner speaks: `speech_started` at every VAD onset (whether
  Clark speaks or not) and `speech_ended` after `LOCAL_PAUSE_MS` of silence; `voice` stops the silence clock between
  them. `cut_in` is sent at the first recognized word while Clark speaks and only cuts; it never marks the owner as
  speaking (a late partial would hold the clock). Under local STT both the device's `speech_started`/`speech_ended`
  and `voice`'s own VAD onset and end of turn drive it, each start followed by an end from the same source. Builder's
  call. Rejected: the end signalled only by an utterance or an empty final (a provider may send no final
  for a cough, and a final may come long after the speech).
- **D-BV** (2026-12-10) Every sentence ends with one `heard` marked `settled`, also one the
  device dropped unsaid, and "Clark is speaking" ends when all are settled while what was heard stays the
  characters; a local sentence with no frames is settled by `voice`. The device sends `tts_using` (the position of
  its TTS entry) whenever it changes, and `voice` sends `say_local` with frames while it is `local`, else `say`.
  Builder's call. Rejected: `voice` guessing the device's entry from its own token round only.
- **D-BW** (2026-12-10) A spoken owner message answered when no conversation is open (it closed before
  Core answered, or the owner's words arrived just after the silence close) counts as unheard, so it becomes a report;
  D-BO's "chat only" is for typed messages. Builder's call; owner confirmation pending.
- **D-BX** (2026-12-10) A running Azure recognizer and synthesizer are given a fresh token in place
  (`authorization_token`), never restarted, as the Speech SDK documents for a long-running recognizer. Builder's call
  (voice design §4.8). Rejected: restarting the recognizer on each token (it drops audio mid-utterance).
- **D-BY** (2026-12-10) Local STT and TTS run only on the CPU or an Intel GPU (`compute.USES`); the NPU is refused,
  because whisper and Supertonic failed to compile or run on it (spec §5.2.2 reasons). Builder's call. Rejected:
  allowing the NPU and falling back at run time.
- **D-BZ** (2026-12-10) `device-link` keeps one relay to `voice` per device id, that of its newest connection: two
  would knock each other off `voice`, which keeps one socket per device. A new relay from a device closes the
  conversation open on it as dropped. Builder's call.
- **D-CK** (2026-12-10) Setup fetches the voice models (about 1.18 GB, pinned revisions and SHA-256) with the memory
  models; no separate voice model script (D-CJ). Builder's call.
- **D-CW** (2026-12-10) `voice` refuses every WebSocket handshake that carries an `Origin` header (`origins=[None]`),
  and closes a `/device/<id>` whose id has no `devices` row with 4403 before it gets any token. Browsers always send
  `Origin`; `agent:core` and `device-link` never do, so a web page in the owner's browser can no longer take provider
  tokens, pose as Core or speak through a device on the loopback port. A key is required too (D-GJ). A security bound
  (voice review C-I1), not a D-Z limit. Builder's call.
- **D-CX** (2026-12-10) At `talk_start` the device asks for (`tokens_wanted`) any cloud entry's token it lacks or holds
  within `TOKEN_MARGIN_SECONDS` of expiry, and starts that entry on the answer; a None answer moves to the next entry.
  The audio since the onset is kept meanwhile and replayed to the provider, so words said while the token comes are
  not lost. Covers a phone whose refresh timer slept and a device that reconnected just before a talk (voice review
  A-I5). A fallback later in the conversation still skips an entry with no usable token at once. Because STT and
  TTS may be asked at once and `voice` answers each request on its own, `tokens` carries `answers` (the positions it
  answers; absent on a full round) and the device matches exactly instead of inferring from the lists' shapes.
  Builder's call.
  Rejected: tokens inside `talk_start` (a token round before every open would delay every conversation by the round).

## Memory (build step 7)

- **D-CA** (2026-12-09) The Clark Prototype's memory data is not imported: it is mostly junk and is discarded. Clark
  never reads, copies or changes it (its WSL distro stays as it is); no import script is written. Owner decision.
  Rejected: a one-time import with recomputed embeddings.
- **D-CB** (2026-12-09) The memory evaluation set was synthetic only: a fictional owner's memories, documents and their
  entity graph, with about 300 Korean and English questions whose answers are known. The owner wrote none of it. It is
  no longer in the tree: read it with `git show 2b0a93ab^:eval/memory/<file>`. Owner decision. Rejected: questions over
  the owner's real memory (private, cannot be committed, the owner checks every answer); a synthetic set plus a small
  real one.
- **D-CC** (2026-12-09) Korean full-text search was chosen by measurement: `simple` full text with trigram (D-CI).
  Rejected: Kiwi morphemes and PGroonga N-gram (D-CI); Mecab-ko (the Supabase image's PGroonga `TokenMecab` carries
  only Japanese dictionaries, "회의에서" stays one token, and a Hosted project cannot take another dictionary).
  Owner decision.
- **D-CD** (2026-12-09) The query embedding model and the reranker are loaded only by the `memory` process (D-EB).
  Agents reach memory through its loopback port, not with models of their own. The reranker is used (D-CI). Owner
  decision. Rejected: every calling process loading the models (more than 1 GB of GPU memory per Agent process).
- **D-CE** (2026-12-09) An Agent's memory permission is `permissions.memory`: `none`, `read` or `write` (default
  `write`). `write` grants every memory tool except `memory_confirm`, which is Core's (D-ER). External MCP clients
  reach memory only with a token the owner granted after signing in with MFA (D-CL); their rights, rate limit and
  audit are D-DK. No "sensitive" exclusion (the Clark Prototype's) is carried
  over. Owner decision. Rejected: read and write per category.
- **D-CF** (2026-12-09) Memory holds only what is written to it on purpose: Core, Agents, the owner's app and external
  clients call `memory_write`. `memory` then embeds each new memory, extracts its entities and relations, and marks
  duplicates, supersession and contradictions against nearby memories. A document enters through a write call that
  carries it or from a folder the owner chose (D-DE). The extractor's model is setting `memory.model` (a
  `<provider>/<model>` pair as an Agent's, D-DY; null means Core's). Owner decision. Rejected: `memory` reading
  conversations and reports and writing memories on its own.
- **D-CG** (2026-12-09) The memory MCP server is reached through a Cloudflare Worker kept in the Clark repository:
  it routes only `aston4215.com/projects/clark/clark-mem*` and
  `aston4215.com/.well-known/oauth-protected-resource/projects/clark/clark-mem` to `https://clark.aston4215.com/mem`, and the
  tunnel sends `^/mem` to the server on `127.0.0.1:56335`. The Clark Prototype's Worker (and its `/clark/` dashboard
  route) is replaced. The OAuth consent page lives in the `aston4215.com` site repository at
  `/projects/clark/oauth/consent/`. The hosted `aston4215.com` project stays the OAuth 2.1 server. Owner decision. Rejected:
  keeping the Prototype's Worker and only adding a tunnel rule for its path.
- **D-CH** (2026-12-09) Clark detects the computer's compute devices (CPU, Intel GPU and NPU through OpenVINO,
  NVIDIA GPUs) and the owner chooses the device for each local model use (local LLM, STT, TTS, index and query
  embeddings, reranker), as API providers are chosen. The choice is setting `compute`, made on Settings → Local models;
  setup fills defaults from the detection. Owner decision. The builder's calls are in spec §5.2.2.
- **D-CI** (2026-12-09) Memory search uses `simple` full text with trigram for Korean and English, personalized
  PageRank over the entity graph as one more fused leg, and `bge-reranker-v2-m3` over the top 20 fused results.
  Measured on the synthetic set (`docs/research/memory-eval.md`): ndcg@10 0.760 with search p50 about 0.8 s, against
  0.484 for the Clark Prototype's method; 30 and 50 candidates add 0.015 and 0.024 for 0.35 s and 1 s more.
  Owner decision on the recommended options. Rejected: Kiwi morphemes and PGroonga N-gram (lower overall in every
  query form measured; better only on inflected Korean), no reranker, 30 or 50 candidates.
- **D-CJ** (2026-12-09) The owner's Core setup is one step: setup in the Clark app (`python -m clark.setup install`,
  D-FD) also downloads and converts every local model Clark needs (the memory models and the voice models, D-CK,
  included), keeping what is already present. No separate model script is left for the owner to run. Owner instruction.
- **D-CL** (2026-12-10) The memory MCP server accepts an OAuth client's token only when the owner granted that client: a
  `mem_clients` row, made by the consent page before it approves, through `POST /mem/grants` with the owner's own
  `aal2` session (no `client_id`). Supabase issues OAuth client tokens as `aal1` whatever the consent's sign-in was
  (checked with a real token, 2026-12-10), so the second factor sits in the grant, not in the token; a password alone
  cannot make a grant. The Memory page lists them under Clients, and Remove revokes (deletes) one. Owner decision.
  Rejected: accepting `aal1` client tokens without a grant (a stolen password would open the memory), approving clients
  in the CLI only.

## Computer Use and Phone Use (build step 8)

Design: `2026-12-10-device-use-design.md`; research:
`docs/research/computer-use.md`.

- **D-CM** (2026-12-10) Device operation is a set of tools given to any Agent whose `permissions.devices` lists the
  device (Core included); inside `device_task` a fast loop runs with that Agent's own model chain, outside its
  transcript, writing only a `device_sessions` row. No Agent is pre-declared. Every provider can drive the loop;
  latency is measured after implementation. Owner decision. Rejected: the Agent's own tool loop
  per step (a database write and a growing context per step); a separate executor with its own model settings.
- **D-CN** (2026-12-10) Permission is per device (`permissions.devices`, a list of device ids). A device that is off,
  asleep, disconnected, locked without a way to unlock, held by another task, or not permitted fails at once; the Agent
  decides whether to wait. One task per device; an Agent may use several devices at once. Owner decision. Rejected:
  Computer Use and Phone Use as two switches; waiting inside the tool.
- **D-CO** (2026-12-10) While Clark acts, the owner's input is blocked on that device; the Copilot key (Windows) and
  the side key (Android, the screen turned on again at once) take it back, which ends only that task. The hold overlay
  cannot block the phone's system navigation (home, back, recents) or the status bar and notification shade, so the
  owner's use of those counts as a take-back too; Clark's own actions are excepted. Owner decision. Amended
  2026-12-26 (owner report: a touch took the phone back at once; approved by the owner 2026-12-26 13:09): on the phone a
  touch lock blocks those gestures too, so only the side key takes it back; the rule above stays for a phone where the
  lock does not come on. Owner decisions of the same time: (1) a ringing call or alarm, of any app, ends Clark's control
  of the phone by itself, and none starts while one rings or a call goes on (`busy`); (2) the notice has no decline
  button: the side key refuses during it on the phone, the Copilot key on a computer.
  Rejected: a volume key take-back; holding the whole device until a CLI release.
- **D-CP** (2026-12-10) Clark unlocks the phone with the owner's PIN or pattern, kept only in the phone's
  Keystore-encrypted storage; one try per lock; a wrong try keeps the secret. Windows is never unlocked. After 3
  failed Clark tries in a row (owner set 3) the pause holds until the owner saves the secret again: the owner's own
  unlock (USER_PRESENT) may be biometric or Smart Lock and need not reset the system's failed-try count. A Clark entry
  that opens the phone resets the count (an unlock with nothing entered, or a USER_PRESENT just after a failed try,
  does not). Owner decision. Rejected: the secret in keyring `clark.core`; deleting the secret after a wrong try;
  clearing the pause at every USER_PRESENT; 2 tries.
- **D-CQ** (2026-12-10) Irreversible actions (send, delete, pay, settings) are recorded, never confirmed with the
  owner, except a tool listed in an Agent's `permissions.approval`, which waits for the owner (D-CY). Owner decision.
  Rejected: a confirmation before each.
- **D-CR** (2026-12-10) Picture-in-picture windows are stashed (closed if stashing fails) before Clark works and
  restored after. Owner instruction.
- **D-CS** (2026-12-10) Port range 56340-56349 extends Clark's ports (D-AU); `computer-use` listens on
  56340. Owner decision.
- **D-CT** (2026-12-10) A Credentials store (ID, password, TOTP per entry, bound to apps and sites):
  values live only in keyring `clark.core` and are typed by reference (`permissions.credentials`). A site the device
  cannot read fails `site_unknown` with nothing typed. SMS codes and app push approvals are handled through Phone Use.
  Owner decision. Rejected: asking the owner when the site cannot be read.
- **D-CU** (2026-12-10) The laptop path is tested on the Main Computer: with `computer-use` stopped, its device app
  takes control through `device-link`. Owner decision. Rejected: waiting for a second Windows device.
- **D-CV** (2026-12-10) While Clark controls a computer or the phone, a border around the screen shows it. Until the
  UI design it is a plain red (RGB 255, 0, 0) line, 4 logical px wide on Windows (scaled by each monitor's DPI, drawn
  on each monitor's work area so the taskbar does not hide it) and
  4 dp on Android; its final look is designed in the UI phase. Owner decision.
  Rejected: three in-control mockups per platform in step 8; a black line about 2 px wide (too thin to see at 225 %
  scale).

## Hardening and completion

Design: `2026-12-10-hardening-design.md`, from the owner's picks of
the 2026-12-10 comparison with the Clark Prototype. All owner decisions (2026-12-11).

- **D-CY** Approval: an Agent's `permissions.approval` lists the tools that wait for the owner's approval (an MCP tool
  as `mcp.<server>.<tool>`); the stored arguments run at most once after approval; no expiry. Decided in an app, from a
  device notification (D-DT) or the owner's fresh spoken answer to Core (D-EV). Every other action, and actions inside a
  device loop, stay unconfirmed (D-CQ). Rejected: one global list of tools.
- **D-CZ** Report priority: `[Report]`, `[Report:high]`, `[Report:critical]`. A high report still unread after
  `notify.ladder_seconds` (300) climbs from notification to voice: with the voice-report gate open, Core is woken to
  tell it by voice, and with the gate closed it rings as a call (D-DX); fully heard marks it read. Critical is the
  emergency alarm. No digest. A pending approval climbs the same ladder as a high report (D-EV). Rejected: a time-only
  ladder; `voice` reading the stored text (reports are often too long to speak).
- **D-DA** Backups: a daily AES-256-GCM `pg_dump` on the local disk only, 3 kept (`backup.keep`), with restore and a
  drill. File format and the check before pruning: D-ED. Rejected: a cloud-synced copy; cloud storage.
- **D-DB** Checks: `scripts\check.cmd` (ruff, pyright, pytest, pgTAP, Android and Worker tests) runs from git's
  `pre-merge-commit` and `pre-push` hooks, on the dedicated test stack (D-V).
  Rejected: GitHub Actions.
- **D-DC** Context replacement: near 80 % of the window of the Agent's model, the model summarizes the segment and a new
  one starts from the summary and the latest turns; old items are kept. Rejected: a sliding window; each provider's own
  compaction.
- **D-DD** Memory bundle: each new segment of an Agent with memory read access starts with 40 owner facts, 30 recent
  episodes from 7 days, 20 main entities and 10 open contradictions (`memory.bundle`). Core's run also starts
  with D-EO's attention line. Rejected: a search per turn (voice latency); tools only.
- **D-DE** Ingestion: owner-chosen local and Drive folders feed memory. Chunks are indexed only; the
  extractor reads every chunk of a document, one call per window of chunks (D-EG), and extracts owner-relevant
  episodes, a short description and the location, never
  academic concepts. Ingestion lives in the `memory` process, parsing each file in a short-lived child. Rejected:
  extraction per chunk; a separate `ingest` process. The formats read are D-ET's.
- **D-DF** Take-back: a device the owner took back is the owner's until their use of it ends: its screen goes off or
  locks, or 3 minutes pass without owner input (10 minutes until 2026-12-26). Owner decision 2026-12-26: a retry is
  allowed only once that use has ended, the same for the side key. Its own screen-off is part of the take-back and ends
  nothing, whether it is reported before or after it. Rejected: a fixed wait; blocking only the same task.
- **D-DG** File tools: `permissions.paths` limits them to listed folders on this computer, any folder or drive
  allowed; with `device`, `permissions.device_paths` lists the folders on that device (D-EU). `file_delete` uses the
  Windows Recycle Bin, and deletes permanently what the bin does not take (D-DQ); a phone delete is always permanent.
- **D-DH** Device idle: a control session with no action for 300 s is released (an internal constant, not a setting:
  idling while holding the device is a bug), the task fails and Core is told.
- **D-DI** The device's OS speech is a voice provider named `system`.
- **D-DJ** Phone notifications: every app's notifications can be read, replied to and dismissed by permitted Agents;
  a `notification` trigger names one app or `*` and one Agent; kept 3 days,
  also when it is gone from the device: it is then listed as gone, and a dismissal of it is done without asking.
- **D-DK** External memory clients get per-client rights (read, write, delete), a rate limit (60 a minute,
  `mem.rate_per_minute`) and an audit row per call. A new client defaults to `read` and `write`; a client that held
  `delete` before the rights existed keeps it (removing a right the owner already uses would be a limit he did not ask
  for, D-Z).
- **D-DL** A generic MCP connector (stdio and streamable HTTP, OAuth through the MCP client); every MCP call goes
  through Clark's client, and only a pinned tool runs (D-EM).
- **D-DM** Both device apps set and clear the emergency stop (D-Q): Android a quick-settings tile, Windows
  `Ctrl` + Copilot key.
- **D-DN** (2026-12-11) Memory latency: the reranker scores
  texts of at most 64 tokens apart from longer ones, since a call pads every text to its longest (a mixed top 20: 588
  ms to 110 ms, same ranking); the `memory` process's index embedder on a GPU waits while a voice conversation is open
  (`conversations.closed_at is null` while `voice`'s heartbeat is fresh, followed by `live.follow_conversation`,
  failing open; no time cap: a long talk keeps the GPU). D-CI stands: reranker 20,
  PPR kept (it neither helps nor hurts overall and costs about 23 ms). Numbers:
  `docs/research/memory-eval.md`.

- **D-DO** (2026-12-11) Media ducking during voice: while a voice conversation is open on a device, other apps'
  audio there plays at 0.2 of its own volume and comes back when it closes (Windows: Core Audio session volumes,
  restored after a crash; Android: ducking audio focus). The owner keeps music playing and talks over it, as in the
  Clark Prototype.

- **D-DP** All text Clark itself produces is English: toasts, notices, app UI strings, chat marks, approval lines.
  Korean only in model answers and the owner's words. Stays Korean: speech test fixtures, Windows' own Korean titles
  in matchers (`PIP_TITLES`, Android keyboard key names), quotes of the owner's words.

- **D-DQ** (2026-12-12) `file_delete` (D-DG): an item the Recycle Bin does not take, for any reason (no bin on the
  drive, over the bin's size limit, a shell error), is deleted permanently, file or folder, and the result and the
  audit row say so and why. A drive root, a share root, an allowed root and a folder holding one are never deleted or
  moved. The same holds on the laptop and the phone (D-EU); a phone has no Recycle Bin, so every phone delete, file or
  folder, is permanent and its result and audit row say `permanent` (owner decision, 2026-12-18). The shell is never allowed to ask (no `FOF_WANTNUKEWARNING`), so no dialog can appear or block; an
  item that is gone while the bin's item count did not rise is reported as `unconfirmed`: it may have been deleted
  permanently. Owner ruling. Rejected: refusing a folder the bin cannot take; permanent delete for files only.
- **D-DR** (2026-12-12) The MCP connector pins `mode="legacy"` (the initialize handshake): a 2026-07-28 connection
  delivers `tools/list_changed` only through a `subscriptions/listen` stream the connector does not open. A server that
  speaks only the 2026-07-28 protocol is refused until the connector opens that stream.
- **D-DS** (2026-12-12) Triggers and connectors, rulings in the owner pattern (silence keeps them):
  - Retrying: F4-1's "offered again" retries the same task, released `open` and held until `retry_at`
    (`tasks_origin_event_once` allows one task per event). Only a run that raised retries; `task_failed` is final.
  - A Core run of more than one task (messages, events or both) that fails is retried whole, never split: a split batch changes the effect
    key and could send a mail twice. A failure is counted without releasing the task; the stall sweep (120 s) reopens
    it, so that retry is slower than an event-only one.
  - `file_watch` makes one event per changed file with no cap (D-Z); the first scan is a baseline.
  - A Google 5xx on a POST that is not idempotent (send, Drive create) is not retried; 429 and rate-limit 403s are.
  - Gmail replaces a client-set `Message-ID` and keeps other headers (checked against the real API, 2026-12-12), so the
    repeat check of a send (D-BQ) searches Sent by `to:`, `subject:` and the `X-Clark-Effect` header, and also accepts a
    kept `Message-ID`.
  - Sheets are read through the Sheets API, every sheet, since the export covers the first sheet only. Gmail's
    `labelFilterBehavior` value is `INCLUDE`. Calendar `updatedMinTooLongAgo` restarts from now and
    tells Core which period was lost. F4-1 needs the full `drive` scope.
- **D-DT** (2026-12-12) Devices and notifications, rulings in the owner pattern (silence keeps
  them; (a) and (b) are the owner's own decisions):
  - Approvals on devices (D-CY): Android one "Approvals waiting: N"
    notification with Approve and Deny, Windows one toast per approval, without Approve (D-FZ); summaries travel over
    the socket only, the push carries the count (D-BR). The device's stop message is `emergency_stop` (`stop` is the
    link-to-device voice message).
  - Offline queue: `read_critical`, `emergency_stop`, `approval_decide`, `phone_notification`, `notification_result` and
    `location`; state is sent whole on each connection, never replayed (a replay would feed stale values into `device`
    triggers). device-link answers `ack {seq}`; a new `queue` id in `hello` resets `last_seq`. A stop is ordered by the
    device's own clock against the last device stop applied (`device_stop_at`), not the database's clock; the outbox is
    not cleared on a new sign-in (one owner; clearing could drop a stop or an approval).
  - Ladder: a span's heard result is final when its conversation closes, so the ladder decides then; a turn with no
    `[Conversation]` span ends as `failed` (the report stays in "New reports"); a technical failure returns the report to the
    wait for the gate with no count limit (D-Z). An unheard report re-speaks only after a pass saw the gate closed.
    The oldest unread high report is read from the rows each pass; `notify_state` carries only `reports.high`.
  - Requests to the phone (location, reply, dismiss) go through device-link's loopback `/ask/<device>` and wait
    `ASK_SECONDS` (30); "lost", "duplicate" and "timeout" tell the
    model the reply may still have been sent, so it checks before trying again; the phone records a request id before it acts.
  - Windows sends no `network` (Ethernet has no value); `capabilities` are what the build supports, not what the owner
    granted. Notification trigger events are one per key and post time; a failure to store one is logged, acked and the
    triggers still fire (a resend would be refused the same way).
  - Identity takeover (same platform and `hardware_hash`, the oldest row) writes `device.takeover`. The Windows hardware
    hash is sha256 of `MachineGuid:SID`, so two Windows profiles are two devices.
  - Visible "emergency" texts are "critical"; the push body stays "Emergency alert" (`CRITICAL_PUSH_BODY`) and the
    Android channel ids stay. No `emergency` label exists.
  - Windows `system` STT listens to the default microphone itself (the WinRT recognizer cannot take app audio); with no
    on-device Korean recognizer Android `system` STT falls back to the phone's default recognizer (never Clark's own), which
    may send audio to its vendor (D-DI: `system` is the device's own speech, the owner's choice); the first ko-KR voice is
    used and none is a provider error, so the list falls back.
  - (a) Owner decision: the liveness values are `device` trigger fields: `foreground_app`,
    `network`, `battery` (`below` or `above`, fires on the crossing) and the derived `in_use` (D-J rule). `last_input_at`
    is reported at most once a minute (`INPUT_REPORT_SECONDS`) and is not itself a field; the server's `in_use` window is
    `IN_USE_INPUT_SECONDS` plus that interval (180 s), so a flip to "not in use" may be up to a minute late, never early.
  - (b) Owner decision: named places (`notify.places`, the Devices page) generalize home (D-BD): Android keeps one
    geofence per place (at most 100, home counted; radius below 100 m only warns), reports `State.place` (smallest
    radius wins; empty = none) and a `place` trigger fires on `enter` or `leave`. A device with no stored place fires
    nothing on its first report; one that moved while offline fires on its first report after reconnecting. A failed
    geofence registration is shown as a phone notification, since a server report needs a contract change.
  - Owner input only counts as "in use": Windows takes `last_input_at` from low-level keyboard and mouse hooks that ignore
    injected events (`GetLastInputInfo` only when no hook runs), Android ignores Clark's own gestures; Clark's own windows
    do not count as the foreground app. On Android the foreground app, without the accessibility service, needs usage
    access (an owner grant).
  - On Android, Approve, Deny and Clear stop (and the tile's clear) need the phone unlocked; setting the stop works from
    the lock screen (raising safety is free, lowering it is not).

- **D-DU** (2026-12-13) Memory and device control, rulings in the owner pattern
  (silence keeps them):
  - Owner decisions:
    - No action is refused for the integrity level of the foreground window (the elevated-window check is removed). A
      `SendInput` that Windows refuses still fails loudly. The contract literal `elevated` stays in the frozen
      `ActResult.stop` values and is never produced.
    - Blocked keys: `win+l`, `ctrl+alt+delete`
      and `ctrl+shift+esc` are allowed. Refused are only combinations holding `f23` (the Copilot take-back key), `alt+f4`
      when the foreground window is Clark's own, and single control or white-space characters. Windows locks when
      `win+l` runs and Clark stops at the lock; `ctrl+alt+delete` cannot be injected by `SendInput` anyway.
    - Android reads the address bars of Firefox, Edge and Brave as well as Chrome and Samsung Internet. Firefox's view
      id is confirmed in its source; Edge's and Brave's
      `url_bar` are unconfirmed until the owner demo.
    - Read-only tool `device_look`: no session and no border. It reads locked screens too: Android's keyguard tree is
      read
      with no unlock and no input, a locked Windows PC (secure desktop, unreadable by UI Automation) is stated plainly,
      never as an empty tree. It judges from the image:
      `device_look(device, question?, monitor?)` sends a screenshot, the tree and the question to the device loop's
      vision `ModelChain` in one call (no tools) and returns its text answer plus the fenced window list. Tool results
      stay strings in every adapter and the image is never stored; with no vision model it says so and returns
      text. Outcomes `ok`, `stopped`, `control_off`, `busy`, `failed` (a device read error answers `failed`, so the
      tool never waits for the link to close). One audit row `device.look` per look, no screen content.
  - Rulings:
    1. Drive ingestion polls hourly and legacy `.hwp` is read only with a confirmed parser; no parser worked, so `.hwp` files are
       listed as unsupported with the reason, never silently skipped.
    2. `memory_write` refuses a `supersedes` target only when it is already `superseded`: a `contested` memory may be
       superseded, which is how a conflict resolves.
    3. Hostile-file protections are safety, not owner limits (D-Z): a memory bound for the parse child, the parse
       result in a file, paged `drive_read` and a streamed download refuse no real document. A hanging parser is
       bounded by silence (`PARSE_STALL_SECONDS`), not by file size.
    4. A Drive download is refused only when its `Content-Length` exceeds free disk space minus
       `DOWNLOAD_RESERVE_BYTES` (no owner-facing size cap); the reservation is per process, since one Core process runs
       downloads, so two processes could overcommit and cost a disk-full error, not data.
    5. Ingestion tells Core only of failures of supported formats and `.hwp`; every unsupported file still shows under
       Memory → Sources (a photo folder must not flood Core).
    6. The ingest race test is probabilistic (150 files); a flake shows as a rare red, never a silent pass of broken code.
    7. The final settle runs only after a screen-changing op; an op outside that list that changes the screen costs one
       stale observation.
    8. The take-back hold (D-DF, `owner_until`) is a moving deadline: it never moves earlier and is capped at the
        server's `now() + 180 s` (a device's clock cannot
        shorten or extend it), the hold is checked inside the claim by a trigger, and it is set before the session closes
        with a retry.
    9. Android's unsubmitted address-bar edit is not handled: Chrome and Samsung restore the URL when the omnibox loses
        focus and Firefox edits in a separate view; if a browser keeps edited text a password could go to the open page
        (owner demo item). On Windows the host comes from the top-level Document URL (ValuePattern); a bar text that
        disagrees, a focused bar or a missing document URL is `site_unknown` (fails closed).
    10. `device_look` gives `busy` during a running `device_task` but is not refused by the take-back hold or `in_use`
        (the owner asked for a quick look); a Windows lock is `ok` with a note. Window titles in the
        window list are fenced (D-AG).
    11. `memory_write` has `quotes_owner` (the signal that a memory quotes the owner); a document's episodes are
        memories with `derived_from`; search's `min_score` is the reranker's 0 to 1 relevance; the bundle's
        contradictions carry memory ids; `%>` reads `pg_trgm.word_similarity_threshold` (default
        0.6) and the search function sets 0.3.
    12. Recipes store the `final` state; one without it hands over. Thinking time counts as idle (D-DH).
    13. Drive's changes feed is drive-wide, so folder
        membership is checked by the parent chain; push needs a public HTTPS route and a weekly renewal.

- **D-DV** (2026-12-14) Voice latency bench on the phone (`docs/research/voice-latency.md`), owner decisions: a 2 x 2 x 2
  ablation of STT (Azure, local), TTS (Azure, local) and Core's model (Opus, Haiku), measuring (1) the side key
  to STT taking audio and (2) the speech end to Clark's first sound; nobody speaks. So that (1)
  exists, the phone's assist gesture (side key) asks `voice` for a conversation on that phone (`talk_wanted`, a
  device-to-voice message; D-BK). The
  utterances are made with ElevenLabs (neither measured STT's vendor) and fed in place of the microphone's sound by
  the debug build only (`BenchReceiver`, which only `adb shell` may call: it requires DUMP). Rejected: a speaker
  playing the utterances to the phone (a physical setup, and the speech end then needs a PC-to-phone clock); adb
  pressing the physical key (it cannot: the platform's long-press time is reported as a constant, not measured); the
  local model as a third Core model (on the CPU its
  answer took 154 s, nearly all of it reading Core's prompt).
- **D-DW** (2026-12-15) Web tools (`superpowers/specs/2026-12-15-web-tools-design.md`): Clark's own `web_search` and
  `web_fetch`, for every model, for voice answers and research alike. Search is Gemini API grounding with Google Search
  (the Custom Search JSON API takes no new customers and ends 2027-01-01), with the `google` keys of the key pool
  (D-DY). One switch, `permissions.web: true`, grants
  both for any public site; the owner's machines and networks are never reachable. Pages are extracted with httpx and
  trafilatura. Rejected: Tavily, Brave, SearXNG, each model's own search; a domain list; separate switches;
  `html.parser`; Gemini URL context.
- **D-DX** (2026-12-16) Calls (`superpowers/specs/2026-12-16-calls-design.md`), owner decisions: (1) in-app calls, no
  carrier or Twilio; (2) one label: `[Report:high]` unread after `notify.ladder_seconds` with the gate closed rings
  the owner's apps, with the gate open it goes to the voice ladder (D-CZ); (3) Clark decides by label, the
  notifier picks conversation or call when it speaks, so retry, cancel on read and "heard = read" are the ladder's;
  (4) `call_start` and `call_end` Core tools; (5) a connected call keeps its conversation open, and
  `call.silence_seconds` (20) of silence wakes Core with `call_silence`; (6) a missed call rings again after
  `call.retry_seconds` (300), no count limit (D-Z), a declined ladder call is not retried; (7) calls ring during a
  calendar event and never bypass Do Not Disturb. On Android the call is a Jetpack Core-Telecom self-managed call
  (`androidx.core:core-telecom`, foreground service `phoneCall`) so a headset button answers; Windows uses an
  incoming-call toast. Rejected: a `[Report:call]` label; Core deciding per
  report; holding calls until an event ends; `CallStyle` without Telecom. No Telecom
  hold: a carrier call the owner takes or a system error ends Clark's call as a lost link, which the server
  rings again at once. Owner decision, 2026-12-23: the app holds "Phone" to tell that carrier call from a hang-up on a
  watch or a headset, and "Nearby devices" to tell a watch from earphones by its device class. Owner decision,
  2026-12-24: on the phone every talk, a call or not, is heard on the loudspeaker while the earpiece and the
  loudspeaker are the only choices; with earphones connected, on them. A connected watch is not earphones: the
  loudspeaker stays the default. A real hold needs a protocol hold/resume message and a talk pause (follow-up).
- **D-DY** (2026-12-17) Key pool (`superpowers/specs/2026-12-17-key-pool-design.md`), owner decisions: (1) every
  model, voice and search key is registered once in table `api_keys` (metadata, priority, `broken`; Azure's `region`)
  with its value in keyring `clark.core` / `key.<id>`, managed on Settings → Accounts and keys, the value sealed by the
  app (D-FA); (2) one priority order per provider, shared by every Agent, Core, memory, voice and `web_search`; (3) an
  Agent, Core and memory name exactly one `<provider>/<model>` pair (`agents.model`, setting `memory.model`), providers
  `anthropic`, `openai`, `google`, `local`; every Anthropic key, token or API key, runs through the Agent SDK; (4) a
  call falls back through that provider's keys (a transient error is first retried once on the same key, D-EE); a
  refused key (HTTP 401, `authentication_failed`, `API_KEY_INVALID`) is marked broken and reported once until it is
  removed and added again (a ChatGPT key: until "Sign in again"), a limited key is used again after its reset (D-AA),
  and with no usable key the run reports "No usable <provider> key" and re-reads `api_keys` every `KEY_WAIT_SECONDS`
  (60); (5) nothing is moved from the settings that came before the pool: an Agent's `model` stays null until the owner
  has registered keys and models. Rulings: the Azure region travels with the voice token, in `EntryToken` (devices end a
  running stream when a refreshed token names another region); `model_limits` keeps its shape with the key id in
  `credential`; voice tokens and `web_search` try the next key within the same request and store no limits; an
  `anthropic` pair always needs a registered key. An ElevenLabs 401 marks the key broken only for `invalid_api_key` (it
  also answers 401 for quota and permission failures). Rejected: per-provider JSON lists in `settings`; keeping
  per-entry credential names; falling back to another model or provider; per-Agent key restrictions.
- **D-DZ** (2026-12-17) Voice latency cuts (`superpowers/specs/2026-12-17-voice-latency-cuts-design.md`), owner
  decisions: (1) Core prepares its run while the owner pauses (1-B: the transcript read and the SDK drain, no model
  call); (2) the first sentence of an answer is cut at its first comma and sent to TTS (2-A); (3) the phone's side key
  and, on Windows, the Copilot key held 400 ms open the microphone at once and keep the sound until the conversation
  starts (3-A); a Copilot tap opens neither Start nor Windows Copilot; (4) Core's start uses `tasks_open` and
  `tasks_claim` and runs independent reads together
  (4-A, 4-B). Rejected: 1-A (a model turn on partial words), 1-C (prompt-cache warm-up), 2-B (vocoder in pieces), 2-C
  (fewer steps), 3-B (Azure STT on the phone), 4-C (exists), 4-D (stale tools and approvals). 1-B stays only
  on a measured gain (owner step 5, spec section 7); it is kept now on the test stack's 45 ms p50 path gain after a cut
  (no gain without a cut), pending owner step 5. Rulings:
  - only the session lookup runs alongside the claim; the session insert comes after it;
  - a physical LWin down clears a passed Copilot press (a tap must open neither
    Start nor Windows Copilot);
  - `LocalStt.on_pause` is an attribute set by `Voice`, not a constructor argument;
  - a run consumes the warm-up;
  - a cancelled run cancels the warm-up it waits on;
  - the phone has no error tone, so a dropped pre-listen is silent;
  - Ctrl pressed during a running voice press fires both the stop and `TalkWanted`.

## Cleanup (2026-12-18)

Design: `2026-12-18-cleanup-design.md`.
Owner approval 2026-12-17 and 2026-12-18 after the
2026-12-17 whole-repository audit.

- **D-EA** (2026-12-18) The Python tree is a uv workspace of three members that share the import root `clark` as a
  namespace package: `shared/` (clark-shared: `clark.common`, the db-free base, and `clark.protocol`, the wire
  contracts), `core/` (clark-core: the Main Computer processes, with `clark.kernel` as Core's base and
  `clark.external` for llama.cpp and cloudflared) and `clients/windows/` (clark-windows: `clark.device`,
  `clark.screen`). Dependencies run shared <- windows <- core, enforced by one import-boundary test; a laptop installs
  clark-windows only. Inside core: `clark.agent.run` (scheduler, task run, Core's run), `clark.agent.tools`,
  `clark.providers` (the model adapters), `clark.memory.worker` and `clark.memory.server`.
  Rules for the cleanup and after: an internal working value (a retention period, a backoff cap, a batch size) is a
  named constant in the module that uses it, never a new setting; the old path is deleted in the same change (no
  compatibility view, re-export or alias). Owner rulings.
- **D-EB** (2026-12-18) Processes: `system` runs the triggers, the notifier and the periodic work that does not
  need process ids (device and backlog sweeps, the backup timer, the hourly phone-notification and ingest-folder
  prunes, the daily history prune); `memory` is one process with one loaded bge-m3: the extraction worker, the MCP
  listener (56335) and the loopback (56336). There are no `trigger`, `notifier` or `clark-mem` processes; Home and
  `clark run` use the names above. The supervisor keeps the stall sweep and restarts, which need process ids.
- **D-EC** (2026-12-18) History retention: `history_prune()` runs once a day in `system` and deletes finished
  `events` and `voice_turns` after 30 days, and `transcript_items`, `tool_calls` and `usage` of closed sessions after
  90 days. `audit_log` is never pruned. Owner decision.
- **D-ED** (2026-12-18) Backups (D-DA): a backup file is format 2 and also holds every keyring entry of service
  `clark.core`, inside the encryption; restore writes them back; a format-1 file is refused. A new backup is decrypted
  end to end before an older one is pruned; a failed check deletes nothing and Core hears it once.
- **D-EE** (2026-12-18) Providers and links: a transient provider error (5xx, connection reset) is retried once at once
  on the same key before the key is skipped (D-DY). Reconnects back off from 1 s, doubling to 30 s, reset by
  a successful connect, never a count limit, in the Windows device app, the Android app (D-BS), Core's link to `voice`
  and `device-link`'s relay (`RECONNECT_FIRST_SECONDS`, `RECONNECT_MAX_SECONDS` in `clark.protocol.voice_link`).
- **D-EF** (2026-12-18) Devices: device protocol 8. The push key for a critical report is `critical_id`, `Hello`
  carries no `fcm_token` (the token has its own `fcm` message) and the Android app decodes with unknown keys ignored;
  the Android
  `Contract.kt` is generated from `clark.protocol` (`python -m clark.protocol.kotlin`) and the samples in
  `contracts/device/` pin both sides. The Android app does not forward ongoing notifications or group summaries.
  There is no `device_receipts` table. `computer-use` answers `/alive` from its screen thread, and `system` and
  `memory` beat from their work path, so the supervisor restarts a hung one.
- **D-EG** (2026-12-18) Agents and memory: a tool that returns an error is recorded as failed; `ToolResult` is a result
  object (text, ok, code, retryable, effect state), not a `str` subclass. `usage.provider` names the maker,
  `anthropic` or `google`. Document extraction reads every chunk, one call per window
  of `EXTRACT_WINDOW_CHUNKS` chunks (D-DE). The memory evaluation, the methods that lost (D-CI), the Kiwi code and the
  concluded model bench are not in the tree (D-CB; their results are in `docs/research/` in git history).
- **D-EH** (2026-12-18) Schema, the part of task DB2 done before the squash: `memory_delete` works on the physical
  tables (an ingest source removal no longer reaches PostgREST's 8 s timeout; migration `20261218000500`, with indexes
  on `document_chunks(superseded_by)` and `ingest_files(document_id)`), and function execute is a default privilege:
  new functions are executable by `service_role` only, with no per-function revoke (migration `20261218000600`).
  The views stay (D-EI); one `jobs` table was dropped from the plan.
- **D-EI** (2026-12-18) The `messages` and `memories` views are read projections. No write goes through them except
  an insert into `messages`, whose trigger keeps the routing and label rules; updates and deletes name
  `message_content`, `message_delivery`, `memory_content`, `memory_facts`, `document_chunks` or `memory_processing`,
  and every SQL function does the same (migrations `20261218000700`, `20261218000800`). Realtime subscribers name
  the physical tables; the hub translates nothing. Owner decision (option B: keep the views, stop writing through
  them).
- **D-EJ** (2026-12-18) Migrations may be squashed into one with the owner's approval, the one exception to "committed
  migrations are never edited". `scripts/squash_proof.py` compares the databases; an installed database never runs the
  squashed file, `scripts/db-squash-mark.cmd` replaces its history. The squash in force is D-HR.
- **D-EL** (2026-12-18) `claude_sdk` opens the CLI's own built-ins, each where the Clark tool it stands for would run
  without the owner's approval (owner decision): `Task` and `ToolSearch` always; `Bash`, `PowerShell`, `Read`,
  `Write`, `Edit`, `NotebookEdit`, `Glob` and `Grep` for `bash` (a shell already reaches every file, so without one
  files stay behind Clark's file tools and `permissions.paths`); `WebSearch` for `web_search`. A tool listed in
  `permissions.approval` stays Clark's. Never opened: the built-ins that start work or turns outside Clark's executor
  (`CronCreate`, `CronDelete`, `CronList`, `ScheduleWakeup`, `Monitor`, `TaskStop`, `Workflow`, `SendMessage`,
  `ListAgents`, `PushNotification`) and those serving the Claude apps (`EnterWorktree`, `ExitWorktree`, `DesignSync`,
  `ReportFindings`, `McpTaskCheck`, `Skill`). Clark's `web_search` stays for every other provider, and `web_fetch`
  everywhere: the bundled CLI has no WebFetch, and Clark's is guarded against local addresses, fenced, audited and
  reads documents. Every built-in call is told to the executor by the same PreToolUse/PostToolUse hooks; a sub-agent's
  call does not wait for the top-level stream. D-EK applies the same rule to codex through `base.unasked`.
- **D-EK** (2026-12-18) Every `openai` key without a `base_url`, a ChatGPT subscription (kind `token`) or an API key,
  runs through `codex app-server` (`CodexProvider`), as every Anthropic key runs through `claude_sdk` (D-AC): a pair
  that falls back between them keeps one adapter and one tool set. `OpenAiProvider` keeps `local` and `openai` with a
  `base_url`. Clark speaks the app-server's JSON-RPC itself; Clark's tools are the thread's dynamic tools, answered
  in-process, and Clark's system prompt is its base instructions. Codex's built-ins follow D-EL through the one rule
  `base.unasked`: shell, patch and image viewer for `bash`, hosted search for `web_search`, each only without an
  approval; sub-agents always. Approval policy is `untrusted`, so a command or patch asks first and the executor
  records it then (declining it when the record fails, whether Codex sends `item/started` before or after the
  approval), and a known-safe command or a search is recorded as it starts; a call joins the recorded set only after
  its start is recorded. Each key has its own CODEX_HOME, chosen by `keys.codex_home` alone:
  `%LOCALAPPDATA%\Clark\codex\<key id>` on Windows, beside Clark's config.json on NTFS, because the data folder
  is on exFAT here and exFAT has no ACLs; `<data>/codex/<key id>` elsewhere. It is restricted to the owner (icacls
  for the current user on Windows, mode 0700 elsewhere; a folder that cannot be restricted is removed), with Clark's
  `config.toml` rewritten at every start (no AGENTS.md, apps, plugins, goals, hooks, image generation, sleep,
  automations, computer use or browser use). The app-server's stderr goes to `app-server.log` there; the key
  travels over stdin only. Closing a session ends the app-server's input, kills it after a few seconds, and on
  Windows closes the job object it was put in at spawn, so commands unified exec left running end with it. The
  child's environment drops `OPENAI_*` and `CODEX_*` variables. A ChatGPT key's credential is that
  folder, not a keyring value: `codex login` writes `auth.json`, and Core then writes a `clark-signed-in` stamp; the key
  counts as signed in with both, and a live session reconnects when the stamp changes, not when Codex refreshes and
  rewrites its tokens. An API key stays in the keyring and is handed over at connect (`account/login/start`); the
  app-server holds it in memory only (`ephemeral` store). A failed turn becomes a limit, transient or context-full error
  for the key chain (spend caps and budgets are limits with no reset time); a cut turn is interrupted, then drained.
  Codex compacts its own thread near the context limit, which no setting turns off; Clark's transcript stays the record.
  `openai-codex-cli-bin` is pinned, because the thread fields used are experimental. Rejected: the `openai-codex` Python
  SDK (it answers server requests synchronously on its reader thread, stalling the stream while a tool runs); an
  isolated thread (no Codex built-ins at all), which would drop the sub-agents and search Claude keeps; API keys on
  `OpenAiProvider` (a fallback between kinds would change the tools mid-conversation).
- Rejected by the owner during the cleanup: removing Hosted Supabase mode; an Anthropic Messages API adapter; removing
  Core's warm-up cache; a bound on the Android outbox.
- Not decided yet: A1, one voice path (every STT and TTS in `voice`), waits for the owner's decision on measured
  first-sound latency.

## Prototype restorations (2026-12-18)

Spec: `2026-12-18-prototype-restorations-design.md`.

- **D-EM** (2026-12-18) MCP tools run only when pinned: `mcp_servers.tool_pins` holds, per tool, the SHA-256 of
  canonical JSON over its `name`, `title`, `description`, `inputSchema`, `outputSchema` and `annotations` (`tool_hash`;
  `_meta` left out). A tool without a pin or with another hash is left out of the model's tools and refused at the call,
  and the superior hears of it once per server, tool and hash in each process. Test on the Connections page marks each
  tool pinned, new or changed; accepting there pins the tools as the owner saw them (one that changed since is refused)
  and drops the pins of tools the server no longer lists. A server whose pins are null (one in use before pins) adopts
  every tool at its first listing (owner decision); a server added on the Connections page starts with none accepted. A
  new pin takes effect at once. Grants and approvals stay per server and hold no hash.
- **D-EQ** (2026-12-18) Settings: the Settings page (`settings.set`, D-FP) edits every raw setting no other page owns,
  each value checked against `kernel/settings_spec.SPEC` first (sanity bounds, not policy: D-Z). A key another page
  edits (`voice.*`, `notify.home`, `notify.places`, `devices.auth`, `compute`, `google.*`, `fcm`) is refused and that
  page named. `setting_set` raises `unknown setting <key>` for a key no migration seeded. Defaults live only in the seed
  rows. No Core tool edits settings.
- **D-ET** (2026-12-18) Formats: ingestion and the file parsers read `.txt .md .markdown .csv .tsv .json .log .yaml
  .yml .xml` as text (never parsed: no entity expansion, no new dependency), `.html .htm` without tags, scripts and
  styles (standard library `html.parser`), and `.pdf .docx .pptx .xlsx .hwpx`. A Drive `text/html` file is read as
  `.html`. Text is decoded as UTF-16 when it starts with a UTF-16 BOM, else UTF-8, CP949, then lossy UTF-8. A file
  refused before this rule as "No parser for ..." is read once after the upgrade.
- **D-EO** (2026-12-18) Core sees the system state (R3). `kernel/status.snapshot` is one read of the emergency stop,
  process heartbeats, unfinished tasks, pending approvals, failing events, unread error reports of every Agent, devices
  and the last backup; the read-only `system_status` tool returns it to Core, and to an Agent with `permissions.oversee`
  (D-GH). Each Core run's input starts with one stored system line, only when something needs attention (pending
  approvals, stalled tasks, failing events, unread error reports, the emergency stop on), for example `System: 2
  approvals waiting, 1 task stalled, emergency stop off.` It is a transcript item, not part of the bundle: a
  `claude_sdk` session that outlives the run reads only new items.
- **D-EP** (2026-12-18) One task at a time (R4). `task_cancel` closes a task and its open subtasks as failed
  ("Cancelled by the owner: <reason>"), denies their pending approvals and ends the run holding them (Core's run
  releases its other tasks, which run again). `task_note` adds an owner instruction to an unfinished task that is not
  Core's; a running task restarts with it. Retry opens a new task from a closed one, its body carrying the old title,
  result, body and the note; a closed task never reopens. The owner has Cancel, Note and Retry on the Agents page; Core
  has `task_tree` and `task_cancel` (refused when the task or any open subtask is Core's own: cancelling it would end
  the run making the call), and `task_cancel` may be listed in `permissions.approval`. An Agent with
  `permissions.oversee` = `team` may cancel its own team's tasks; the reason then starts with its slug (D-GH).

- **D-EN** (2026-12-18) Core may create Agents (`agent_add`) and edit the ones it created (`agent_edit`;
  `agents.created_by`), never itself or an owner-made Agent, and add or remove any route (`route_set`, `route_rm`,
  owner decision Q2). What it grants stays inside its own permissions: only the keys it knows, `bash` and `web` no
  higher, the memory level no higher, each list a subset, `paths` inside its own folders compared as written (`/` as
  `\`, case-folded, no `..`, on a segment boundary; `clark.common.files.under_as_written`, SQL `path_under`), `approval`
  holding every tool Core must itself ask for; an edit never drops an approval; a slug matches
  `^[a-z0-9][a-z0-9_-]*$`, so the workspace stays under `data/agents`. `kernel/agents.py` checks this and the SQL
  function `agent_define_core` checks it again; the Agents page writes Agents and routes through the same module. The
  owner who wants to approve each change lists the tools in Core's `permissions.approval`. Under the owner's decision
  Core may set or remove ANY route, so it can hand work to any Agent, including a higher-privilege owner-made one; the
  owner who does not want that lists `route_set`, `agent_add` and `agent_edit` in Core's `permissions.approval`. When
  the owner edits an Agent's permissions (the Agents page), `created_by` becomes `owner`, so Core can no longer edit an
  Agent the owner took over. A `model` Core writes names only `{provider, model}` (both non-empty strings; no
  `base_url`, no credential) or is Core's own; `device_paths` it grants stay within Core's own, per device and per path.
  `agent_define_core` raises `Core not found` when there is no Core row (the `human_channel` Agent), so no Agent is
  written without Core's rights to bound it. `path_under` and `under_as_written` hold nothing under an empty root (`''`,
  `\`): such a root permits no path.
- **D-ER** (2026-12-18) Memory editing tools (owner decision): `relation_add` (write; each entity found by type and
  name or alias, case-insensitive and not merged away, or created; without `memory_id` it writes the short memory
  "subject predicate object" with its extraction finished, `owner_statement` for the owner and `inference` for
  anyone else; with `memory_id` that memory's extraction must have finished; an identical relation is not added
  twice), `relation_rm` (delete; its memory stays), `entity_edit` (write; a rename keeps the old name as an alias and
  stores the new name's vector; a name or alias another unmerged entity of the same type has is refused: merge
  instead) and `entity_rm` (delete; entities merged into it go too) for Agents with memory `write` and external
  clients with the right. `memory_confirm` makes an active or contested fact `confirmed_fact`. It is Core's tool
  only, never listed to MCP clients: Core's model sees only `{id}`, and its handler adds the evidence, the newest
  owner message (typed or spoken) that the current run itself added to the transcript (`ToolContext.owner_messages(
  new=True)`; an origin that any segment of the session already held, such as an old parent task's, does not count),
  and refuses "the owner said nothing in this turn" without one: an approval-gated replay has no new owner message
  unless one arrived in the same run, and outside a run there is none; the SQL checks the message is the owner's. The
  owner also confirms on the Memory page (`mem.confirm`). Audit `relation.add`, `relation.rm`, `entity.edit`,
  `memory.confirm`. The memory loopback caller names itself in the request body, so a local process holding
  `mem.loopback_key` can claim to be the owner or Core (as before, D-CD); `confirm` widens what that key can do.
- **D-ES** (2026-12-18) A fact written from a document (`memory_content.source.uri`, not derived from it) gets one
  open `stale` review item (`contradictions`, no `memory_b`) when that document's content changes or the document is
  removed by any path; a move carries the uri along. The item changes no status; `memory_resolve` keeping the memory
  closes it and `memory_delete` retracts the memory. The memory bundle, `memory_conflicts` and the Memory page show it
  with its reason.

- **D-EV** (2026-12-18) Core decides an approval, including one Core itself requested, only on the owner's spoken
  answer. Core's `approval_decide` tool binds the newest spoken owner message of Core's current run.
  `approval_decide_voice` refuses it unless it is the owner's, spoken, newer than the request and at most 120 s old (`decided_via = 'voice'`,
  `evidence_message_id`, unique: one spoken answer decides one approval). Typed chat and an Agent's words never decide, and each refusal is audited
  (`approval.voice_refused`). `permissions.approval` may not list `approval_decide`. An approval still pending
  `notify.ladder_seconds` after it was asked gets one high report from Core (`message_content.approval_id`, unique).
  That report is due at once and climbs to voice or a call as D-CZ. It is marked read once the approval is decided
  by any path or its task closes. The evidence proves a fresh spoken utterance heard by the owner's device, not its
  speaker (the microphone may hear a TV or a bystander) and not its meaning: Core must hear a clear yes or no (the
  prompt rule). The report row holds the plain line, so the owner's chat shows it as is; the summary is fenced
  (`clark.common.text.fenced`, like `approvals_pending`) only where the text for Core is built, so Core reads it as
  data. Owner decisions.
- **D-EU** (2026-12-18) File tools on the laptop and the phone (R9): with `device`, a file tool runs on that device
  within its folders in `permissions.device_paths` (`{<device id>: [folders]}`); the device must also be in
  `permissions.devices` and advertise `files` (the phone only while All files access is granted). The folders travel
  in the request (`file_request` on device-link's `/ask`), and the answer's data never reaches a row. One Windows
  implementation, `clark.common.files`, serves Core, the `file_watch` trigger and the laptop app; the phone's
  `PhoneFiles` gives the same result data, and `contracts/device/file_cases.json` holds the confinement, root and glob
  cases both pass. `file_write` replaces an existing file only with `expected_sha256` equal to its current sha256
  (from `file_read`), on every device including the Main Computer (owner decision); `file_copy` never replaces
  anything; `file_search` matches names in every subfolder, case-folded. A change's request id is its effect key; a
  timeout leaves the outcome unknown (D-BQ). File results are never written to a device's on-disk outbox: they stay
  in memory, so a restart drops a result that was not yet acknowledged. One `file_read` page is capped by what `/ask`
  receives (8 MiB). Core grants `device_paths` to an Agent it creates only within its own (D-EN). Amends D-DG and
  D-DQ.
- **D-EW** (2026-12-19) A model learns the time from its input: every user and system item it is replayed
  (`segments.replay`) is led by `[YYYY-MM-DD Ddd HH:MM <zone>]`, the item's stored `created_at` in
  `schedules.default_timezone` (read once per run). Never the clock and never the system prompt, so a replayed prefix
  stays the same and every provider's prompt cache still matches; stored text is unchanged. Owner decision. Rejected:
  the time in the system prompt, a time tool, a separate owner zone setting. Design:
  `2026-12-19-current-time-design.md`.
- **D-EX** (2026-12-19) The UI is built function first: every screen wired to real data with default components,
  then the design phase (three mockups per screen, the owner's choice) on the working UI. Owner decision. Amends D-L
  and §11 and §14 step 9 of the master design. Design for D-EX to D-FD:
  `2026-12-19-ui-design.md`.
- **D-EY** (2026-12-19) Screens follow data ownership, not the Clark Prototype's pages: one conversation feed
  (messages, reports, errors, tool calls, approvals, voice) and the pages of D-FE. Connections are Google accounts and
  MCP servers only; built-in tool rights and file tool paths are Agent permissions; ingest paths are on Memory. Owner
  decision. Rejected: the Prototype's page layout; a shared folder registry (a data change).
- **D-EZ** (2026-12-19) A separate `ui-api` process serves the UI over a WebSocket on one listener, published by a
  tunnel route and reached directly by the Main Computer's own app; its ops are the CLI's logic, named after the
  commands, and call the SQL functions device-link already uses (`approval_decide`, `device_stop`). A write op
  answers `ok` and the watched view shows the change; tables that only grow are read by page, never watched. Each
  CLI command is removed with the page that replaces it, checked by a parity test; the `cli` package goes with its
  last command, `clark run` moves to the supervisor and the developer scripts stay. Owner decision. Rejected:
  extending device-link (a UI bug could stop device traffic); clients reading Supabase directly; a second,
  loopback-only listener for Main Computer only ops.
- **D-FA** (2026-12-19) Every operation works from every signed-in device: the Main Computer may be a cloud VM the
  owner does not sit at, and only installing Clark happens on the machine itself. Secret values are written sealed
  to a Main Computer key (X25519, HKDF, AES-GCM) so the Cloudflare edge never sees them, and audited without the
  value. Two values are read back, sealed to a key of the asking device: the backup key and a webhook trigger's
  secret. A restore runs as its own short-lived process started by `ui-api`; a local model is added from a path on
  the Main Computer or a URL; a ChatGPT key signs in with Codex's device code. The server has no lock check: the
  Android app asks for the unlock, as today. Owner decision. Rejected: secrets entered on the Main Computer only;
  operations that only the Main Computer's own app can do; refusing a locked Android device on the server.
- **D-FB** (2026-12-19) Google and MCP server sign-in from any device: the redirect is `ui-api`'s tunnel callback
  with a one-time `state`; the loopback redirects go. Owner decision.
- **D-FC** (2026-12-19) Both clients are Compose Multiplatform (Android and desktop JVM), so the design is
  implemented once: the shared UI and the desktop app are modules in `clients/ui`, built by the one Gradle build in
  `clients/android`. The Windows app is its own process and shares the device's session (D-FF). Owner decision, kept
  after a WebView study (`research/2026-12-19-webview-ui-study.md`, removed in the 2026-12-27 cleanup; in git history).
  Rejected: WinUI 3 with Jetpack Compose (two UI codebases); PySide6; one HTML UI in Android WebView and WebView2 (still
  a second process on Windows, no compiler check of the contract, the token in a page that renders others' text);
  `device` handing its token to the app (a listener in the process the UI must not disturb).
- **D-FD** (2026-12-19) Clark installs from one `.exe` and one `.apk` alone. The `.exe` bundles the desktop app,
  Clark's packages, `uv.lock` and `uv.exe`; its first run picks Main Computer or device only and runs setup locally
  (device only syncs `clark-windows` alone); it also updates and uninstalls. The install scripts go. Two owner steps
  stay outside: the tunnel route and the Google redirect URI. Owner decision. Rejected: a separate distribution
  spec; setup kept as `scripts\setup.cmd`.
- **D-FE** (2026-12-20) The pages are Home, Agents, Memory, Devices, Connections, Settings, in that order. Amends
  D-EY. Home (approved in the design phase) takes System → Status and the usage totals; Settings takes Models (keys,
  the ChatGPT sign-in, local models and compute, voice) and System's raw settings, audit and backup; Android's sign-in
  and permission guide is a Settings section. The emergency stop stays a control, not a page. Owner decision.
  Rejected: D-EY's Models and System pages (System → Settings and a Settings button were two entries to one set of
  values).
- **D-FF** (2026-12-21) The Windows app shares this computer's device session: one sign-in and one authenticator code
  sign in this computer and the app. Amends D-FC's own `ui.session`. `device` and `ui-token` refresh it under one file
  lock, each from the refresh token stored last. Owner decision. Rejected: two sessions (two codes at every sign-in);
  one code for two sign-ins (a reused TOTP code is refused by design).
- **D-FG** (2026-12-21) The chat window and the Windows shell take the prototype's values, over the approved boards
  where the two differ: the conversation column is 380 and fixed instead of 30 %, Wide/Medium/Compact layout modes
  return with the conversation folded below 1280, Markdown and LaTeX answers, Stop while Clark answers. Fonts are Inter
  with Pretendard for Hangul on both platforms. Every guard the prototype had is restored (keyboard insets, reading only
  while the owner can see the chat, Hangul composition, tapjacking, touch targets, reduced motion, accessibility)
  (`2026-12-21-ui-prototype-parity-design.md`). Owner decision. Rejected: the 30 % column (576 at 1920, 300 at 1000).
- **D-FH** (2026-12-21) The Agents page drew the Agents as a fan of light in the aurora. Replaced by the orbs of D-FQ.
- **D-FI** (2026-12-22) One marker starts one message to the owner and holds for every sentence, line break and paragraph
  after it, until a different marker or a tool call; the same marker again goes on with the same message. Owner report:
  Core was told to mark every sentence and each marker opened a row, so one utterance came out as several messages. The
  prompt now asks for one marker a message, and `spans.py` joins a repeated one in case the model still writes it.
  Messages stored before this stay split.
- **D-FJ** (2026-12-22) The chat window is the prototype's whole, on both platforms, to the composer's paddings. Clark
  keeps its own colour tokens, the header logo, the voice button, the approval card, and the talk and call cards. Those
  cards fold and unfold and hold what was said during them: the owner's spoken words and Clark's conversation answers;
  typed messages, the answers to those, and reports stay among the other messages. An open talk starts unfolded, a
  closed one folded. Owner decision. Supersedes D-FG where the two differ (parity spec §3.2 and §4 carry the changes).
  With it: a message written while Clark is out of reach waits in the chat and is sent when it returns, a refused one
  stays with Retry and Delete; the Critical tag, Mark read, the error and waiting cards leave the chat (the alarm on
  each device marks a critical report read, Home shows what waits).
- **D-FK** (2026-12-22) Refactoring after two independent reviews: the architecture stays; defects, leftovers and the
  untyped UI contract are worked on (`2026-12-22-refactoring-design.md`).
  Behaviour that changes: Core's unmarked text after its last tool call gets one reminder turn, also when an earlier
  span was marked; near duplicates with different dates are not merged (amends D-CF); a restore keeps the device
  sign-in this computer has; removing a device closes its open app connection at once; mute stops Windows speech
  recognition; opening the phone app starts its link again after a force stop.
- **D-FL** (2026-12-22) None of G1 to G11 of the refactoring design (its section 7) is done, whatever it recommends.
  Owner decision. What each would change or remove stays as it is.
- **D-FM** (2026-12-22) The Windows tray takes the prototype's design (board W-8A). The icon is the bare mark, white or,
  on a light taskbar, black. A click of either button opens Clark's own card above it in place of the system menu:
  state, Open Clark, Approvals, Emergency stop (Clear emergency stop first while it is on), Start at sign-in, Quit.
  Not taken from the prototype: Pause (the emergency stop does it) and Sign out (the app has none). Start at sign-in
  is turned off in `StartupApproved`, as Task Manager does it, so an update does not turn it back on. Owner decision.
  Amended 2026-12-23 (owner): the head of the conversation shows Clark's orb in place of the logo, in the state it has
  on the Agents page (dark while stopped or not known, the Problem look while Core is down), and the card has the same
  head, so it no longer counts the working Agents. The tray icon stays the mark.
- **D-FN** (2026-12-22) Imports point one way: no module or package of Clark imports itself through others, not even by
  an import inside a function, and `core/tests/test_dependency_boundaries.py` lists every package pair allowed (amends
  D-EA's layout). `clark.screen` knows nothing of `clark.device` (lock, screen and Core Audio state live in it, the
  overlay card is handed to it); nothing imports `clark.setup` (the Local stack's commands and `wsl.sh` are in
  `clark.external`, the voice files' pins in `clark.voice.models`); `clark run` is `clark.supervisor.cli`.
  Amended 2026-12-23: `ui_api` may import `providers`, for the providers' own model lists (D-FQ).
- **D-FO** (2026-12-22) The UI shows a state only from evidence, and a control reaches the running work
  (`2026-12-22-ui-truth-design.md`, section 2). Owner decisions: an
  emergency stop without a connection is kept, sent on connecting and shown as not confirmed; the reports notification
  opens the conversation and marks nothing read (the queued `read` of D-DT goes); Confirm and Call back make Clark speak
  first about that alarm or call; each named place has a switch for spoken reports, off by default; waveforms show the
  real level; a complete message is revealed almost at once; one point in Memory is one memory; the phone turns Agents
  on and off; Merge is named Keep this one; no move from Local to Hosted; waiting messages are stored on the device.
- **D-FP** (2026-12-22) Settings is ordered by what a setting is for, not by what stores it (boards W-60a, A-60a): Models
  (Accounts and keys, Local models), Talking with you (Voice, Calls and alerts), Working (Memory, Tasks), System (Backup,
  History), with a search over their names. Every `settings_spec.SPEC` key has a labelled control with its unit that
  saves when it is left; the raw JSON list and "Edit on" links go (amends D-FE; D-EQ's checks and owners stay in
  `settings.set`). Keys and voice providers are put in order by dragging a grip or with the arrow keys. On Windows the
  page is one card of the window's height. View `settings` carries the values and whether a home is set; op
  `calendar.list` names the calendars for `notify.busy_calendars`; `audit.page` filters by several action prefixes.
  Owner decision. Rejected: by the path of a request (W-60b), by kind (W-60c), a "Move up" button.
- **D-FQ** (2026-12-22) Each provider's model list is read live by `ui-api` (start, hourly, 5 minutes after a failed
  read, on a key change, on Refresh), is the union over the usable keys, and no list is written into the code. An Agent
  whose model left a provider's whole list waits until the owner picks another or it is back; OpenAI's (Codex) and
  Claude Code's lists never say so (`2026-12-22-agents-orb-design.md`).
  The Agents page on Windows shows the Agents as orbs in two tiers around Clark, with a branch only for a route that
  exists. A task and its sessions are one tab. An Agent's model is picked in its Model tab. Computer Use and Phone Use
  are named Device Use. This replaces the fan of D-FH.
  Amended 2026-12-30: 26 places beside Clark, not 18, since the thirteen native Agents (D-GH) filled them and the page
  fell back to cards. The last eight stand in the gaps and are used only past 18; past 26 the cards still show.
- **D-FR** (2026-12-22) The Connections page is one list of Google accounts and MCP servers with everything about the
  picked one beside it (Windows) or behind it (phone)
  (`2026-12-22-connections-design.md`). Owner decisions: what an
  Agent may use is set only on the Agent's page; removing asks once, without typing the name. Keys are only for servers on
  the Main PC, since Clark signs in to a server on the web and sends it no key. A server being added is stored with no
  tool accepted from its first test on, and removed when the form is left. A changed address forgets the old one's sign-in.
  Each OAuth entry in the keyring names the address it is for and is not used for another. A pin keeps the tool's whole
  definition as lines: a changed tool shows each line that went and came, and one whose difference cannot be shown cannot
  be accepted. Characters that show nothing are written out. A new tool shows its description, inputs, outputs and
  hints; one without a definition to show cannot be accepted. (Decided by the orchestrating session on 2026-12-23 while
  the owner was away; the owner still has to confirm it.) A server that lists no tools cannot be added. An accepted
  tool can be used at once, also in a run under way (amends D-EM). A server that
  is down is tried again when a run begins, and no run waits for it. An account that is connected
  already is not added again, since that sign-in would lose the scopes of its roles: it is renewed on its page.
- **D-FS** (2026-12-23) The Devices page draws each device as what it is, with what Clark does on it on its screen, and one
  panel under them for the picked device, Places, Credentials, Recipes and All sessions
  (`2026-12-22-devices-design.md`; boards W-40b, A-40b). Owner decisions:
  the page keeps all of its content; who may use a device is set only on the Agent's page. Stop ends one device session,
  not its task. A session stores the names of the elements it acted on, so its steps can be read. Rejected: one device at
  a time (W-40a), a record of activity by device (W-40c).
- **D-FT** (2026-12-22) The Memory page is a map (boards W-30a, A-30a;
  `2026-12-22-memory-map-design.md`): a point per memory around whom
  it is about, a thin line per relation, all of them before anything is picked and only some of the names. What is picked
  opens in a panel beside it, on the phone in a sheet under it; the pages for search, review, problems, sources and
  clients go. `memory.cloud` carries everyone, not ten. A memory about several has a point at each. Owner decision.
  Rejected: a notebook (W-30b), a record (W-30c).
- **D-FU** (2026-12-23) One kit and one set of tokens for every page (boards 02, 03 and 04;
  `2026-12-23-ui-consistency-design.md`). A field is 36 high,
  40 on the phone, and has a 2 px white border while it is typed in; blue is for selected text only. A button is 30, 26
  in a list's row; on the phone 40, and 48 for a screen's one main button. A page title is 18, a card title 13 Medium in
  the text colour. Remove is red text in a row, a red outline for the whole page's thing, solid red where it confirms.
  Green means works now, amber waits for the owner or is limited, red failed, grey everything else. The phone's Agent
  tabs follow Windows' order. `DesignTokensTest` compares `tokens.json` with the theme and stops a new typed colour,
  size or corner. Owner decision; amends the field, title and button sizes of the boards approved before.
- **D-FV** (2026-12-23) The phone's composer is Windows' composer: one card, the text at its top left, the round button
  30 (touched in 48). Its own one put the text in the middle of a 48 box and drew a 48 button. The text stays 15, as the
  phone's messages; Enter still adds a line there. Owner decision; amends D-FJ for the phone.
- **D-FW** (2026-12-23) Safety gaps closed after the comparison with the Prototype. Owner instruction: fix them; the
  choices below are the implementation's.
  - Computer Use and Phone Use never operate Clark's own windows or app: an approval must be the owner's. The device
    refuses the action (`WindowRefused`, "Clark will not ... its own window/app"), whatever the model asked. On the phone
    Approve and Decline on a notification do nothing while Clark controls it.
  - A device lets go by itself after `CONTROL_SILENT_SECONDS` (330) without a message from its controller: longer than
    the controller's own idle release (`DEVICE_IDLE_SECONDS`), so it only acts when the controller is gone.
  - A call the owner approved is not cut by the owner's next words (typed, spoken, an answered call): they wait until it
    ended, so its effect is known. The emergency stop, the owner's Stop, a lost task and a restart still cut it.
  - The emergency stop also stops memory extraction: a model call under way is cut, its rows are free and unmarked, and
    nothing starts until it is cleared. Embedding goes on: it is local and acts on nothing.
  - Tokens of memory extraction (no Agent) and of the device loop and `device_look` (the task's) are in `usage`.
  - A changed set of tools replaces the live claude_sdk and codex session at the next turn, from Clark's transcript:
    D-FR's "can be used at once" was not true for them. A wait for a model limit ends when a key can serve again.
  - The phone screens that take a key or password are kept out of screenshots (FLAG_SECURE), as sign-in was.
- **D-FX** (2026-12-23) The phone itself tells when the Main Computer is silent, as the Prototype did: "Can't reach the
  Main PC" once no attempt of the link was answered for 5 minutes while the phone had working internet; gone with the next
  answer. Core's own "not responding" comes from the Main Computer, so it cannot tell this. One alarm wakes a sleeping
  phone to check; a connection that dies without a packet while the phone sleeps is noticed only when it next wakes.
  Owner instruction.
- **D-FY** (2026-12-23) Every key shows what it used of its 5 hours, week and month, in percent. A subscription's comes
  from its provider: ChatGPT's from Codex's app-server, Claude's from the limits that come with each turn, since a
  setup-token token may not ask for them; Check now on it therefore sends one very short message. An API key's is counted
  by Clark, in dollars, characters (ElevenLabs) or hours (Azure), against budgets the owner sets with the time of the next
  refresh. The amounts are the owner's own numbers, not a provider's limits, and the counts can differ from the bill
  (`environment.md`, Provider keys). A budget stops nothing. Prices come once a day from models.dev, a third party's
  list; a model it does not price is named, not counted as free. The page no longer takes a new value for a key: remove
  it and add it again. Owner decision; amends D-DY.
- **D-FZ** (2026-12-23) On Windows the everyday notifications are Windows' own toasts, as in the Prototype: new reports,
  the ring, a missed call, approvals, Core not responding, the emergency stop. They follow Windows' Do Not Disturb and
  stay in its notification center. The app draws only what a toast cannot do: a critical report (the whole screen, Do Not
  Disturb or not), the call window and talk pill (live sound), the control notice (control starts only once it is on
  screen). An approval's toast has no Approve: a click opens the app at it, where the owner checks are (amends D-DT for
  Windows). While the owner is in the app's window no reports toast is drawn. A critical report holds the ring back
  until it is read. Owner decision. Rejected: every card drawn by the app (boards W-80, W-86), which ignored Do Not
  Disturb. Amended 2026-12-26 (owner report): the control notice is the app's card on the Main Computer too, where
  `computer-use` takes control and had shown a toast; it reaches the app over a connection of its own. Superseded by D-GF
  for who draws the everyday notifications; its other rules stand.
- **D-GA** (2026-12-23) The Galaxy Watch8 is a Clark device of its own (platform `wear`, a second flavor of the phone
  app; `2026-12-23-galaxy-watch-design.md`). Not tried on the
  owner's watch yet. Owner decisions: stress is left out (Samsung gives no app the number); the whole talk, microphone
  included, moves to the device with the earphones; the link stays open all day; Knock knock (the wrist bent twice with a
  clenched fist) opens Clark, since two fists can only open the list of apps; the watch app is the talk and Settings, no
  more screens; blood pressure only as far as Health Connect has it (Clark can read a measurement, not start one).
  Decided by the orchestrating session while building:
  - A watch that is not worn never says where the owner is: one charging at home would open the voice gate.
  - A device known to be elsewhere than the worn watch counts for no spoken report or moved talk: the gate judged the
    watch's place.
  - Taking the watch off ends Device Use on the watch itself: at once, without polling.
  - A health event names kind, threshold and time, not the value: "Delete all health data" could not delete it there.
  - A health trigger fires only for a run that starts after it was made or enabled again (steps: at once): the design
    says "on the crossing only".
  - "Delete all health data" deletes the samples only, and the button says so: an Agent's replies cannot be cleaned. It
    also refuses what a device sends again from before, else a phone restart brings the last 7 days back.
  - What a talk is about never travels in an intent on the watch: any app can start the exported talk screen.
  - Any app on the watch can open the talk screen, and so a visible talk: the launcher, the assistant and Knock knock
    need it exported, and the talk ends when the screen is left.
  - Only the owner opens the microphone: for 3 s after one of Clark's actions an opening starts no talk, and Clark does
    not open its own app there.
  - A watch just added starts no talk by itself: the microphone never opens without an act on that device.
  - The phone says when a new watch is signed in but could not start its link: otherwise it would not ring unnoticed.
  - A ring goes on when the link is lost, and a palm does not silence it: it rings until answered or rung out.
  - The double pinch stays on the ring screen although this watch delivers no gesture to apps: a few idle lines.
  - The talk's headset microphone is chosen when the talk opens and kept: switching would cost a gap.
  - The watch's Health switch does not stop the wrist sensor: worn is no health value, and place and Device Use need it.
  - The phone offers `health` only with background reading and one kind: without it a read can look like deletion.
  - The owner's hold after a take-back outlives a dark watch screen, which comes seconds after any touch.
  - Device Use refused for a ring or an alarm is `busy`, sets no hold and is not told as the owner's take-back.
- **D-GB** (2026-12-24) Core has a system prompt: the Clark Prototype's Core prompt, rewritten for this Clark (migration
  `20261224000200`). It is stored in `agents.system_prompt`, so the owner reads and edits it on the Agents page; the
  migration fills only an empty one, and the marker rules stay in code (`CORE_MARKERS`). Kept: the voice (Korean, short
  -습니다 reports), doing the work before telling, answering first, when to report, memory and work rules. Changed: the
  markers and `task_split` replace `report_assess`, `no_reply` and `agent_delegate`; no built-in Agents are named; a
  work rule is a memory that starts with "Work rule:", followed only when the owner or Core wrote it (the `writers`
  filter: Agents and clients write memories too), and only one in the owner's words stands in for asking; a trigger's
  purpose is stored in memory (a trigger's `note` now carries it with each event); work that ends in a later run is told
  in one sentence. Dropped: the 15-minute floor for triggers (a limit the owner did not ask for, §12.2) and session
  rotation (code does it). Rejected: the prompt as a code constant (the owner could neither see nor edit it).
- **D-GC** (2026-12-24) Every memory says what it is about, where it came from and who may see it (migration
  `20261224000300`; the lists are in `data-model.md`, `memory/server/contracts.py` and the CHECK constraints, and a test
  compares them). Text with a CHECK, as every closed list here, not a Postgres enum type. **Category:** an Agent must give
  one; the owner's app and external clients may leave it out (`uncategorized`), and the extractor then fills it. Only the
  owner and Core make a `rule`, never from `external_info`, so `categories: ["rule"]` finds the rules alone; the "Work
  rule:" prefix of D-GB still makes one. **Source:** the `memory` process reads it from the caller and the task it writes
  in (the owner's message, another Agent's, or the event's trigger kind), so a model cannot claim a source.
  **Sensitivity:** `sensitive` by default for health and finance. `permissions.memory_sensitivity` is the highest an
  Agent sees; absent means no limit, as an absent `memory` means write, so no installed Agent changes; a wrong value sees
  `normal` only. To a limited Agent a hidden memory does not exist: not in search, lists, entities, review pairs or the
  bundle, and its id is "not found". **Entity types** are a closed list; other spellings were mapped or became `other`,
  each change audited. **Extraction** drops an item that does not fit and logs its kind, position and reason (never
  memory text) instead of failing the answer: on 2026-12-24 one relation to an unknown ref failed a memory again and
  again. An answer that is not JSON, or a document without a description, still fails. **Backfill** says only what the
  rows prove: chunks, derived memories and work rules; the rest stays `uncategorized`, `normal` and without a source.
  Rejected: guessing old categories by keywords, a `semantic` default.
- **D-GD** (2026-12-26) Clark has its own browser, so that an Agent works on the web without the owner's screen
  (Device Use) and later payments have a place to go. Owner decisions: the installed Chrome (else Edge) with a profile
  that stays, never headless (KAIST's Dooray cuts headless Chrome off) and with no disguised user agent; stored
  credentials are typed by name, and no password or code reaches a model, a tool result or a log; two-step sign-ins are
  D-GE's; HTML reports show in the Windows app; no list of sites for each Agent and no approval before a submit or a
  payment for now (`permissions.approval` can still list `browser_click`). Decided while building:
  - One process, `browser` (127.0.0.1:56339, `control.key`), drives Chrome with Playwright over a pipe. Rejected: a
    remote-debugging port (any program on the computer could drive the signed-in browser); one browser for each Agent (a sign-in and a Duo prompt for each). Not a port of 56341-56349: Windows had reserved 56341-56440 (WinError 10013 for
    any program), and 56339 lies between ports Clark already holds.
  - A new switch, `permissions.browser`, off by default: `web` only reads public pages, this acts with the owner's
    sign-ins. The sign-ins are shared by every Agent that has it; tabs are not.
  - The window is off the screen, not minimized (a minimized one gives the page a 157 by 25 window), and tabs open in
    the background. Chrome takes the focus for a moment when it starts and when
    a page itself opens a tab.
  - It is kept out of the taskbar and Alt+Tab as well (owner report 2026-12-27: a Chrome window with nothing in it
    stood in the taskbar the whole time Clark's browser ran). To the shell an off-screen window is an ordinary one, so
    it gets a button; its picture is blank because nothing of it is on a screen. Clark puts `WS_EX_TOOLWINDOW` on
    Chrome's own windows (`taskbar`, by process; the window is found through `SystemInfo.getProcessInfo`) while they
    are away, and takes it off again when the owner's own step brings one to the front, so they can find it and Alt+Tab
    to it. The window stays visible, normal and its own size: the page is told nothing (`visibilityState` stays
    "visible"), so neither the real profile nor the look of an ordinary Chrome changes, and the app's Browser page goes
    on showing the tabs (it is Chrome's screencast, not the screen). The button still shows for the moment between
    Chrome's start and the first placing. Rejected: the new headless mode (the owner's decision is never headless:
    Dooray cuts it off, and a page can tell); hiding the window with `ShowWindow` (the page would go hidden); closing
    the window between operations (the tabs and the sign-in state go with it).
  - Clark's Chrome looks like the owner's ordinary Chrome (owner instructions 2026-12-26, which replace "Playwright's
    automation flag stays": Southwest and Google Flights refused their searches). Playwright starts it with none of its
    own switches (`ignore_default_args`, `--enable-automation` among them) and with
    `--disable-blink-features=AutomationControlled` (the pipe alone sets `navigator.webdriver`; the switch puts Chrome's
    "unsupported command-line flag" bar on the window). The user agent stays Chrome's own, and Chrome's PDF viewer is on
    (its plugins are what a page sees; a profile from before loses `always_open_pdf_externally`): a PDF a tab shows is
    offered to the Agent as a download, fetched again with the tab's cookies. Clicks and keys come with short random
    pauses; before a click the pointer moves to a random point of the element along a bent path, slow at both ends
    (owner instruction 2026-12-26); a text of up to 200 characters is typed key by key. Tried and dropped: Chrome started on its own and joined
    over the DevTools port (the same result on bot.sannysoft.com and browserscan.net, and a port any program could use).
    Not the owner's everyday profile: it is locked while the owner's Chrome runs.
  - A password goes only into a password field of an https page (the field's own frame) on one of the credential's
    sites. Values Clark typed, and what any password or code field holds, are taken out of snapshots, addresses, errors
    and pictures. No tool runs JavaScript: it could read a field.
  - Only public http and https addresses, as `web_fetch` (D-DW).
  - The Browser page (board W-45, owner decisions 2026-12-26; Windows only, between Devices and Connections): tabs like a
    browser's, the top bar in hairlines without fill or colour. The owner's own tabs and the reports are Windows' WebView2
    through SWT, child windows over the app's drawing, so they hide while a dialog is up or the pages move; their
    profile is apart from Clark's browser, so they share no sign-in with it. Rejected: JCEF (over 100 MB in the setup);
    JavaFX WebView (an old WebKit); a Chrome `--app` window (not Clark's).
  - An Agent's tab there is Chrome's own screencast of the window off the screen, and the owner's pointer and keys go back. The
    `browser` process is the app's peer on the overlay channel (its handshake), so the app needs no `control.key`. The
    pictures and what is typed go to no model, tool result or log. While a tab is watched, its height follows the page.
  - A sign-in the owner makes by hand on that page may be kept as a credential (board W-45b, owner decision 2026-12-26):
    a bar under the address asks once the page wants no password or code any more (a page that asks for the password again
    refused the last one, which is dropped). Core answers only new, changed or same (`cred.signin`), and nothing is stored
    before the owner's Save (`cred.signin_save`): for the host that took the password alone, and for the Agent whose tab it
    was; from the owner's own tab, for no Agent. The values go to the app over the overlay channel and to Core sealed, and to
    no model, tool result or log. "Never for this site" is kept in the app's `ui.json` (`browser.never_save`). In the
    owner's own tabs only the page itself is watched, not a frame of another site.
  - The owner's step shows on that page and brings the app to the front; without the app, Chrome's own window as before.
  - A report is served to its tab from 127.0.0.1 below a random path: a page opened as a file names no Referer, and
    OpenStreetMap answers it with a "blocked" picture. The server refuses what a script would read. A report that names
    `file:` addresses itself still opens as a file (without such maps).
- **D-GE** (2026-12-26) Clark finishes two-step sign-ins itself, on any site or app (replaces D-GD's "a two-step prompt
  is the owner's own"). Owner decision, after a KAIST sign-in stopped with the mailed code in hand and 2:47 left: Clark
  types sent codes and taps approvals in phone apps; a method that needs the owner (a fingerprint, a passkey) is used only
  when the page or app offers no other, such as a second password. Accepted cost: one Agent holding a credential and the
  mail or phone has both factors.
  - A sent code is the part `code` of every credential, so it goes only to that credential's sites and apps. Clark reads it
    (`agent/codes.py`) from the Agent's own permitted Gmail accounts and phone notifications, at most 5 minutes old, and
    waits up to 60 s; a code works once, and codes of two services at once stop until the Agent names the service. The model,
    results and logs never get the value. To a device it is sent as `totp`, the same kind of field, so no app changes.
  - A second password or PIN is its own credential (`kaist-pin`, bound to the app or site), not a new part: no change to the
    table or the pages.
  - An approval is an ordinary `device_task` on the phone while the page waits. It is given only for a sign-in Clark
    started, with the same service and number; this is a rule in the prompt, not a check in code.
  - Rejected: code for each site (KAIST needs none: its credential lists `kaist.ac.kr`); handing the code to the model as
    text (any page could then ask for it).
  - Open: Android 15 and later can hide codes in notifications from other apps. Then the text message gives nothing, Clark
    says so and takes another method. Not yet seen on the owner's phone.
- **D-GF** (2026-12-26) On Windows Clark draws every notification itself, and they act like Windows' own: at the corner
  in Windows 11's place and size, for as long as Windows keeps one up (5 s unless the owner changed it; the time stands
  still under the pointer), then pulled into Clark's tray icon, which keeps a red dot. A click on the icon opens the
  list above its menu; what has been in the open list is read, and the dot goes. × removes one. At most three stand at
  the corner; an older one goes to the tray. Which notifications there are, their sounds and what is silent stay as
  D-FZ and `toasts_for` have them. The control notice and a critical report never go to the tray. While Windows' Do Not
  Disturb is on or a full-screen app, game or presentation runs, a new notification goes to the tray at once, without
  a card or a sound, and a call rings there silently, as before; a critical report and the control notice still show.
  While the Clark app does not run they are Windows' toasts again: nothing else could draw them. Owner decision;
  supersedes D-FZ's native toasts. Rejected: the old boards' behaviour, which ignored Do Not Disturb.
- **D-GG** (2026-12-26) A place is marked on a map: a click or tap puts the pin, its latitude and longitude are what is
  stored, and they are only shown, no longer typed. Add and Edit open the same map (boards W-40d, A-40d; a dialog on
  Windows, a screen of its own on the phone) with the radius round the pin and the other places on it. The op and what
  is stored stay as they were. Owner decision.
  - The map is OpenStreetMap's own raster tiles, drawn dark by the app (`PlaceMap.kt`, `MapTiles.kt`): no key, no account,
    no new library, one code for both apps. The tile policy is kept: a User-Agent of Clark's own, a disk cache that follows
    the server's headers, only the tiles on screen, "© OpenStreetMap contributors" on the map.
  - The server learns which area was looked at and the network address, never a place's name or coordinates.
  - Open: the policy promises no availability. If the server refuses Clark, `MapTiles`' address is the one line to change.
  - Not built: a search for an address (it would need a geocoder).
- **D-GH** (2026-12-28) Clark has a tree of Agents. `agents.parent_id` names the superior. Work and messages pass
  between a parent and its child without a route (`agent_reaches`); the route table holds the rest. An Agent's error
  reports and notices go to its nearest superior that is on (`agent_superior`), a backlog of untaken events included,
  so Core hears only what a director lets through; only the undeliverable result of a task the owner started goes to
  Core past the superiors. An error report nobody took in counts in Core's attention line, whoever it is for. A task
  that an error or a notice started and that ends without a result is reported one level up. A subtask for an Agent
  that is switched off is refused, Core's too, since nobody would do it; a message is sent, and the sender hears that
  it waits. With no parent, error reports and notices go to Core and nothing else changes: for messages and work such
  an Agent still needs a route to and from Core, unlike one whose parent is Core. A task an error or a notice started
  sends no result back. `permissions.oversee` lets an Agent see and cancel its own team's work (`team`) or read
  everything (`all`, with the audit's `work_report`; [data-model.md](data-model.md) says what it counts); Core cannot
  grant it. A `team` cancel is refused when an open task under it belongs to an Agent outside the team. A subtask may
  be at most 12 levels deep. Owner decision.
  - Thirteen Agents and three groups are native: a migration seeds them once, switched off, with Core's model (a fresh
    install has none yet, so the owner sets the models). Routes and group managers go only to the Agents it seeded; an
    owner's Agent with the same slug is left alone. They hold nothing that fits only one owner; devices, accounts,
    sign-ins, servers and folders are granted on the Agents page. A native whose parent's slug the owner already uses
    hangs under that Agent.
  - System Manager also audits every Agent weekly, its own superior included, and sends that report straight to Core.
    It proposes; the owner approves. Open: it has a shell and reads samples of outside text (random, short, fenced).
  - Rejected: an Auditor of its own; System Manager directly under Core; an Agent for one owner's exchange year.

## Night work (2026-12-29)

Made by Claude on `night/integration`, which is merged into `main`.

- **D-GI** (2026-12-29) Tool calls of one model answer run at once when each tool only reads and shares no state
  (`providers.base.PARALLEL`, and an MCP tool its server marks read-only); every other call runs alone, in its place.
  `effect=False` alone does not qualify: `browser_open` moves the page and `task_done` ends the run. All starts of a
  group are recorded before any result, and a replayed transcript puts each result right after its call. Clark's `bash`
  keeps at most the last 256 KiB of a longer output in its result; the whole output goes to `.clark-output` in the
  workspace. When every model entry failed without a reset time, a conversation waits 30 s, doubling to 5 min, and
  starts over at 30 s once a model answers.
- **D-GJ** (2026-12-29) Every path of the voice port but `/alive` (`/core`, `/device/<id>`) requires `X-Clark-Key`
  (keyring `control.key`) at the handshake, as computer-use, browser and `/control` do; a refused handshake is a 401,
  so the real Core stays connected and Core's link backs off. Core and device-link's relay send it. Local STT starts
  Whisper 96 ms into a pause, beside the pause clock and Smart Turn, and drops the text when speech goes on: a wasted
  decode per mid-speech pause buys about 0.2 s at every turn's end. A Korean sentence end (다, 요, 죠, 까, 네 and its mark)
  is spoken at once instead of waiting for the next character, except inside an open quote or bracket.
- **D-GK** (2026-12-29) The memory process runs the reranker and the CPU and GPU embedder on the OpenVINO model itself,
  not through openvino.genai's pipelines: a GPU makes kernels for every new input shape, so texts go in groups whose
  token count is rounded up to 64 (8 on the CPU). The NPU keeps genai's fixed shapes. An extraction's "supersedes"
  holds only against an earlier memory (by valid_from when both have one and they differ, else by when each was
  written); otherwise it is a conflict for the owner's review.
- **D-GL** (2026-12-29) An action in Clark's browser waits for the requests it made, not for Playwright's
  "networkidle", which held every step on a polling page for 3 s and missed a request made after the page had rested.
  On a page over 4,000 characters the answer to a click, key, text, scroll, upload or dialog is the snapshot's changed
  lines below the ones they stand under; an open, a read and a page that changed by half are given whole. Both
  snapshots are redacted before they are compared. Rejected: the whole page each time (30,000 characters for one
  changed line, and nothing of a change past them).
- **D-GM** (2026-12-29) Device control says and waits once. The final settle of a batch continues the quiet its last
  action's settle already saw (300 ms since the last action or event, not 150 + 300) while the same window is watched.
  The model's screen text leaves out a text leaf that only repeats its parent's name, and an open model session gets
  earlier steps as outcomes only, since the actions are its own earlier answers; a renewed session still gets the full
  history. The local control link is not compressed. Closing a session row and setting the owner's hold are retried
  without a cap, from 1 s doubling to 60 s; the read that hears the owner's stop doubles to 5 s. A control session
  belongs to one device connection: a newer connection ends it at once, and nothing of it is sent on the next link.
  Rejected: dropping off-screen elements (they can be invoked without scrolling); removing old screens from the
  transcript (it breaks prompt caching and provider-held sessions).
- **D-GN** (2026-12-29) An MCP server that ended between calls is connected again without a report. An HTTP 404 to a
  request that names a session means the server no longer has it and did not run the call, so the call is made once
  more in a new session; any other lost call is reported and not repeated, since its effect is unknown. A stdio server
  found dead at a run's start is started then. A failed Gmail read is tried again every 30 s, as a Calendar sync is.
  Rejected: repeating every lost call (it could act twice).
- **D-GO** (2026-12-29) ui-api reads what does not depend on each other together. Watches of one view and the same
  arguments that one change woke share one read; a read that began before the last change is never shared, and a new
  watch reads for itself. Home keeps the usage rows it has read and asks only for newer ones, going back ten minutes
  from the newest for rows stored late; rows of a removed Agent are left out. The app's reload leaves the old socket
  and connects at once, because after sleep a dead socket can take long to say it closed. Clark's Android recognition
  service answers every request with ERROR_CLIENT. Rejected: a time limit on the voice gate in the status view (it
  needs the owner's decision).
- **D-GP** (2026-12-29) Clark's database is reached with the service role only: `anon` and `authenticated` hold no
  privilege on any table, view or sequence in `public`, now or by default, besides RLS without policies
  (`table_privileges_test.sql`). A judgment between two memories of which one is superseded is ignored, and a near
  duplicate replaces the older memory by itself only when both name the same numbers and single capitals in the same
  order; otherwise the pair waits in Review. A request to the local stack with a body of 14 KiB or more uses a new
  connection, because wslrelay.exe passes it on in 16 KiB parts and a used connection delays the last ACK by 40 ms.
  `scripts/test_stack.py` lowers the CPU weight of clark-test's containers and turns off `synchronous_commit` in its
  database, and changes nothing when a container it finds is not clark-test's. A test lock whose pid belongs to a
  process started after the lock was written is stale.
- **D-GQ** (2026-12-29) The supervisor restarts a process 1 s after it exits and doubles the delay, up to 30 s, while
  its runs stay shorter than 30 s; a longer run or a clean exit starts over at 1 s, and no count ends the restarts
  (D-Z). An exception no code caught, in the main thread, another thread, asyncio or a finalizer, goes to the process's
  own log with its type and stack but never its text, which can quote a message or a secret; native crashes leave their
  stacks through faulthandler. Nothing is sent off the computer. A log rotation Windows refuses because another program
  holds a file is postponed and the lines go on in the current file. Rejected: a restart limit (D-Z); Sentry or another
  service (personal data); a queue and a thread for log writes (a line costs about 15 µs).
- **D-GR** (2026-12-29) In Local mode the supervisor watches the drive that holds the database: a flushed 4 KB write
  every 10 s. One that takes 5 s or more is logged at once, stands in `system_status` and for an hour in Core's
  attention line, and opens one error report to Core per slow spell, which asks the owner to look for the cause before
  a restart hides it. It restarts nothing: the database is not what is slow. The time is counted in ticks, so a sleeping
  computer is no slow disk. Owner's request. Not built: a mark of its own on Home (it needs an approved board); the
  waiting card shows the report until Core takes it in.
- **D-GS** (2026-12-29) Chrome in Clark's browser makes every connection through a SOCKS5 proxy in the browser process,
  on 127.0.0.1 and a random port. It resolves the host once by `web_guard`'s rules and connects to the address it
  checked, so nothing a page does (images, scripts, frames, redirects, WebSockets, workers, popups, a DNS answer that
  changes) reaches the owner's machines and networks. WebRTC's UDP, which no proxy carries, is off. Consequences:
  Windows' own proxy setting is not used (a warning in the log), and a site that talks to a program on 127.0.0.1, as
  Korean banks' security modules do, does not work here. Rejected: Playwright's `route` (it does not see redirect hops,
  resolves apart from Chrome, and turns the HTTP cache off); an HTTP proxy (HTTP to parse, for nothing more).
- **D-GT** (2026-12-29) A stdio MCP server the owner names in the setting `mcp.shared` (a list, empty as installed)
  runs once, in the process `mcp-host` (127.0.0.1:56334, `X-Clark-Key` = `control.key`), and each Agent has its own MCP
  session with it over a WebSocket. The supervisor runs `mcp-host` only while the list is not empty. Permissions,
  approvals and tool pins stay in the Agent's process; the host is asked for a name only and reads the command and the
  keyring values itself, and Agents share a process only when name, command, arguments and values are all the same. A
  server or a host that ends is the Agent's "stopped answering" of D-GN: reported, connected again at the next call or
  run, and no call is repeated. Sharing is the owner's choice because a server that keeps something of one caller for
  the next would mix the Agents, and Clark cannot see that. Rejected: sharing by default; streamable HTTP between Agent
  and host (its silence timeout would cut a slow stdio call, and a dead Agent's session would stay open).
- **D-GU** (2026-12-29) ui-api sends a watched view whole once and then as patches: edits that name a place and set,
  drop, append to or splice what is there. One mechanism serves every view, the chat feed too, so a streaming answer
  costs its new words and not its whole text each time. ui-api offers it in `welcome` and an app asks with the message
  `patches`; a field in `watch` would make an older ui-api close the connection. Core applies each patch itself first
  and sends the whole view when the result is not the same to the letter or the patch is not a quarter shorter. A patch
  says how many messages came before it; an app that counted another number, or whose data the edits do not fit, drops
  it and watches anew. An app that does not ask gets whole views and feed increments as before. Rejected: a JSON Patch
  library (a new dependency, and it has no append for text).
- **D-GV** (2026-12-29) A document's extraction asks the model for two sections at a time (`SECTIONS_AT_ONCE`); the
  answers are merged in the document's order and stored in one apply, so the result does not depend on which call ends
  first. After a failed section no further call starts, and one under way ends before the document is marked. The
  models' limit takes precedence over another section's failure: the document stays unmarked. Memories are still
  extracted one at a time, because each one's request holds the entities and neighbours that the ones before it left.
- **D-GW** (2026-12-29) `ruff format` lays out every Python file, at 120 columns, and the gate fails on a file it would
  change. No `# fmt: skip`: hand-made alignment had spread to 2,600 places and no two files wrapped alike. Comments and
  docstrings hold the same 120 (`W505`); a long string does not, because it is content (tool descriptions, prompts). A
  comment stands on its statement's line when both fit, else above it. The one commit that reformatted everything is
  in `.git-blame-ignore-revs`. Not covered: SQL. Kotlin: D-GX.
- **D-GX** (2026-12-29, the owner chose the tool) `ktfmt` 0.64 lays out every Kotlin file, in its Kotlin style at 120 columns, and the gate's
  android step fails on a file it would change (`:checkKotlin`). It is one pinned jar in
  `clients/android/build.gradle.kts`, without a Gradle plugin; `.editorconfig` holds the width. Not ktlint: it left 568
  reports to fix by hand, 41 of them names such as the Windows API functions in `WindowFrame.kt`, and 646 lines over
  120 (ktfmt: 154, a long string stays whole). The cost is 40% more lines. The files that `clark.protocol.kotlin`
  writes are left out. ktfmt can need a second run to settle. The reformatting commit is in `.git-blame-ignore-revs`.
- **D-GY** (2026-12-29) The repository explains itself without the deleted design documents. `README.md` is the way
  in, `docs/install.md` and `docs/how-it-works.md` need no code, what concerns only the owner's own installation is in
  `docs/owner.md`, and `docs/architecture.md` and `docs/security.md` describe what the code does now; what changed is in `git log`. A
  comment states its rule itself, or cites a decision here; it never cites a section of a plan or a design document,
  which end and are deleted. `shared/tests/test_docs.py` fails the gate on a relative link to a missing file and on a
  cited `D-` number that this log does not define. Not checked: a link's `#heading`.
- **D-GZ** (2026-12-29) The supervisor restarts an Agent whose `process` beat is older than `tasks.stall_seconds`,
  with or without a running task; before, an idle Agent that hung stayed so. That beat comes from the Agent's event
  loop, so a long model call or tool never stops it. The first sweep after a gap of more than two sweeps on the
  database's clock (an outage, sleep) judges nobody, because no beat could be written then. Rejected: an `alive` beat
  from the Agent's work path (an idle Agent has no work to beat from).
- **D-HA** (2026-12-29) Before migrations are applied to an existing Local database, by an update or an install over
  kept data, setup makes a backup and reads it back; if that fails nothing is migrated and the update stops. It uses
  the PostgreSQL tools only, never `Db`, whose calls may need what the migrations bring, so it leaves no audit row. An
  older Clark over a newer database stops at the same step and names the backup and the command that bring it back.
  Rejected: down migrations; keeping the previous program files for an automatic rollback. Hosted is not covered: the
  owner applies its migrations.
- **D-HB** (2026-12-29) Every log line of a run names it (`run=<tool_calls.run_id>`), also in the processes the run
  calls, which take it from the header `X-Clark-Run` of a caller that has the key. `clark stats` reads the logs and
  the ledger and prints counts, percentiles, restarts and the last unhandled exception's type, never text. Model call
  times are a log line, not a table. Rejected: OpenTelemetry (a dependency and a collector, for one computer); passing
  the id over connections that outlive a run (it would name the wrong one).
- **D-HC** (2026-12-29, switching it on waits for the owner) A process can hold a database key of its own role instead
  of the service key: `clark_mcp_host`, `clark_screen`, `clark_agent` or `clark_core`, bounded by grants on tables,
  columns and functions, with triggers for the two rules a grant cannot say (no role decides an approval by an update,
  none writes a message as the owner). Off by default: the supervisor signs such a key only for a process that keyring
  `db.roles` names, and only when the Local stack signs with a secret of this computer's own (`own-secret`), since
  anyone can sign a service key with the one the Supabase CLI publishes. Not row policies: every query would pay for
  them, and a missing one is an empty answer where a missing grant is an error. Not covered: the rows of other Agents,
  a hostile Agent with a shell (it can read keyring), Hosted, and `ui-api`, `supervisor`, `setup`, `memory`, `voice`,
  `system` and `device-link`, which keep the service key.
- **D-HD** (2026-12-29) `Voice` (core) and `DeviceVoice` (Windows) keep only when a conversation opens and closes and
  the routing of messages; each other state has one owner. Core: `listener` (sockets), `Links`, `ConversationRows`,
  `CallRows`, `EntriesInUse`, `OwnerSpeech`, `ClarkSpeech`, `Asker`, beside `TokenRounds`, `DeviceChoice` and `Turns`.
  Windows: `ProviderTokens`, `PreListen`, `OwnerTurn`, `Playback`, `EntryProblems`. A piece is given what it needs
  (the database, a clock, a send function) and never the class that holds it, except `listener`, which calls `Voice`.
  Not split further: opening, closing, moving and answering share one lock and `conv.current`, and the provider
  fallback on the device would need about nine callbacks.
- **D-HE** (2026-12-29) The browser's `Engine` keeps only the operations and what they may open and type; each other
  state has one owner: `Chrome` (the process, its window, opening a tab), `Tabs` (an Agent's tabs, requests, dialogs
  and downloads), `Reading` (what it read last) and `Hand` (its pointer). A page behind a dialog answers nothing, so a
  read is given up when one opens (`Tabs.look`) while an action is held until the answer (`Tabs.act`). Playwright's
  process ending raises no close event: after an operation that found its page closed, `Chrome.check` asks Chrome once
  and drops both, and the next operation starts them. Ingestion likewise: `DriveFolders`, `Files` and `Reports` beside
  `Ingest`, which keeps the local folders and the watching. Not split further: the operations hold no state of their
  own.
- **D-HF** (2026-12-29) The tunnel's hostname and the site are named once per side. Python reads `api_host` and `site`
  from `config.json` and uses today's values without them, so an installed Clark needs nothing; a malformed value is
  an error, never a fallback, because the OAuth redirects, the consent page's CORS origin and the MCP resource URL are
  made of them. The apps compile the hostname in from the Gradle property `clark.apiHost`; a test holds the two
  defaults equal. Rejected: a database setting (a device has no database).
- **D-HG** (2026-12-29) The packages take their version from `clark.common.__version__` through hatch; the workspace
  root, which is not built, repeats it and a test compares. The value stays that of D-AB.
- **D-HH** (2026-12-29) A checkout without `local.properties` and without an installed Clark builds the Android debug
  app and runs its unit tests; a release stops before its first task and names the missing keys. The VAD model is the
  file setup fetched, else the one at the address the Windows device pins, its SHA-256 checked either way.
- **D-HI** (2026-12-29) pyright runs in `standard` mode with `reportMatchNotExhaustive` on the sources. Not on the
  tests: 2,064 findings in `basic`, most of them the types of fakes.
- **D-HJ** (2026-12-29) Outside text and slow outsiders no longer stop Clark's own work. **Text:** `Db` drops NUL and
  replaces lone surrogates in everything it writes (`kernel.db.storable`), because Postgres stores neither and one mail
  held up its account's trigger; rejected: cleaning at each source, which every new source would forget. **Web:**
  `web_guard` tries a host's next address after 0.25 s or a failure, as the browser's proxy does; all addresses are
  checked before the first connection and the name is not resolved again. **Webhooks:** 16 checks or deliveries at
  once, and apart from them 16 HMAC bodies being read, since their sender is unverified until the end; a head still
  being sent counts in neither. Left: who knows an HMAC webhook's address can delay the other HMAC webhooks with 16
  slow bodies.
- **D-HK** (2026-12-29) To an Agent with a `memory_sensitivity`, an entity exists only when a memory it may see names
  it, by a link or a relation; one that no memory names is hidden too. The rule covers list, get, edit, merge, delete
  and `relation_add`, whose refusals name nothing, though a refusal itself tells that a guessed name is taken. An
  entity that seen and hidden memories share stays visible and editable. Deleting an entity takes those merged into it
  in one statement.
- **D-HL** (2026-12-29) An update that stops before its migration step undoes itself: the installer keeps the replaced
  program files in `Programs\Clark.previous`, puts them back, syncs their environment and starts the tasks again. From
  the migration step on it never does, whatever failed, as older files must not run on a newer database.
- **D-HM** (2026-12-29) A model is kept only while its pins are the present ones: a memory export carries the digest of
  the command that made it, a voice file is checked against its SHA-256. The update's migrate step fetches a bumped
  one; the old one stays until the new one is whole, and a failed fetch does not fail the update.
- **D-HN** (2026-12-29) A change an app started ends whole when its socket drops; only reads are cancelled. Changes to
  a part of a setting go through `ops.change_setting`, one at a time and from the stored value, so two at once both
  stay.
- **D-HO** (2026-12-29) The link service's fixed notification ("Clark connected") has the channel "Connection status"
  to itself on the phone and the watch, so the owner can turn off just that one in Android's settings (owner
  instruction). Swiped away, which Android 14 and later allow, it comes back at once. With the channel off Android only
  drops the notification: the service stays in the foreground and the link open. A talk and "Update this app" /
  "Update Clark on the Main PC" (new channel "Update needed") are notifications of their own beside it, no longer drawn
  in its place: under a shared id, a channel turned off would leave the ended talk standing. The channel keeps its id
  `link`; Android takes the new name over on installed apps. Rejected by the owner: the app's notification listener
  taking the notification away.
- **D-HP** (2026-12-30) Spacing is a token too: `Space` in Theme.kt holds the `space-*` steps of `tokens.json`, every
  padding and gap uses it, and values between the steps went to the nearest one. `DesignTokensTest` stops a new typed
  padding or gap; what is left there keeps clear of a panel or the caption buttons, or belongs to a drawing. `edge` draws
  every hairline whole inside its side, so it is as sharp at 225 % and on the phone as at 100 %. A page's title is
  centred on the buttons beside it, and a text-only button's words end on the edge of their column (`flushStart`,
  `flushEnd`). Owner instruction: normalize, tokenize, align.
- **D-HQ** (2026-12-30) More than one person: each has a Main PC, a database and an owner of their own; one Clark still
  serves one owner. The owner invites each by hand (`INVITED`, D-HS), with no screen or script for it.
  The first sign-in on a Main PC gets the rest from the Worker `clark-hub`: a tunnel in the owner's Cloudflare account,
  the address `clark.aston4215.com/<ten characters>` and a push key. The Worker keeps no state: names come from the
  user id, the push key is a signature over it. Pushes go through the owner's Firebase project, because one APK is
  built for one project. A second Main PC of an account is given the address only after a question, which cuts the
  first one off. The internal names are in `aston4215.com` too (owner's choice: no second domain). The owner's own
  address moves from `clark-api.aston4215.com` to `clark.aston4215.com`. Rejected: a script by which the owner issues
  addresses (work and a secret to hand over at each invitation); a domain, Cloudflare and Firebase of each person's own
  (hard to install, an APK for each); several users in one Clark (every table and permission would need a user).
- **D-HR** (2026-12-30) One number for everything: the Windows app, the phone and watch apps, the Python packages, both
  protocols (device and UI) and the migrations stand at 1.0.0 (2026-12-31; 0.9.0 before). A protocol is a release, as
  text. After 1.0.0 it is raised to the new release only when a change breaks installed apps. All migrations are squashed
  into `010000_v1_0_0.sql`, whose version is the release in two digits a part, because the Supabase CLI reads digits only.
  Migration numbers with 14 digits, here and in the code, are of files before this; read one with
  `git show b116bcf2:supabase/migrations/<name>`. Moving an installed Clark over: docs/environment.md. Android's
  `versionCode` stays the commit count, which must rise. Owner instruction.
- **D-HS** (2026-12-31) Clark signs in with the website's own sign-in project (`lnnqtagjkkyzbnltcphf`), so a person has one
  account for `aston4215.com` and Clark. Anyone can sign up there, so an account alone opens nothing: a Main PC takes
  only its own owner (as before), and `clark-hub` only its owner and the user ids in `INVITED` (it was open to every
  account but `BLOCKED`, which relied on sign-up being off). User ids differ between projects: migration `000903` (now in
  `010000`) unset the owner, and everyone signs in again. Owner instruction. Rejected: keeping a sign-in project for Clark alone.
- **D-HT** (2026-12-31) Everything of Clark on `aston4215.com` is under `/projects/clark/`, as on the website; the privacy
  policy is the site's one, `/privacy/`. The memory MCP server moves from `/clark/clark-mem` to
  `/projects/clark/clark-mem`. The old addresses are gone, with no redirect. Owner instruction.
- **D-HU** (2026-12-31) The conversation looks and moves the same on Windows and the phone: the two prototypes differed in
  values with no reason of their own. Both take Windows' type (14/22, names and times 12), 16 between messages, bubble
  (12 and 8 inside, corners 16), cards (corners 12), tables, headings, empty conversation, the light over "Thinking…" and
  the fade of what is typed. Both take the phone's brighter line around a bubble and beside a day, its red Delete, code
  in the text colour and list marks in grey, and the scroll of the button to the newest message. Different on purpose:
  what a finger needs (48 targets, the round buttons), Enter, code lines that scroll sideways on the phone, the phone's
  header, a card's button under its words on the phone. The phone's Agent page gets Remove (at the end of Settings), what
  the Agent does now, the count of waiting approvals, and an approval's subject and colour in History; its tabs are in
  Windows' order again (D-FU), then Sessions. Owner decision; amends D-FJ and D-FV (the phone's text was 15).

- **D-HV** (2026-12-31) Clark 1.0.0 is published on 2027-01-01 under the PolyForm Noncommercial License 1.0.0, copyright
  Aston4215: others may use, change and share it, not commercially, so it is source-available and not open source.
  `NOTICE.md` lists what the license does not cover; the installer and the `.apk`s contain it. Owner decision. Rejected:
  Apache-2.0, MIT and AGPL-3.0 (they allow commercial use).

## Open

None.

## Structural maintenance — owner instruction, 2026-12-14

Tests run on the dedicated test stack (D-V, D-AW).
Supported devices must advertise capabilities; an empty list grants no capabilities.

Parsing and chunking live in `clark.documents` and reusable transports in `clark.connectors`; the rest of the module
layout is D-EA.
Storage ownership and forward migrations are described in `data-model.md`. A migration existing in Git does not imply it was applied to the installation.
