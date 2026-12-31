# Configuration and operations

A reference for whoever runs Clark or changes its code: how each part is configured, which ports it uses, and problems
that were met, each with the rule that prevents a repeat. To install Clark, read [install.md](install.md) instead.

"This PC" and "the Main Computer" in a measurement mean the PC Clark was developed on: a Windows 11 laptop with an Intel
Arc 140V GPU and an NPU. "Owner-run" means that a person starts it, not Clark. `data` is the data folder.

**Settings of an installation**

- [Provider keys (D-DY)](#provider-keys-d-dy): keys, ChatGPT and Claude sign-ins, web search, the browser
- [Local models run on Clark's own runtime](#local-models-run-on-clarks-own-runtime): the local model runtime and compute devices
- [Voice keys and measurement](#voice-keys-and-measurement): cloud speech
- [Google accounts, hooks and Agent tools](#google-accounts-hooks-and-agent-tools): Google, webhooks, Drive
- [Memory: models, the loopback key, the Worker and the consent page](#memory-models-the-loopback-key-the-worker-and-the-consent-page): models, ingestion, the MCP server and its Worker
- [Notifications and devices (D-AX to D-BE)](#notifications-and-devices-d-ax-to-d-be): phone, watch, laptop, permissions, emergency stop
- [Computer Use and Phone Use (step 8)](#computer-use-and-phone-use-step-8): screen control, stored credentials, phone unlock
- [Voice on the Windows devices](#voice-on-the-windows-devices): audio, echo check, system voice
- [Voice on the Android app](#voice-on-the-android-app): assistant, speech SDK
- [The Galaxy Watch app](#the-galaxy-watch-app): installing the watch app

**Upkeep**

- [Installation data directory](#installation-data-directory): data folder and backups
- [Updating and going back](#updating-and-going-back): the order, and the way back
- [The migration squash (D-HR)](#the-migration-squash-d-hr): from 0.9.0 to 1.0.0
- [What Clark did, from its logs](#what-clark-did-from-its-logs): logs and `clark stats`

**Network**

- [The Cloudflare tunnel runs under the supervisor](#the-cloudflare-tunnel-runs-under-the-supervisor): routes and every port
- [Addresses and the Worker `clark-hub` (D-HQ)](#addresses-and-the-worker-clark-hub-d-hq): `clark-hub` and who answers at which address

**Working on the code**

- [Tests use an isolated local stack](#tests-use-an-isolated-local-stack): the test database and its guards
- [UI apps](#ui-apps): the Kotlin builds and the signing key
- [External tools change format between versions](#external-tools-change-format-between-versions): why versions are pinned
- [The Claude desktop app runs in an MSIX container](#the-claude-desktop-app-runs-in-an-msix-container): what works from its container

**Problems already met**

- [Windows tools are visible inside WSL](#windows-tools-are-visible-inside-wsl)
- [A WSL distro stops when nothing is attached to it](#a-wsl-distro-stops-when-nothing-is-attached-to-it)
- [The clock of WSL follows Windows, and nothing else may set it](#the-clock-of-wsl-follows-windows-and-nothing-else-may-set-it)
- [Another Docker daemon shares clark-db's network namespace](#another-docker-daemon-shares-clark-dbs-network-namespace)
- [A request sent to WSL in two writes waits 40 ms](#a-request-sent-to-wsl-in-two-writes-waits-40-ms)
- [PGRST003: Windows' disk stalls and the database with it](#pgrst003-windows-disk-stalls-and-the-database-with-it)
- [A cancelled request costs httpcore's pool a connection for good](#a-cancelled-request-costs-httpcores-pool-a-connection-for-good)

## Provider keys (D-DY)

- Every model, voice and search key is registered on Settings → Accounts and keys (providers `anthropic`, `openai`,
  `google`, `elevenlabs`, `azure`); the value is typed into a masked field, sealed by the app to the Main Computer's key
  and kept in keyring `clark.core` / `key.<id>`. The same page reorders and removes keys, sets their
  budgets and shows their use; one priority order per provider serves every Agent, Core, memory, voice and `web_search`.
- An API key's use is counted by Clark (D-FY), with prices from `https://models.dev/api.json`, fetched once a day. The
  counts can differ from the bill. They leave out:
  - Google's fee per grounded search (only its tokens are counted), images, and use of the same key outside Clark.
  - Part of the cost of Core's one-hour prompt cache: writing it costs more than the listed price, so Core's dollars
    read a little low.
  - The tier of each call in a Claude turn: the turn is reported as one sum and priced whole at the tier of its last
    call's prompt, so a long turn on a model with a dearer tier can read too high.
  - ElevenLabs hearing and Azure speaking: each provider has one unit, characters spoken and hours heard.
  - Azure's hours before a conversation closes: they are its length, counted at its end for the entry that heard the
    last words. One cut off because the voice process died counts none.
- An `anthropic` pair runs the Agent SDK's bundled `claude.exe`, which is not signed in on this PC (the Claude desktop
  app's sign-in is its own), so it always needs a registered key. Subscription: make a token with
  `claude setup-token` and add it as an `anthropic` key of kind Subscription token. An Azure Speech key takes
  its resource's region (for example `koreacentral`).
- A ChatGPT subscription (Plus or Pro) is an `openai` key of kind ChatGPT sign-in: Core runs
  `codex login --device-auth` and the page shows its URL and one-time code, to sign in on any device; Codex writes the account's tokens into `%LOCALAPPDATA%\Clark\codex\<key id>\auth.json`
  (restricted to the owner; anything that must be owner-only lives under `%LOCALAPPDATA%\Clark`, never under the
  data folder); Clark never sees them, and writes a
  `clark-signed-in` stamp beside them when the sign-in finishes. The folder also holds `app-server.log`, Codex's
  stderr from its last start. "Sign in again" replaces the sign-in; Remove stops a sign-in still running,
  deletes the sign-in, then the folder. A running Clark's app-server may hold the folder open: Remove then
  names the folder it left behind; delete it once Clark is stopped. An `openai` API key (no `base_url`) runs through codex too (D-EK); its
  value stays in the keyring. A ChatGPT account does not get
  every API model (Codex refused `gpt-5.5`); `codex debug models` lists the account's.
- Each Agent names one pair, set on the Agents page (Settings: Model `anthropic/claude-opus-4-5`). Setting `memory.model`
  (null = Core's) is the extractor's pair.
- The model, voice and search key entries made before the key pool (bare names set with
  `uv run keyring set clark.core <name>` and named in the old `models`, voice lists or `web.search_credential`) are no
  longer read; delete them with `uv run keyring del clark.core <name>`. Credentials (Devices page), MCP env values and the
  `credential` of an `openai` pair with a `base_url` are still read.

Web tools (D-DW): `web_search` uses Gemini grounding with Google Search, with the `google` keys of the pool
(Settings → Accounts and keys); the model is setting `web.search_model`. Turn both tools on for an Agent
with `"web": true` in its permissions (the Agents page, Settings: Permissions). To make each page fetch wait for the owner, also list `web_fetch` in
`permissions.approval`. `web_fetch` never reaches loopback, private, link-local or Tailscale (100.64.0.0/10)
addresses.

Built-in browser (D-GD): turn it on for an Agent with `"browser": true` (the Agents page, Settings: Permissions: Browser).
It needs Chrome or Edge on the Main Computer; no `playwright install`. Its profile, with the sign-ins, is
`%LOCALAPPDATA%\Clark\browser\<chrome or msedge>`, outside the backup; to sign everything out, stop Clark and delete that folder.
Files go in and out only under `permissions.paths` (any folder with `bash`). Reports given as HTML are kept in `<data>/reports`.
The Windows app's Browser page shows the Agents' tabs, the reports and the owner's own tabs; the last two keep their
profile in `%LOCALAPPDATA%\Clark\webview`. The window tests take the desktop for some seconds: `CLARK_SCREEN_TESTS=1`,
`pytest core/tests/browser/test_browser_window.py` and `gradlew :ui-desktop:test --tests *BrowserWindowTest*`.

Two-step sign-ins (D-GE): the Agent needs the credential (with the sign-in's sites, such as `example.ac.kr`) and, for a sent
code, the Google account or the phone in its permissions. A second password or PIN is stored as a credential of its own.

## Local models run on Clark's own runtime

- Run setup once to install the runtime; its last step registers and starts the `Clark Supervisor` task. The supervisor runs it as the `llm`
  process on `127.0.0.1:56325`.
- Settings → Local models lists the compute devices (this PC: `CPU`, `GPU` = Arc 140V, `NPU`; OpenVINO names a lone
  GPU `GPU`, several `GPU.0`, `GPU.1`, ...) and the device of each local model use (setting `compute`, D-CH). Setup
  fills unset uses (here: everything on `GPU`, `embed.query` on `NPU`). Choosing a device there changes
  one; for `llm` it installs the matching llama.cpp build (CPU `cpu`, Intel GPU `vulkan`, NVIDIA `cuda`, run with
  `--device none|Vulkan<n>|CUDA<n>`) and the supervisor restarts `llm` at its next read (within 30 s). Setup's
  install answers can also name a build kind (`llm_build`), which sets `compute.llm`; the app's setup does not send it.
- Settings → Local models adds a model from a local absolute path on the Main Computer (no network share) or
  an `https://` URL into `data/models/`, and removes one. Names use only `A-Za-z0-9._-`.
- Agent entry: `{"provider": "local", "model": "NAME"}`; add `"base_url"` to use another server instead.
- Smoke check: `uv run python -m clark.providers.smoke --provider local --model NAME`.
- Home → Processes: the supervisor writes the `llm` heartbeat while `http://127.0.0.1:56325/health` answers 200.
- The runtime starts with `--models-max N --cache-ram -1 --timeout -1` (no prompt-cache cap, no read/write timeout;
  llama.cpp b13072 defaults are 4 models, 8192 MiB and 3600 s). `N` is the most models that fit in free memory
  (VRAM for a GPU, else free RAM less `RESERVE_BYTES`) beside voice and memory, never 0 (0 means unlimited); the
  router unloads its least recently used model at the cap (checked on a real router). Free memory is read once per
  supervisor run, before the router starts. cpp-httplib treats a negative timeout as
  "wait forever"; `0` would mean "return immediately", so never use it. Settings → Local models shows which models are
  Loaded.
- Children of the supervisor run on the base interpreter (`proc.child_python()`), not the venv's launcher `python.exe`,
  so each Agent, `voice`, `memory` and the rest is one process instead of a launcher plus a child. The supervisor
  sets `__PYVENV_LAUNCHER__` for it, so `sys.prefix` is the `.venv` and the venv's packages import. `tunnel` is
  cloudflared itself, with no Python wrapper.
- Hosted API clients (openai, anthropic, google-genai) are built with their own retries and timeout off; the limit chain
  decides what happens after a failure.

## Voice keys and measurement

- Voice keys are in the key pool (D-DY): `elevenlabs` and `azure` keys on Settings → Accounts and keys (Azure with its
  region). Voice entries name only provider, model and voice (Settings → Voice), the voice picked from its provider's list
  (`voice.voices`: ElevenLabs' account voices, Azure's that speak Korean, Supertonic's ten; Built-in speech is typed). An
  ElevenLabs key limited by permission needs to be allowed to read voices for its list. `clark.voice.tokens`
  tries the provider's usable keys in order: an ElevenLabs API key (single-use tokens) or an
  Azure Speech key, whose token carries the key's region to the device. The key never leaves `voice`; the devices get short-lived tokens.
- "How fast Clark answers" on Settings → Voice shows the median per mark of `voice_turns`; its op `voice.stats` also returns the
  count and p90 (nearest rank), and when each provider last served a turn (`used`).

## Google accounts, hooks and Agent tools

- Keyring entries, service `clark.core` (values never go to files, tables, logs or tool results):
  `google.oauth_client` (JSON `client_id`, `client_secret` of the Web client), `google:<email>` (JSON
  `refresh_token`, one per connected account), `webhook:<trigger id>` (a webhook trigger's secret), `tunnel.token`
  and `device.session` (the refresh token and user id of the device's hosted session, on each Windows device).
  `push.key` (a Main PC that sends its pushes through `clark-hub`). setup's install screen stores the Google client
 ; `python -m clark.setup address` stores `tunnel.token` and `push.key`.
- The Connections page connects a Google account: `google.connect` gives the
  consent URL, the device's browser signs in, and Google redirects to
  `https://clark.aston4215.com/ui/google/callback` (the tunnel's `^/ui` route to `ui-api`; registered on the Web
  client exactly so), with a one-time `state` that lives 10 minutes. "Tells Clark of new mail" also grants the Pub/Sub
  scope and makes that account the one that reads the Gmail subscription (`google.pubsub.account`); "Carries
  notifications to the phone" grants the `firebase.messaging` scope and makes that account the one the notifier sends pushes as
  (`fcm.account`). Without such an account, a Main PC with a `push.key` sends through `clark-hub`, and the page hides that
  role. With no `google.pubsub.project` the page asks for the Google Cloud project ID first (`google.pubsub_project`). The page lists and removes accounts (setting `google.accounts`; the keyring cannot list its
  entries); Remove refuses while a trigger uses the account. An account that is listed already is not added again: it is
  renewed on its own page. A running process gets a new scope at its next call that lacks it.
  The stream that reads the Gmail subscription looks every 30 s whether its account or that account's sign-in changed, and
  then starts again with the new one 30 s later.
  `google.wait` tells the app how the sign-in ended.
- The trigger listener (`127.0.0.1:56326`, in the `system` process; an asyncio server: 16 checks or deliveries at
  once and, apart from them, 16 HMAC bodies being read; 64 KiB lines, 1 MiB unverified body, 120 s of silence) answers
  `POST` only:
  - `/hooks/calendar`: Google's push. It needs the `X-Goog-Channel-ID` and `X-Goog-Channel-Token` of a channel Clark
    opened; anything else is an empty 404.
  - `/hooks/w/<trigger id>`: a webhook. `auth: hmac` needs `X-Clark-Signature: sha256=<hex HMAC-SHA256 of the raw body
    with the secret>`; `auth: token` needs `X-Clark-Token: <secret>`. An optional `X-Clark-Delivery` is the dedup key
    (else the SHA-256 of the body). 202 when stored or already stored; every refusal is the same empty 404 (a body
    that cannot be read, such as a bad `Content-Length`, is 400 first); a failure
    inside Clark is 503, so the sender retries. Adding a webhook trigger on the Agents page shows the URL and the secret;
    Reveal secret reads it again (sealed to the app, audited).
- An Agent whose `permissions.google_accounts` lists accounts gets the tools `gmail_search`, `gmail_read`,
  `gmail_send`, `gmail_labels`, `calendar_list`, `calendar_create`, `calendar_update` and `calendar_delete`. Every call
  names an `account` and is refused (as the tool's text) unless that account is in the list. A Gmail or Calendar
  trigger needs the same entry. Example permissions: `{"google_accounts": ["me@example.com"]}`.
- Drive: the Drive tools need the full `drive` scope, which a connect asks for and
  stores in the entry as `scopes` (`google:<email>` is `{refresh_token, scopes}`; an older entry gets them
  at its next token refresh, which opening the Connections page causes). One-time
  owner steps: in your Google Cloud project enable the Google Drive API and the Google Sheets API, and add the
  `https://www.googleapis.com/auth/drive` scope on the OAuth consent screen (Data access). Then reconnect each account
  with Allow beside Drive on the Connections page (it keeps the account's Pub/Sub and FCM roles). An account without
  the Drive scope shows Allow there.
- The Connections page signs in to an HTTP server that asks at Test: Sign in opens the server's consent page in the
  device's browser, and the server redirects to `https://clark.aston4215.com/ui/mcp/callback` (`ui-api`, one-time
  `state`, 10 minutes). A client registered for the old loopback redirect registers again by itself.
- `watchfiles` (>= 1.3.0, in `pyproject.toml`) drives `file_watch` triggers with the OS change notifications.
- How to read a trigger's `problem` is in `docs/data-model.md`.
- Two library limits Clark does not override (read in the installed packages). Neither loses work:
  - google-auth refreshes the Pub/Sub account's token with its default 120 s timeout
    (`google/auth/transport/requests.py`, `_DEFAULT_TIMEOUT = 120`). A refresh that fails ends the stream, which
    `system` starts again (reported as `Gmail notifications stopped`).
  - The Pub/Sub subscriber's default scheduler runs at most 10 callback threads
    (`google/cloud/pubsub_v1/subscriber/scheduler.py`, `max_workers=10`); further messages wait for a free thread.
    Reads are serialized per account anyway, so more threads would only wait on the same lock.
  - The Pub/Sub subscription keeps Google's service defaults for message retention and inactivity expiry. `system`
    creates the subscription again on every start, which covers expiry, and the hourly history read covers
    anything retention dropped.

## Memory: models, the loopback key, the Worker and the consent page

- Models: setup (the Clark app) (owner-run) fetches every local model in one step (D-CJ). It exports bge-m3 and the
  reranker as int8 OpenVINO IR into `data/runtime/memory-models/` (`bge-m3-int8`, `reranker-int8`, plus
  `compile-cache`) in a throwaway `uv run --no-project` environment with pinned optimum-intel, transformers and torch
  (several GB of downloads the first time), and downloads the voice models (below). What is present is
  kept while its pins are the present ones (`clark-pins` in an export's folder, the SHA-256 of a voice file); a bumped
  one is fetched by the next update or setup, and the old one goes only once the new one is whole. Run setup again to
  continue after a failure. `memory` fails with a message naming the missing folder
  and setup (the Clark app) until it has run. Devices come from Settings → Local models (`embed.index`, `embed.query`,
  `rerank`).
- Voice models (`data/runtime/voice-models/`, about 1.2 GB, every file at a pinned revision checked against its pinned
  SHA-256 in `clark.setup.run`): `whisper-large-v3-turbo-int8/` (OpenVINO's own int8 IR, MIT), `supertonic-3/`
  (Supertonic 3 ONNX files and voice styles, OpenRAIL-M; run through OpenVINO), `smart-turn-v3.2-int8.onnx` (Pipecat,
  BSD-2-Clause) and `silero_vad.onnx` (v6.3, MIT), plus `compile-cache` (about 1.6 GB once the GPU has compiled
  them). Not under `data/models/`, which the llama-server router reads as model candidates. `voice` loads them at start
  on the devices of `compute.stt` and `compute.tts` (CPU or Intel GPU; the NPU is refused); without them it runs
  without local STT and TTS and tells Core. On the GPU, local TTS compiles its common input sizes at load: the first
  start after setup takes about a minute, later starts about 15 s.
- The loopback key is keyring `clark.core` `mem.loopback_key`; setup makes it if missing. Agents and `ui-api`
  send it as `X-Clark-Key` to `127.0.0.1:56336`; `memory` reads it per request.
- The Worker `clark` (`worker/clark-mem`) maps `aston4215.com/projects/clark/clark-mem*` and
  `/.well-known/oauth-protected-resource/projects/clark/clark-mem` to `https://clark.aston4215.com/mem...` (the metadata
  path becomes `/mem/.well-known/oauth-protected-resource`). It forwards without caching, drops forwarding headers
  (`x-forwarded-*`, `forwarded`, ...) and refuses encoded dots and slashes in the path. Publish it with
  `scripts\deploy-worker.cmd` (owner-run; Wrangler signs in to Cloudflare in the browser the first time). The `aston4215.com` DNS records must be proxied. Wrangler keeps the
  Worker's existing secret bindings, so afterwards run `npx wrangler@4.172.1 secret list --name clark` and delete
  any Prototype secret still listed (`npx wrangler@4.172.1 secret delete <NAME> --name clark`). `npx` needs Node
  (24.19.0 on this PC, `C:\Program Files\nodejs`).
- The consent page lives in the site repository at
  `/projects/clark/oauth/consent/`. On the sign-in project's dashboard (Authentication, OAuth Server): authorization path
  `/projects/clark/oauth/consent/`, dynamic client registration on; Site URL `https://aston4215.com`. Connect a client to
  `https://aston4215.com/projects/clark/clark-mem`; the page asks for the owner's password and TOTP code (`aal2`), then, before
  approving, grants the client with `POST https://clark.aston4215.com/mem/grants` (D-CL). With the Main Computer
  off, the grant fails and the page does not approve.
- Check: Home, Processes lists `memory` with a fresh beat (one process: the worker, the MCP listener and the
  loopback, with one loaded bge-m3).
- Ingestion and document parsers: `uv sync` installs `pypdf`, `python-docx`, `python-pptx`,
  `openpyxl` and `defusedxml` (an `.hwpx` is read with `zipfile`); text formats (`.txt`, `.md`, `.markdown`, `.csv`, `.tsv`, `.json`, `.log`, `.yaml`, `.yml`, `.xml`) and `.html`/`.htm` need no package (D-ET); `pillow` (screenshots, below) comes with the same
  sync. Memory → Sources in the Clark app adds a folder or `drive:<folder id>` with its account, and lists, removes and rescans them.
  A file is parsed (a text file up to 16 MB in the process itself, any other) in a child process capped at 2 GiB (`PARSE_MEMORY_BYTES`) and killed when silent for 300 s
  (`PARSE_STALL_SECONDS`); a Drive file is downloaded to `data/runtime/ingest/` only while it is parsed. Legacy `.hwp`
  is listed as unsupported: save it as `.hwpx` or `.pdf`.
- Rerank device: a one-off rerank bench (removed in the 2026-12-18 cleanup) measured
  Clark's own top 20 for 320 questions under a whisper load on the GPU: CPU 4820 ms p50 / 6862 ms p90, Intel GPU
  (Arc 140V) 486 ms p50 / 824 ms p90, so `compute.defaults` gives `rerank` the Intel GPU. No fused-score lead
  skipped the rerank without changing a top result, so the rerank is never skipped
  ("Rerank device and lead skip" in the numbers below).
- Memory evaluation: the harness and the synthetic set were removed on 2026-12-27, the questions and metrics on
  2026-12-30; they are in git history (`git show 2b0a93ab^:eval/memory/<file>`), and so are its measured numbers (`git
  show b116bcf2:docs/research/memory-eval.md`).

## Notifications and devices (D-AX to D-BE)

- Devices reach `device-link` only through the tunnel (route 1 above), at home too. Only the Main Computer's own
  device app uses `ws://127.0.0.1:56330/devices`. `device-link` listens on `127.0.0.1:56330` only.
- The Main Computer's device app: `uv run python -m clark.device signin --url ws://127.0.0.1:56330/devices`, or
  choose "Main computer" in setup. The supervisor then runs `device`. Never choose
  "Device only" in setup on the Main Computer: it would start a second instance and use the tunnel url (D-BE).
- A laptop or another Windows device: setup in the Clark app, "Device only" (installs the dependencies, signs in,
  registers the Task Scheduler logon task `Clark Device`; its log is `data\logs\device.log`).
- On Windows, `earphones` is true when the default render endpoint's form factor is Headphones or Headset. USB-C
  earphones with their own converter (for example USB-C EarPods) report themselves as Speakers and are not counted;
  the owner accepted this (wired earphones are rarely used on the computers).
- Android: put `clark.firebaseApiKey`, `clark.firebaseAppId`, `clark.firebaseProjectId`, `clark.firebaseSenderId` (from the
  Firebase console) and `clark.hostedPublishableKey` (as in `devices.auth`) into `clients/android/local.properties`
  (never committed; a release names a missing one and stops, a debug build and the unit tests run without them, but
  that app can neither sign in nor be pushed to), connect the phone over USB
  with USB debugging on and run `scripts\build-apk.cmd --install`. The app needs Android 14 (`minSdk 34`).
- The apps and `device-link` must speak the same protocol (`clark.protocol.contracts.PROTOCOL`), else an app is closed
  with 4426; `ui-api` closes an app with another `UI_PROTOCOL` (`clark.protocol.ui`) the same way. After a change of
  either: update the installed Clark, then `scripts\build-apk.cmd --install` for the phone and the new Clark app on the
  laptop. `Contract.kt`, `UiContract.kt` and `UiViews.kt` are generated (`uv run python -m clark.protocol.kotlin`);
  `contracts/device/` holds the samples both sides test against. The same order holds when an app only gained a message
  (`notifications_shown`): an older `device-link` closes a phone that sends it with 4400. An update restarts Core and every Agent together (an
  Agent from before D-FR would still write MCP sign-ins without their address), and the apps and Core come from one build.
- Phone grants, once: the app's setup and its Permissions list show each with its reason and whether it is allowed
  (`grants` in `SignInActivity.kt`). Among them: notification access, usage access (the foreground app when control is
  off), location "Allow all the time" (home and the named places), all files access (the file tools on the phone, D-EU),
  full-screen alerts (critical reports and calls over the lock screen) and battery unrestricted (a ring over the live
  link may then start the call service; a ring by push may anyway). Not in the list: add the "Clark stop" quick
  settings tile (pull down, edit, add). Approve, Decline and Clear stop on a notification, and clearing the stop with
  the tile, need the phone unlocked.
- Windows Ctrl + Copilot (the emergency stop): `python -m clark.device key-check` (owner-run) printed, on this PC
  (2026-12-12): Ctrl held (0xA2), and each Copilot press is LWin (0x5B, extended) + LShift (0xA0) + F23 (0x86), not
  injected. The `device` hook watches that chord with Ctrl held. A window running as administrator in front blinds
  a hook of a normal process: owner check after the merge.
- The Devices page draws each device with what Clark does on it (D-FS). Stop there ends that one device session
  (`device.session.stop`), not its task. Its Places tab sets home and the named places (`notify.home`, `notify.places`)
  and whether reports may be spoken at a place (home: always); the voice-report gate itself is on Home. Remove device
  forgets the device.
  A connected device is closed with 4003 `removed` and drops its stored session (Windows: waits for `python -m
  clark.device signin`; Android: shows signed out). One that was offline gets the same at its next hello: Remove
  leaves a tombstone (`removed_devices`), and `device-link` and `ui-api` refuse that device id until the owner has
  signed in on it after the removal. Remove does not revoke the hosted session itself, so a lost or stolen device's
  session could be used elsewhere, under another device id. Revoke it in the hosted sign-in project (end the owner's
  sessions there), then sign the other devices in again.

## Computer Use and Phone Use (step 8)

- `computer-use` is the supervisor's process for this PC's screen (UI Automation, input, screenshots). It listens on
  `127.0.0.1:56340` only (`CONTROL_PORT`, `clark.screen.control`; range 56340-56349, D-CS), path `/control`, and
  answers `/alive` from its screen thread (a hung screen thread gets it restarted). Every connection must send header `X-Clark-Key` equal to keyring `clark.core` `control.key`
  (made by setup, like `mem.loopback_key`) and no `Origin`. It is never published through the tunnel.
- Test mode (D-CU): while `computer-use` is stopped, the Main Computer's device app (`python -m clark.device`) takes
  control itself, through `device-link` like any other device. The app checks `/alive` first (connect wait 0.5 s) and
  never takes control while `computer-use` answers. A device's `control` state (Devices page) is true when a
  controller may drive it: for the Main Computer, `computer-use` is not running; for the phone, the accessibility
  service is on.
- Credentials: the Devices page, Credentials tab adds, edits and removes them. Values are typed into masked fields,
  sealed by the app, and live only in keyring `clark.core` as
  `cred.<name>`; the `credentials` table keeps names, apps, sites and parts, never a value. An Agent may use one only
  if its `permissions.credentials` lists the name, and a device only if `permissions.devices` lists its id.
- Windows take-back: the Copilot key (LWin+LShift+F23). While Clark is in control, every other physical key and
  mouse event is dropped (`clark.screen.hold`); Ctrl+Alt+Del always passes. Clark's own input is marked injected
  and passes.
- The red border (RGB 255, 0, 0) shows on every edge of every screen Clark controls, from the end of the 3 s notice
  to the end of control: 4 logical px on Windows (`BORDER_DIP`, scaled by each monitor's DPI), 4 dp on Android
  (`BORDER_DP`). It takes no input and no focus.
- Phone set-up, once, in the Clark app (Android 14 or newer), in this order:
  1. Sign in, then tap "Phone control" first. Android blocks it: a sideloaded app's accessibility service is a
     restricted setting on Android 13 and newer.
  2. Open Settings, Apps, Clark (app info), the menu (three dots), "Allow restricted settings".
  3. Open the accessibility settings again and switch the Clark service on. The app marks "Phone control" done when
     the service is on.
- Phone unlock (optional): in the app's unlock section, type the PIN (4-16 digits) or draw the pattern (4-9 dots,
  as on the lock screen) and save it. It is stored only in the phone's Keystore-encrypted storage and
  is never sent to Clark. The device's `unlock` is `none` (nothing saved), `ready` or `paused`.
  - Clark tries once per lock; a try that leaves the phone locked is a failure.
  - After 3 failed tries in a row (`UNLOCK_FAILURES_MAX`) the unlock is paused and tasks end `locked`; saving the
    secret again clears the pause. Otherwise the owner's own unlock of the phone (the system's USER_PRESENT) clears a
    pause.
  - A USER_PRESENT that comes while the app's link service is stopped is missed: the pause stays until the owner
    unlocks again with the service running.
- Phone take-back: the side key. It turns the screen off; Clark reads that as taking control back and turns the
  screen on again (with "lock instantly with side button" on, the phone then stays locked). While Clark is in control a
  touch lock blocks the system navigation (home, back, recents gestures) and the status bar and shade; only where the
  lock does not come on does their use take control back too (D-CO).
- Screenshots are JPEG at quality 90, 1280 px at most on the long edge, on both platforms (Windows: the GDI grab
  encoded by Pillow). An old protocol-4 build sent PNG; nothing reads PNG any more except as a fallback of the loop's
  media type check.
- The Copilot key held 400 ms opens a voice conversation on Windows (D-DZ): the microphone opens at once and the sound
  is kept until the conversation starts. A tap opens neither Start nor Windows Copilot. `python -m clark.device key-check`
  (owner-run, in a terminal of the desktop) prints for 20 seconds each physical key event with
  the hook's decision (pass, swallow, tap, mask), a `hold` line after 400 ms and a `stop` line for Ctrl + Copilot;
  no conversation opens, but Ctrl + Copilot passes through the check: a running Clark device app sets the real
  emergency stop, so quit the app first or clear the stop afterwards in the app's chat (Clear). Owner check after the
  merge: hold, tap, and Ctrl + Copilot. During a long press the repeated lines
  must be F23 (vk 0x86) only. If LWin (0x5B) downs repeat, report it: the rule "a LWin down clears a passed press"
  then needs revisiting.
- Elevated windows are not refused: Windows blocks the injected input of a normal process to an administrator window
  and the action fails loudly (owner decision, D-DU). A hook of a normal process is blind while one is in front.

## Voice on the Windows devices

- Audio (`clark.device.audio_io`): WASAPI in shared mode through `sounddevice` 0.5.6 (its bundled PortAudio 19.7), the
  capture and the playback both tagged with the Communications audio category, so Windows applies the endpoint's
  communications processing, echo cancellation included where the endpoint or Windows provides it. The default
  WASAPI endpoints are used. On the Main Computer they are "Microphone Array (Intel Smart Sound Technology for
  Digital Microphones)" and "Speakers (Realtek Audio)"; both accept 16 kHz mono with the category (checked with
  `sounddevice.check_input_settings` / `check_output_settings`, no stream opened). The alternative, the Voice Capture
  DSP, is the fallback if the echo check fails.
- While a conversation plays, Windows treats it as a call: by default it lowers other sounds (Sound settings, the
  Communications tab).
- Echo check (`python -m clark.voice.checks echo`, owner-run, speakers on, no earphones, the room quiet): plays about 10 s
  of Supertonic speech while capturing through the same streams, then Silero VAD and whisper on the capture; PASS =
  no word recognized. It fetches whisper and Supertonic first when they are missing (the laptop). On an Intel Smart Sound laptop it
  passed only with Windows' Audio enhancements set to Voice Clarity (Voice Focus Automatic): keep Voice Clarity on.
- System voice provider (`system`, Windows speech, `clark.device.system_voice`; packages `winrt-Windows.Media.SpeechSynthesis`,
  `.SpeechRecognition`, `.Globalization`, `.Core`, all `4!10.0.28000.2957` with `winrt-runtime` 4.2.1). Checked on the
  Main Computer (2026-12-12): voices installed are Microsoft David, Zira, Heami (ko-KR) and Mark; the speech
  recognizer languages are en-US only, so `SpeechRecognizer(Language('ko-KR'))` raises "The requested language is
  not supported" until the Korean speech language is installed (Settings > Time & language > Speech). Its STT opens
  the default microphone itself, outside Clark's echo-cancelled capture: if Clark hears itself (`system-check`
  prints its own sentence back), use the system provider with earphones. `python -m clark.device system-check`
  (owner-run) speaks a sentence while listening for 10 s and prints what it heard.
  On Android (`voice/SystemVoice.kt`) without an on-device Korean recognizer, `system` STT uses the phone's default
  recognizer (never Clark's own), which may send audio to its vendor (e.g. Google); the app logs which path it took.
- Silero VAD (`data/runtime/voice-models/silero_vad.onnx`) runs in the device app; setup fetches
  it on a laptop (`python -m clark.device models`), setup (the Clark app) on the Main Computer.
- Cloud check (`python -m clark.voice.checks cloud`, owner-run on the Main Computer once keys are stored and entries
  listed): one short STT and TTS round per ElevenLabs and Azure entry, PASS/FAIL per entry. Azure speech needs a voice
  that gives word boundaries: `ko-KR-GookMinNeural` does, `ko-KR-Haena:MAI-Voice-2.1-Flash` does not.

## Voice on the Android app

- The build puts Silero VAD into the app's assets: the file setup fetched when this computer has it
  (`data/runtime/voice-models/silero_vad.onnx`), else a download from the address the Windows device pins
  (`clark/device/vad.py`); its SHA-256 is checked either way. The app has two flavors with one id and key:
  `phone` packs only `arm64-v8a` natives, `wear` (the watch) only `armeabi-v7a`.
- `gradlew test` (or one flavor's `testPhoneDebugUnitTest`, `testWearDebugUnitTest`; the full gate runs both) runs the unit tests on JDK 27 (`C:\Program Files\Java\jdk-27`, found by Gradle's toolchain
  detection): VadTest runs the desktop onnxruntime 1.32, whose Windows DLLs need the MSVC runtime 14.40 or newer, and
  a DLL's imports resolve from `java.exe`'s folder first, where Android Studio's JBR keeps msvcp140 14.29 (the JVM
  crashes in it). The app build (`assemblePhoneDebug`, `assembleWearDebug`, `scripts\build-apk.cmd --install`) still uses the JBR. So `gradlew test`
  needs JDK 27, present on the Main Computer; the laptop is not expected to run it.
- The owner picks Clark once as the assistant: Settings, Apps, Default apps, Digital assistant app (the sign-in
  screen's "Clark as the assistant" button opens Default apps), and allows the microphone ("Allow only while using
  the app" is enough for the default assistant).
- Cloud voice: the Azure Speech SDK for Android (`com.microsoft.cognitiveservices.speech:client-sdk:1.53.1`, the
  version the Windows device app pins) adds about 12 MB of `arm64-v8a` natives; the debug APK is about 86 MB.
  ElevenLabs goes over the app's OkHttp. Neither has been called with a real key from the phone yet (owner check).

## The Galaxy Watch app

**Untested:** none of this has run on a real watch yet.

- **Wi-Fi debugging on the watch:** tap Settings → About watch → Software information → Software version until developer
  mode is on; then Developer options → ADB debugging and Wireless debugging. The PC and watch share a Wi-Fi. Once:
  Pair new device, and `adb pair <address:port>` with the shown code. Then `adb connect <address:port>` with the address
  on the Wireless debugging page (another port, which changes each time it is turned on). Turn it off afterwards.
- **Build and install:** `scripts\build-apk.cmd --watch --install --serial <address:port>` (`--serial` only needed with
  several devices connected; `--watch` alone only builds, into `apk\wear\release`). It grants what adb can, reads it back,
  opens the app and exits 1 naming what is still missing; the watch's settings list it under Setup. The phone's build is
  `scripts\build-apk.cmd --install` (`--serial` too while the watch is connected). Both use the same release key.
- **Sign the watch in:** on the phone's permissions page, Watch → Add watch (the owner signs in once more). Then, as wanted, turn on Health data on
  an Agent's page and add the watch to its Device Use list. On the phone, "Health data" allows
  Clark to read Health Connect; Samsung Health must also be allowed to write there (Samsung Health → Settings →
  Health Connect).

## Installation data directory

The installed config's absolute `data_dir` selects logs, workspaces, caches and runtime model files.
There is deliberately no environment override: `CLARK_DATA_DIR` belongs to an earlier prototype, and this Clark never
reads it. Existing installations default to this checkout's `data` until an explicit setting
is saved. Changing the setting never moves files; move data as an explicit maintenance operation before
starting services at a different path.

Backups go to `data/backups/` (Settings → Backup: back up now, list, restore, drill, export key (a sealed read),
import key). A restore runs as its own process, `python -m clark.backup restore FILE`, started by `ui-api` out of the
Supervisor's job (`CREATE_BREAKAWAY_FROM_JOB`; the Supervisor's job allows it): its pause stops every other Clark
process, `ui-api` included. Its outcome is the `backup.restore` audit row (Settings → History). Since the 2026-12-18
cleanup a backup file is format 2: it also holds every keyring entry of service `clark.core`, encrypted with the rest,
and restore writes them back, except the device sign-in when this computer has one. A format-1 file (made before
that) is refused, so make a new backup after the update.
A ChatGPT key's sign-in is its Codex folder, not a keyring entry, so a backup does not hold it: after a restore the
key reads "No value" on Settings → Accounts and keys until "Sign in again" there.
Each new backup is decrypted end to end before older ones are pruned to setting `backup.keep`.
A backup whose `migration` is from before the repository's first migration is refused too: it predates the squash
below, so restore it with the release before the squash, then update.

## Updating and going back

Update in this order, because each step understands the ones before it and not the ones after:

1. **Back up** (Settings → Backup → back up now).
2. **The Main Computer's Clark**, with its migrations (the new `.exe` applies it while Clark is paused;
   Hosted: apply it as setup says).
3. **The phone.** Never before the PC: the old Clark refuses what a new phone app says at every connection (the new
   field `worn` in its state, and `health` in its hello once Health data is allowed), so the phone has no link, and
   nothing can be answered or sent from it, until the PC is updated.
4. **The watch**, which needs the PC's `wear` platform and the phone's Add watch.

Then allow "Nearby devices" and "Phone" on the phone (its permissions page): the first tells a watch from earphones, the
second a carrier call from a hang-up.

**Going back** has no down migration; the database goes back with a backup. An update that brings migrations makes one
first (Local; `%LOCALAPPDATA%\Clark\setup.log` names the file) and stops when it cannot. It is an ordinary file in
`backups`, so the daily backup deletes it after `backup.keep` newer ones: copy it elsewhere to keep it longer. Then:

1. Run the older version's `Clark-Setup-<version>.exe`. It stops at its migration step, because the database is newer,
   with Clark paused, and names the command for the newest backup it can read. (A release before this one shows the
   Supabase CLI's message instead: pick the backup yourself.)
2. Run that command in PowerShell: `python -m clark.backup restore FILE` with the installed Python, in the installed
   tree. It replaces the database and the keyring entries in one go and starts Clark again. What was written after the
   backup is lost.
3. Press Run again in the installer.

Hosted: Clark applies no migration there and makes no backup before one; back up by hand (Settings → Backup) first.

The phone: reinstall `main`'s app. Android does not install an older version over a newer one, so uninstall first, then
sign in and allow the permissions again. Uninstall the watch app. The database's part is tested on the test stack
(`test_setup_main.py`); the whole way with two installers is not rehearsed.

## The migration squash (D-HR)

`supabase/migrations/` begins with `010000_v1_0_0.sql`: the whole database of Clark 1.0.0. Its version is the
release, two digits a part (1.0.0 is `010000`, 1.1.0 is `010100`); a later migration takes a higher number. It replaced
`000900` to `000903`. A database built by those has the same schema (`uv run python scripts/squash_proof.py 74cab5c0`
shows it on the isolated stack, before any later migration). Its history still lists the old versions, though, so an
installed Clark moves over in this order:

1. The installed release must have brought the database to `000903`.
2. Run `scripts\db-squash-mark.cmd` in the repository. It refuses unless the history is `000900` to `000903`. It takes a
   backup (`python -m clark.backup`), then in one transaction replaces the history with the one row. It prints the
   history before and after.
3. Install 1.0.0 right after it. When 1.0.0 was installed first, its migration step stops with Clark paused, changes
   nothing and names the script: run it, then press Run again.
4. Make a backup (Settings → Backup). 1.0.0 does not restore backups from before it, the one of step 2 included; the
   release before it does.
5. Update the phone, the watch and every other computer: 1.0.0 refuses apps of the older protocols.

Hosted mode: the script prints what to run instead: take a backup, then in the Supabase SQL editor,
in one transaction, delete the rows of `supabase_migrations.schema_migrations` and insert
`('010000', 'v1_0_0', '{}')` as (`version`, `name`, `statements`). The CLI only reads `version`.

`scripts/test_stack.py` and setup's `sync_files` step clear the project's `supabase/migrations` before copying the
repository's. A file deleted from the repository is then deleted from the stack as well.

## What Clark did, from its logs

- `clark stats [--hours 24]` (the `clark` script of the venv) prints the runs, the failures, p50 and p95 of the model
  calls and the tools, the process restarts and the last unhandled exception of each process. It only reads: the logs in
  `data\logs`, and `tasks` and `tool_calls` when the database answers. It never prints a message or an argument.
- A log line of a run carries ` run=<id>` after the logger's name; the id is `tool_calls.run_id`. A request to `browser`,
  `computer-use`, `device-link` or `memory` hands it on (`X-Clark-Run`), so one search over `data\logs` finds the run in
  every process. Not `mcp-host` and `voice`: their connections outlive a run.
- "Restarts" are exits the supervisor answered with a new start, a changed Agent's own exit (code 0) included.
  claude_sdk tells its usage once a turn, so a turn's model calls count there as one, without the tools' time.

## The Cloudflare tunnel runs under the supervisor

- setup (the Clark app) installs a pinned cloudflared (`clark.external.tunnel.VERSION`, the GitHub release asset
  `cloudflared-windows-amd64.exe`, checked against its pinned SHA-256) as
  `data/runtime/cloudflared/cloudflared-<VERSION>.exe`, after the llama runtime, in both modes. No winget install.
- The tunnel token lives in keyring service `clark.core` as `tunnel.token`; `python -m clark.setup address`
  stores it. A restored backup never brings one. The supervisor runs the `tunnel` process only when the
  exe and the token are both present: cloudflared itself, with no Python wrapper. It runs `cloudflared tunnel --no-autoupdate --metrics 127.0.0.1:56327 run` with the token in the child's
  `TUNNEL_TOKEN` environment variable only, never in argv, files or logs. cloudflared's output goes to
  `data/logs/tunnel.out`. Any exit is restarted by the supervisor, without a cap.
- Ports: the trigger HTTP listener (in `system`, `clark.trigger.hooks`) is `127.0.0.1:56326`; cloudflared's metrics/diag server is `127.0.0.1:56327`
  (`--metrics`; without it cloudflared binds 20241-20245 or a random port; 56327 is the port `supabase/config.toml`
  reserves for analytics, which is disabled, so nothing else binds it); 56328 is free (it was the Google OAuth
  loopback; the redirect now comes to `ui-api` through the tunnel). Clark's whole range is 56320-56339 (D-AU): 56324 and 56329 belong to the disabled Supabase mail
  server and pooler, 56330 is `device-link`'s WebSocket, 56331 is `voice`'s WebSocket on 127.0.0.1 only (`VOICE_PORT`,
  `clark.protocol.voice_link`; `agent:core` connects to its `/core` path; never published through the tunnel), 56335 is
  `memory`'s MCP listener and 56336 its loopback (`POST /call`, header `X-Clark-Key`); 56332 is free (it was the
  OAuth redirect of the one-off token check); 56333 is free (it was the MCP sign-in's loopback
  redirect); 56337 is `ui-api`'s WebSocket (`PORT`, `clark.protocol.ui`; its one listener: the tunnel publishes its `/ui` path and the Main Computer's own app connects to it directly); 56339 is `browser`'s WebSocket on 127.0.0.1 only (`BROWSER_PORT`,
  `clark.browser`; `/browser` with the header `X-Clark-Key`, never published); 56334 is `mcp-host`'s WebSocket on 127.0.0.1 only (header `X-Clark-Key`, never
  published; the process runs only while the setting `mcp.shared` is not empty); 56338 is free. The owner added
  56340-56349 (D-CS): 56340 is `computer-use`'s WebSocket on 127.0.0.1 only (`CONTROL_PORT`,
  `clark.screen.control`; `/control` with header `X-Clark-Key` = keyring `clark.core` `control.key`, which
  setup makes; never published through the tunnel); 56341-56349 are free, but Windows can reserve them (`netsh int ipv4 show
  excludedportrange tcp`: 56341-56440 on the Main Computer on 2026-12-26), and then no program can listen there.
- The tunnel is configured in the Cloudflare dashboard (token-managed, no local config file): Zero Trust, Networks,
  Tunnels, `clark`, Public hostnames. This list is the canonical copy of the published-application routes as they
  must stand in the dashboard, top to bottom, at the owner's internal hostname `<ten characters>-clark.aston4215.com`
  (the public `clark.aston4215.com` is the Worker in front of it, "Addresses" below):
  1. path `^/devices` -> `http://localhost:56330`
  2. path `^/hooks/` -> `http://localhost:56326`
  3. path `^/mem` -> `http://localhost:56335` (`memory`'s MCP listener; the only line it needs)
  4. path `^/ui` -> `http://localhost:56337` (`ui-api`; added by the owner in the Cloudflare dashboard, D-FD)

  Routes match top to bottom. A change in the dashboard is copied here
  in the same change.
- Another domain: Python reads `api_host` (the public address: a hostname, or `<hostname>/<ten characters>`) and `site` (the origin of the consent page and of
  `/projects/clark/clark-mem`) from `%LOCALAPPDATA%\Clark\config.json`; without them it uses `clark.aston4215.com` and
  `https://aston4215.com` (`shared/src/clark/common/config.py`). A malformed value stops the process that reads it. The
  apps compile the hostname in from `clark.apiHost` (`clients/android/gradle.properties`, or `-P`). The webhook address
  is the setting `hooks.public_url`, and the Worker's addresses are in `worker/clark-mem/wrangler.toml`. The redirect
  URIs registered at Google must name the same host.
- Owner steps: run setup in the Clark app (the sign-in project URL and publishable key are baked into the app at build time from the build machine's `clients/android/local.properties` `clark.authUrl` and `clark.hostedPublishableKey`; the Google client is each owner's own and stays a field of its Secrets screen; the tunnel token comes with the first sign-in);
  make sure no other cloudflared runs with the same token (one connector per token); then
  the `Clark Supervisor` task. Check that Home, Processes lists `tunnel` and `system`, and that
  `curl -i https://clark.aston4215.com/hooks/x` answers 404 from Clark.
- Home → Processes lists `tunnel` once the exe and the token are in place; the supervisor writes its heartbeat while
  `http://127.0.0.1:56327/ready` answers 200 (connected to Cloudflare). Why it is not is in `data/logs/tunnel.out`.
- An update keeps the program files it replaces in `%LOCALAPPDATA%\Programs\Clark.previous` until it is done. When it
  stops before its migration step, the installer puts them back, syncs their environment and starts the tasks again,
  `--quiet` too; `setup.log` says so. From the migration step on Clark stays paused: older files never go over a newer
  database (Going back, below).
- Hosted: an update never applies migrations itself. Its step reads the applied versions (`applied_migrations()`), and
  when some are missing it stops, lists them and gives the `supabase link` and `db push` commands for the installed tree.
  Clark stays paused until Run again finds none missing.

## Addresses and the Worker `clark-hub` (D-HQ)

Every Main PC is reached under `aston4215.com`, through the owner's Cloudflare account:

| URL | What answers |
|---|---|
| `aston4215.com/projects/clark/`, `/privacy/`, `/projects/clark/oauth/consent/` | The website (GitHub Pages) |
| `aston4215.com/projects/clark/clark-mem*` | The Worker `clark` (`worker/clark-mem`), to the owner's memory |
| `clark.aston4215.com` | The Worker `clark-hub` (`worker/clark-hub`), to the owner's Main PC |
| `clark.aston4215.com/hub/address`, `/hub/push` | `clark-hub` itself: an address at the first sign-in; a push through the owner's Firebase project |
| `clark.aston4215.com/<ten characters>` | `clark-hub`, to an invited person's Main PC |
| `<ten characters>-clark.aston4215.com` | The tunnels, internal: `clark-hub` calls them, nobody types them |

- The ten characters come from a hash of the user id, so an account gets the same address each time. `clark-hub` keeps
  no state. It makes an invited person's tunnel (`clark-<user id>`), its three routes and its DNS record, and never
  changes the owner's.
- The first sign-in on a Main PC runs `python -m clark.setup address` between `signin` and `task`. With `tunnel.token`
  in the keyring it does nothing. Otherwise it stores `api_host`, then `push.key`, then `tunnel.token`, and gives a new
  database its own values: `hooks.public_url`, `schedules.default_timezone` and, for an invited person, an empty
  `google.pubsub.project`. `%LOCALAPPDATA%\Clark\address-pending` is there from the sign-in until Clark runs with the
  address: the next start of the app goes on from there, without a new code. After "Later" it tries at the start and
  again 1, 2, 4 and 8 minutes after each failure. Each answer of the hub has a new tunnel secret: of two PCs only the
  last one's works.
- Secrets of `clark-hub`, stored by `scripts\deploy-hub.cmd secrets`; `wrangler.toml` names each: `CF_TOKEN` (Cloudflare
  Tunnel Edit on the account, DNS Edit on `aston4215.com`), `CF_ACCOUNT`, `CF_ZONE`, `OWNER_ID`, `OWNER_TUNNEL`,
  `FCM_ACCOUNT` (a service account that may only send Firebase messages), `PUSH_SECRET` (32 random bytes), and the
  optional `INVITED` (user ids, comma-separated). `MAX_TUNNELS` in `wrangler.toml` caps the tunnels.
- Anyone can sign up in the sign-in project (it is the website's, D-HS), so `clark-hub` serves only `OWNER_ID` and
  `INVITED`. Never deploy a version without that check.

Inviting a person, and ending it: [inviting.md](inviting.md). How the owner's own Clark moved to these addresses:
[owner.md](owner.md#moves).

## Tests use an isolated local stack

Run `scripts\check.cmd` (or `uv run python scripts/test_stack.py`) for ruff, pyright, pytest, pgTAP,
Android unit tests and Worker tests. The Python code is a uv workspace of three members, `shared/` (clark-shared:
`clark.common`, `clark.protocol`), `core/` (clark-core: the Main Computer processes) and `clients/windows/`
(clark-windows: `clark.device`, `clark.screen`); each has its own `tests/` and pytest runs from the member's folder
(`cd core` then `uv run python -m pytest tests/agent -q`). Lint: `uv run ruff check`, `uv run pyright`.
Layout: `uv run ruff format` (D-GW); Kotlin: `gradlew --configure-on-demand :formatKotlin` in `clients/android`, twice if
`:checkKotlin` still names a file (D-GX; it needs no `local.properties`).
`git config blame.ignoreRevsFile .git-blame-ignore-revs`, once per clone, keeps `git blame` past the reformatting. The gate prepares the dedicated `clark-test` Supabase project in
`clark-db:/opt/clark-test`, using ports 56430–56439. The installed project and its supervisor are not paused,
migrated or cleaned by this gate. `CLARK_TEST_PROFILE` is generated from that project's status and validated;
missing or mismatched endpoints never fall back to the installed credentials. Native backup/restore tests
also use `supabase_db_clark-test`, including their scratch restore database.

Because the installed Clark may run during the gate, no test may reach its loopback services: they use the
installed database. `core/tests/conftest.py` points Core's voice link (`clark.agent.run.core_run.VOICE_URL`) and
device-link's relay at a dead port, and its
`no_installed_services` fixture refuses every loopback connection to 56320–56349 that the test process does not
listen on itself, failing the test even when a reconnect loop swallows the refusal. Before 2026-12-14 a Core Executor test
reached the installed `voice` on 56331 and opened a conversation on the owner's device.

`.superpowers/db-test.lock` serializes setup, migrations and tests. `--reset` resets only this isolated
project; use it after an interrupted test left fixture data. `--pytest ARGS...` and `--pgtap` run focused
checks (`--pytest core/tests/agent/test_x.py -q` runs in the member the path belongs to). `--stop` stops the test project while retaining its volumes. Git hooks still call `scripts/check.cmd`.
Any skipped pytest test fails the full gate (stack down, a model or tool not installed), except the `screen` tests,
which need the owner's desktop.

## UI apps

- `ui-api` (D-EZ) has one listener, 127.0.0.1:56337, published by tunnel route `^/ui`. The Windows app connects to
  `ws://127.0.0.1:56337/ui` when that answers (the Main Computer), otherwise to the tunnel URL: the same listener
  either way, and every op works from every signed-in device.
- The UI modules (`clients/ui/shared`, `clients/ui/desktop`) are projects `:ui-shared` and `:ui-desktop` of the one
  Gradle build in `clients/android`: every `gradlew.bat` command runs there. Only a
  release needs its `local.properties`.
- The Windows app shares the device app's session in keyring `clark.core/device.session` (D-FF): one sign-in, from
  setup's sign-in window or `python -m clark.device signin`. The app runs `ui-token` for each access token; both
  refresh under `%LOCALAPPDATA%\Clark\session.lock`. A `clark.core/ui.session` entry from an earlier install is unused.
- The Android app is the UI (`ui/UiActivity.kt`, the launcher) on the access token the device-link loop refreshed
  last (`ui/AccessTokens.kt`). Compose Multiplatform 1.13.0's Android artifacts need compileSdk 37.1: install
  "Android 37.1" in Android Studio's SDK Manager (SDK Platforms) before building the app.
- The phone app is a signed release `.apk` (`scripts\build-apk.cmd`, `--install` over adb). Its key stays on the build
  machine: `%LOCALAPPDATA%\Clark\android\release.p12` and keyring `clark.core/android.release_key`, made on the first
  run; back up both together, since an app signed with another key cannot update it. The first release install cannot
  update a debug build: uninstall the debug app first, then sign in and grant the permissions again (the device row is
  kept, matched by the hardware hash). "Allow restricted settings" comes first in the permission guide.
- Demo: restart the `Clark Supervisor` task, then `scripts\ui-demo.cmd` (Windows; it opens on setup when this
  computer is not set up). The installed app: `scripts\build-exe.cmd` builds `Clark-Setup-<version>.exe` (at the top of the repository, or `-Pclark.setupDir=<dir>`).

## External tools change format between versions

- Supabase CLI 3.5.0 rejected a hand-written `config.toml` (`inbucket` became `local_smtp`) and prints no API keys
  while `[auth]` is disabled. A running stack ignores `config.toml` changes until it is restarted.
- Rule: library APIs, CLI commands and config formats are checked with Context7 and, where the real tool is
  reachable, against it before the owner runs anything: the CLI's own `supabase init` template, `--help`, the
  installed package source, and `supabase status` on a copy of the config (`core/tests/setup` keeps a check of
  `supabase/config.toml` against the installed CLI).

## The Claude desktop app runs in an MSIX container

- `wsl.exe` commands, `keyring`, `%LOCALAPPDATA%\Clark\config.json` and `127.0.0.1` ports of the stack work from it.
  Installing WSL distros, Task Scheduler entries and GUI apps are owner-run `.cmd` files under `scripts/`.
- Read-only checks against the real distro (listing, `--help`, validating a config copy in `/tmp`) are done before
  handing a script to the owner.

## Windows tools are visible inside WSL

- WSL appends the Windows PATH, and Docker Desktop is installed on Windows, so `docker` inside a distro can resolve to
  Docker Desktop's Windows binary.
- Rule: scripts inside `clark-db` set a Linux-only `PATH`, detect tools by package or absolute Linux path, and call
  `/usr/bin/docker` directly. `clark-db` has `appendWindowsPath=false` in `/etc/wsl.conf`.
- Rule: nothing that runs inside WSL reads the repository through a drive mount: files go in over stdin (setup streams
  a tar of `supabase/` and `wsl.sh` into `/opt/clark-db`), and `wsl.exe` is started with a cwd on C:.

## A WSL distro stops when nothing is attached to it

- Docker containers do not keep a distro running. When the last `wsl.exe` process for `clark-db` exits, WSL stops
  the distro shortly after and the Supabase stack goes down with it.
- Rule: in Local mode the supervisor keeps one `wsl.exe -d clark-db` process attached for as long as Clark runs.
  The stack's containers come back on their own when the distro starts.

## The clock of WSL follows Windows, and nothing else may set it

- All distros share one clock. WSL's own time service keeps it on Windows' (`/dev/ptp_hyperv`). Ubuntu's
  `systemd-timesyncd` sets the same clock from the internet, and each takes the other's correction for an error:
  measured 2026-12-30, the clock ran 3.5 % fast and stepped back 1.1 s every 32 s, so a newer row could get an older
  `created_at`. With timesyncd stopped it stayed within 0.3 ms of Windows after 43 s.
- `wsl.sh start` (setup, an update, the stack watchdog) therefore switches `systemd-timesyncd` off in `clark-db`. In another running distro it does the same
  harm. Check: `journalctl | grep "Time jumped backwards"`.
- How right the time is, is then up to Windows (Settings, Time & language, Sync now).

## Another Docker daemon shares clark-db's network namespace

- All WSL2 distros share one network namespace (interfaces, routes, iptables). Any other distro may
  run its own dockerd (iptables backend) next to `clark-db`'s.
- Docker Desktop's `docker-desktop` distro shares the same namespace. Starting Docker Desktop can bring the two-daemon
  conflict back: its daemon still rewrites the shared chains when it starts; the intra-pool `DOCKER-USER` rule below
  keeps `clark-db`'s containers reaching each other.
- Both daemons write the same `filter` chains. The daemon that starts last rewrites `DOCKER-FORWARD` with only its own
  bridges; with `FORWARD` policy `DROP` and `bridge-nf-call-iptables=1`, traffic between our containers is then
  dropped (`tcp connect (supabase_db_clark:5432): timeout` in realtime and rest) while ports published to Windows
  still answer. Both daemons also used `docker0` (172.17) and 172.x pools.
- Rule: `wsl.sh` (provision) gives `clark-db`'s dockerd its own pool and keeps it out of the shared rules:
  - `/etc/docker/daemon.json`: `default-address-pools` `10.203.0.0/16` in `/24`s (no route on this PC or in the
    namespace uses it; Windows has `10.249.182.0/24`), and `"bip": "10.204.0.1/24"` for the default bridge
    `docker0`. The default bridge must stay: the Supabase CLI maps `host.docker.internal` to `host-gateway`, which
    Docker derives from `docker0` (with `"bridge": "none"` the db container fails with "unable to derive the IP
    value for host-gateway"). Other keys in the file are kept.
  - `/usr/local/sbin/clark-docker-user`, run by `docker.service` (drop-in
    `/etc/systemd/system/docker.service.d/clark.conf`, `ExecStartPost=-`, so a failure cannot take Docker down) and
    by every `wsl.sh` run under `set -e`: inserts one rule
    `DOCKER-USER -s 10.203.0.0/16 -d 10.203.0.0/16 -j ACCEPT` when missing (container to container only; ports
    published to Windows go through docker-proxy). Docker keeps `DOCKER-USER` for user rules and only ensures the
    chain and its jump from `FORWARD`.
  - The files above are root-owned with fixed modes on every run; a symlink in their place stops setup.
  - `wsl.sh start` removes `supabase_network_clark` after `supabase stop` when its subnet is outside the pool, so
    `supabase start` recreates it from the pool. Volumes are kept (never `--no-backup`). The temporary
    `172.18.0.0/16` `DOCKER-USER` rules from the 2026-12-08 hot fix are removed after that rerun.
  - After `supabase start`, `wsl.sh` checks a TCP connection from `supabase_realtime_clark` to `supabase_db_clark:5432`
    and fails setup with an error message when it does not open.
- Recovery when containers still cannot reach each other (inside `clark-db` as root, PATH set to Linux only):
  1. `iptables -S DOCKER-USER` must show the `-s 10.203.0.0/16 -d 10.203.0.0/16` ACCEPT rule; if not, run
     `/usr/local/sbin/clark-docker-user`. `docker network inspect supabase_network_clark` must show a `10.203.x.0/24`
     subnet; if not, rerun setup (the Clark app).
  2. If realtime then logs `ReplicationSlotBeingUsed ... active for PID N`, a half-open walsender from before the repair
     still holds the slot. Check it is the stale one (`select pid, client_addr, backend_start from pg_stat_replication`
     and `select slot_name, active_pid from pg_replication_slots`), then end only that PID as `supabase_admin`:
     `docker exec supabase_db_clark psql -U supabase_admin -d postgres -c "select pg_terminate_backend(N)"`. A full
     rerun of setup (the Clark app) also clears it, because `supabase stop` restarts the database. Setup does not do
     this automatically: from inside the database a half-open walsender looks like a live realtime connection.

## A request sent to WSL in two writes waits 40 ms

- `127.0.0.1` ports of `clark-db` go through `wslrelay.exe`. When a request's headers and body arrive as two writes,
  the body waits for the Linux side's delayed ACK of the headers. Measured 2026-12-22 on the REST API (medians of 30):
  POST, PATCH and DELETE 44 ms in two writes, 1 to 2 ms in one; one delayed ACK per request (`DelayedACKs` in
  `/proc/net/netstat`) only with two. Straight to the distro's own address, two writes take 1 to 2 ms too, but that
  address changes when WSL restarts. Nagle on or off on the Windows socket changes nothing.
- httpx (httpcore) always sends headers and body in two writes.
- A request over 16 KiB meets the same wait even in one write: `wslrelay.exe` passes it on in 16 KiB parts. Measured
  2026-12-29 on the test stack (medians of 25): 20 KB took 48 ms on a used connection and 4.6 ms on a new one.
- Rule: a client that sends bodies to the stack often joins them: `Db.connect` does, with `kernel/one_write.py`, which
  also opens a new connection for a request of 14 KiB or more.

## PGRST003: Windows' disk stalls and the database with it

- 16 times between 2026-12-27 12:41 and 2026-12-28 23:25 every process of the installed Clark failed at once with
  `PGRST003`: PostgREST got no connection from its pool in time (its defaults: 10 connections, 10 s).
- Cause: drive C:, where the distro's `ext4.vhdx` lies, took over 10 s for single writes and flushes. Of 107 hours with
  a record, 25 had such a request, and all 14 stalls with a record fall in them. Database tests ran in 4 of the 16.
- Open: why C: was slow, from 2026-12-27 11:00 until the reboot at 2026-12-28 23:28, in idle hours too.
- Check: Windows keeps hourly latency buckets in the event logs `Microsoft-Windows-VHDMP-Operational` (300, 301: the
  vhdx) and `Microsoft-Windows-Ntfs/Operational` (170). Look for the process on C: before a reboot.
- `/auth/v1/health` does not use that pool: it says nothing about this.
- Rule: the supervisor flushes 4 KB to that drive every 10 s (`supervisor/disk.py`). One of 5 s or more goes to
  `supervisor.log` and to `system_status`, and Core gets one error report per slow spell (an hour in time ends it).

## A cancelled request costs httpcore's pool a connection for good

- httpcore 1.0.9 (the newest, 2026-12-26) keeps the slot of a request that asyncio cancels between two of its steps. Measured
  in the installed `ui-api` after two days: 38 of 100 slots dead, up to 252 requests queued, 62 to 71 % of a core.
- With more than 20 connections (httpx's keep-alive limit) it also closes each after one answer (its #1000, fixed but unreleased).
- Rule: `kernel/one_write.py` runs each request to its end and queues outside the pool. Re-check on an httpcore upgrade.
