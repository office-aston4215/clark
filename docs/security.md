# Security

What Clark trusts, where its keys are, and what is weak today. Each installation serves one owner; an
invited person runs their own on their own computer (D-HQ). Processes and ports are in
[architecture.md](architecture.md).

## In short

An assistant that can use your screen can also do harm with it. These are the controls, and what each one leaves open.

| Control | What it does | What it leaves open |
|---|---|---|
| Permissions | Each Agent is given its devices, accounts, folders and saved sign-ins by name. What is not given is refused | Memory: an Agent can read and write it unless you limit that |
| Approval | A tool on an Agent's approval list waits for your answer, then runs at most once | A tool that is not on the list does not wait. Core and most ready-made Agents start without a list for mail. Single taps and clicks within a screen task are not asked about |
| Taking over | A red border shows that Clark controls a screen. If you are using the device, you get three seconds' notice. One key takes it back and ends the task | |
| Emergency stop | Any of your devices can stop everything. Device and browser control count the stop as on when they cannot read it | |
| Passwords | Saved passwords stay in Windows Credential Manager. A model sees only their names | Any program that runs as your Windows user can read them |
| Outside text | Emails, pages and files are marked as data, not instructions, before a model reads them | It lowers the risk of prompt injection and does not remove it |

**What the ready-made Agents start with.** All but Core are off.

| Agent | Starts with |
|---|---|
| Core | No permissions but memory, and no approval list |
| Secretariat Director, Schedule Manager, Financial Manager | `gmail_send` and `drive_delete` wait for you; so do calendar deletions for the first two and every calendar change for Schedule Manager |
| Intelligence Director, R&D Director, Secretariat Director | Deleting and merging memories waits for you |
| Device Manager, Information Manager, Research Agent, System Manager | `bash` **and** web access: see weakness 2 below before you switch them on |
| PC Agent | Clark's browser |

**Sensible first settings:** put `gmail_send` on the approval list of every Agent that may use mail, take `bash` from an
Agent that reads mail or web pages unless you need both, and switch on only the Agents you use.

The rest of this page is the detail, for whoever wants to check it. The most important part is
[Known weaknesses](#known-weaknesses).

## Trust boundaries

| Boundary | What is on the other side | What guards it |
|---|---|---|
| Internet → tunnel | Anyone | Only four paths are published (`/ui`, `/devices`, `/hooks/`, `/mem`); each listener checks its own caller |
| Internet → `clark-hub` | Anyone | The Worker in front of every Main PC. `/hub/address` takes only a token of the sign-in project with a second factor; `/hub/push` only a push key it signed; both only for the owner and the user ids in `INVITED`, because anyone can sign up in that project (D-HS); everything else is passed to one Main PC, which checks its caller as before (`worker/clark-hub/`) |
| New device → pairing lookup | Anyone | `/ui/pair` and `/ui/pair/find` answer without a sign-in. A code (6 digits, 10 minutes, one at a time, used once, in memory only) gives this computer's hostname and nothing else; lookups are limited to 10 per address and 60 overall in 10 minutes; the sign-in follows unchanged (`core/src/clark/ui_api/pairing.py`) |
| App or device → Main Computer | A device the owner signed in | The owner's hosted token with a second factor; the owner can remove a device, and it is refused from then on (`core/src/clark/kernel/owner.py`) |
| MCP client → memory | A program the owner granted | OAuth token plus a row in `mem_clients`; only a session with a second factor can grant one (`core/src/clark/memory/server/app.py`) |
| Webhook sender → `system` | Another service | A secret per trigger (`core/src/clark/trigger/hooks.py`) |
| Web page → loopback ports | A page open in a browser on this computer | The key-checked sockets refuse any request with an `Origin` header |
| External text → model | Mail, pages, files, screens, tool results | The text is fenced and named as external (`fenced`, D-AG). This lowers the risk of prompt injection; it does not remove it |
| Agent → tools | A model that may be wrong or misled | Permissions and approvals, below |
| Program on the Main Computer → Clark | Anything running as the same Windows user | **Nothing.** See the weaknesses |

## Keys

Secrets are in Windows Credential Manager under the service `clark.core`, not in the repository or `config.json`.

| Entry | Use |
|---|---|
| `service_key`, `db_url` | The database, with full rights |
| `db.jwt_secret`, `db.roles` | Only once the owner made them: this computer's own secret for database keys; the processes that get a key of a narrower role |
| `control.key`, `mem.loopback_key` | Between Clark's processes on loopback |
| `key.<id>` | Model and speech provider keys |
| `google.oauth_client`, `google:<account>` | Google sign-in and each account's refresh token |
| `webhook:<id>`, `mcp.<server>.env.<name>` | A trigger's secret; an MCP server's environment values |
| `ui.seal` | The private key apps seal secrets to |
| `device.session` | This computer's sign-in as a device |
| `backup.key`, `tunnel.token` | Backups; the Cloudflare tunnel |
| `push.key` | An invited person's Main PC sends its phone notifications with it, through `clark-hub` |

Credentials for sites and apps are there too, as `cred.<name>`; the database holds only their names and where they may
be used.

Two are elsewhere. A ChatGPT sign-in is a plain file (`auth.json`) under `%LOCALAPPDATA%\Clark\codex`, in a folder
only the Windows user may open (`core/src/clark/kernel/keys.py`). The Android session is encrypted with a key held by
the Android Keystore and is left out of phone backups (`SessionStore.kt`).

Devices never get a long-lived provider key: `voice` gives them speech tokens that expire
(`core/src/clark/voice/tokens.py`).

## What is encrypted

- **On the way:** TLS to the tunnel's edge and to providers. Clark on the Main Computer is reached over plain
  loopback.
- **Secrets from an app:** sealed to the Main Computer's key (X25519, HKDF-SHA256, AES-256-GCM), so the tunnel
  provider cannot read them (`shared/src/clark/protocol/seal.py`, D-FA). Everything else an app sends, chat included,
  is readable where the tunnel ends TLS.
- **Backups:** AES-256-GCM, with the keyring entries inside (`core/src/clark/backup/crypt.py`). Without `backup.key` a
  backup cannot be opened. ChatGPT sign-ins are not in it.
- **Not encrypted by Clark:** the database, the data folder, logs and the browser profile. They have only the disk
  encryption Windows gives.
- **Push messages** carry ids and counts, no message text.

## Private addresses (SSRF)

An address from a model or a page must not reach the owner's network. `core/src/clark/connectors/web_guard.py`
resolves a host once, refuses it if any address is not public (private, loopback, CGNAT, NAT64), and connects only to the
addresses it checked (the next one when one does not answer), so a changed DNS answer does not help. Every
redirect is checked again. `web_fetch` uses it directly; Clark's browser uses the same rules through its own proxy (`core/src/clark/browser/proxy.py`).

It does **not** cover MCP servers, or commands an Agent runs in a shell.

## Permissions and approvals

Each Agent row has `permissions`; the known keys are in `core/src/clark/kernel/permissions.py`. They decide the tools
an Agent gets, and which devices, accounts, credentials, folders and MCP servers it may name. Most absent keys grant
nothing. `memory` and `memory_sensitivity` are the exception: absent means write, with no limit.

A tool listed under `approval` waits: the call is stored, the owner decides in an app, and it runs at most once
(`core/src/clark/agent/approvals.py`). **Nothing waits unless it is on that list**; the lists the ready-made Agents
start with are above. The browser has no site list and
does not ask before it submits a form (D-GD).

The emergency stop is described in [architecture.md](architecture.md#failure).

## Known weaknesses

1. **One database key for every process.** All of them use the same `service_role` key, which passes row-level
   security. A fault in one process can read and change every table. The names in the audit log are given by the
   processes themselves, so they help find a bug and do not prove who acted.
   Narrower database roles for `mcp-host`, `browser`, `computer-use` and the Agents exist and are **off** until the
   owner switches them on (`python -m clark.setup own-secret`, then `db-roles`;
   [data-model.md](data-model.md#process-roles)). Switched on, they still leave this open: the other processes keep the
   full key; an Agent's key reaches the rows of every Agent; and it reads memories above its Agent's
   `memory_sensitivity`, because `memory_bundle` takes the limit from its caller and the stored bundles and
   transcripts of all Agents are readable to it.
2. **An Agent with `bash` is the owner.** Its commands run as the same Windows user, without a sandbox. Such a command
   can read Credential Manager, and so the database key, `control.key` and every stored credential. It can also change
   Clark's files. `paths` limits the file tools only, not the shell. Give `bash` only to an Agent that reads nothing
   from strangers.
3. **Any program of the same user can do the same.** The loopback keys keep out web pages and other Windows users, not
   the owner's own programs.
4. **The Local database uses the Supabase CLI's development defaults.** `supabase/config.toml` sets no JWT secret of
   its own, and the CLI then uses one that is the same on every computer. A program that reaches the database's ports
   needs no secret of Clark's. The ports must never be opened to the network. `python -m clark.setup own-secret` gives
   the API's keys a secret of this computer's own; it is off until the owner runs it, and it does not change the
   database password.
5. **Prompt injection is reduced, not solved.** An Agent that reads external text and may also send or change things
   can be talked into it. The browser is signed in as the owner on the sites the owner uses in it. Use `approval` for
   the calls that matter.
6. **MCP servers are trusted code.** A local one runs as the owner's user with the environment values it was given.
7. **The tunnel provider sees traffic in the clear**, except sealed secrets.
8. **The owner of `clark-hub` is trusted by everyone they invite.** The tunnels end in the owner's Cloudflare account,
   so the owner can read an invited person's traffic, except sealed secrets. The owner also administers the sign-in
   project, so they can sign in as that person and give their Agents work. Both are told before an invitation
   ([inviting.md](inviting.md)). Invited people cannot reach each other: each Main PC takes only its own owner's token.
9. **`clark-hub` can change every DNS record of `aston4215.com` and every tunnel of the account.** Cloudflare gives DNS
   rights for a whole domain. The code touches only the names it makes, but a leaked `CF_TOKEN` is not held by that:
   the website and Clark's own addresses could be pointed elsewhere. When the Worker stops, nobody reaches a Main PC
   from outside; work on the Main PC itself goes on.
10. **Main PCs share one web origin**, `clark.aston4215.com`. `clark-hub` drops `Set-Cookie` and
    `Service-Worker-Allowed` from their answers, so a page of one leaves nothing that acts on another.
