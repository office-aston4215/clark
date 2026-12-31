# The owner's own installation

Records of the one installation that Aston4215 runs, with the online services every Clark uses. **You do not need this
page to use or change Clark.** It is kept because these services have an order of steps, and because some checks are
still open.

- [Where things are](#where-things-are)
- [Google and Firebase](#google-and-firebase)
- [Moves](#moves)
- [Checks and their results](#checks-and-their-results)
- [Open measurements](#open-measurements)

## Where things are

- The first design, in Korean, with its diagrams: the artifact "Clark 설계 초안"
  (https://claude.ai/artifact/4KAHQ8qMrhWPjzphBPeT2T).
- The repository and the installed Clark are at `C:\project\clark` (NTFS) since 2026-12-19 (D-AB, amended); the
  previous Clark is at `D:\projects\clark-prototype`. The installation there was made fresh: a new `clark-db` distro
  and database, keys and settings registered again.
- Owner decision 2026-12-08: the previous Clark's Docker is turned off (in distro `clark`, `docker.service` and
  `docker.socket` are disabled and the distro is stopped). Destructive work on the previous Clark is allowed.

## Google and Firebase

The Google Cloud project is `clark-517201` (D-AT). It also holds the Firebase project through which the phones of invited
people get their pushes.

- Owner setup, once:
  1. Firebase is added to GCP project `clark-517201` with the Android app `com.aston4215.clark` (Firebase console).
  2. The `firebase.messaging` scope is on the OAuth consent screen (Data access).
  3. The Connections page connects the core account again with "Use this account" on both roles.
  4. setup's sign-in screen (Main Computer) asks the hosted project's publishable key once (kept in setting `devices.auth`),
     then the owner's email, password and TOTP code. Only the user id is stored; `device-link` refuses every other
     user.

## Moves

**Moving to the website's sign-in project** (D-HS, owner-run, in this order; nothing works from outside in between):

1. In the project `lnnqtagjkkyzbnltcphf`, have your account ready: a password (a Google-only account has none) and a
   **verified** authenticator app. Note its user id (Authentication, Users).
2. Authentication, OAuth Server: turn it on with dynamic client registration, and set the authorization path to
   `/projects/clark/oauth/consent/`. A project has one path for every OAuth client. The website's Clark consent page must
   use this project too (`lib/clark.ts` there).
3. Store the new user id (`npx wrangler@4.172.1 secret put OWNER_ID --name clark-hub`), then run `scripts\deploy-hub.cmd`
   with it, without `secrets`: the other values stay. Your tunnel's hostname comes from the user id: add the one it shows
   to your tunnel, with the four paths of [environment.md](environment.md#the-cloudflare-tunnel-runs-under-the-supervisor).
   People already invited need new accounts, and their new ids go in `INVITED`.
4. Build and install this version on the Main PC. Its migration unsets the owner. Sign in there **first**, then on every
   other device; the old sessions are refused.
5. The Main PC's push key still names the old user id. Get a new one: remove `tunnel.token` and create
   `address-pending` as in [inviting.md](inviting.md) ("An account has one Main PC"), then restart Clark and accept the move.
6. Run `scripts\deploy-worker.cmd`: the memory MCP moves to `https://aston4215.com/projects/clark/clark-mem` (D-HT). Deploy it
   with step 4, because the server names its own address. `/clark/clark-mem` must then answer 404. Correct the home page
   and privacy addresses of the Google consent screen: `/projects/clark/` and `/privacy/`.
7. Connect the AI apps (MCP) again: their clients were registered in the old project. Remove the old ones on the Memory
   page, Clients. When all of it works, pause the old project `somwfqssrvdlwpptshyl`.

**Moving from `clark-api.aston4215.com`** (owner-run, in this order; both addresses work until the last step):

1. Store the secrets, then run `scripts\deploy-hub.cmd`. It shows the owner's internal hostname and waits. Add that
   hostname to the present tunnel with the four paths of
   [environment.md](environment.md#the-cloudflare-tunnel-runs-under-the-supervisor), then go on. `https://clark.aston4215.com/ui/pair` must
   open.
2. At Google, add `https://clark.aston4215.com/ui/google/callback` to the Web client. Keep the old one for now.
3. Install this version on the Main PC, the phone, the watch and other computers. A stored old address is read as the
   new one (`OLD_API_HOST`), so nobody signs in again.
4. Set Webhook URL in Settings to `https://clark.aston4215.com/hooks`, and correct the address at each service that
   sends webhooks and in each OAuth app registered by hand. Sign in again to the MCP servers that ask for it.
5. Run `scripts\deploy-worker.cmd`, publish the website, and set the authorization path in Supabase to
   `/projects/clark/oauth/consent/`. Check that an MCP client connects, then remove the old consent page. Correct the home page
   and privacy addresses of the Google consent screen.
6. At least 8 days after step 4 (a calendar channel keeps the old address until it ends), when Cloudflare shows no more
   requests to `clark-api`, delete its routes in the tunnel, its DNS record, and the old redirect URI at Google.

## Checks and their results

- Real-API checks (owner run of a one-off script, 2026-12-12; the script was removed in the 2026-12-18 cleanup): C1
  Gmail REPLACES a client `Message-ID` and KEEPS an `X-Clark-Effect` header; `rfc822msgid:` does not find the mail,
  `in:sent to: subject:` does, so a send is found by its header (the Message-ID path was removed); C2 PRECISE (`after:` takes an epoch time, as `gmail.py` uses); C3 and C4 a `timeMin`/`updatedMin` listing
  returns `nextSyncToken` and the follow-up sync works, `updatedMin` 40 days back answers 410 `updatedMinTooLongAgo`;
  C5 `appProperties` search finds the file, Docs export to `text/markdown` and `text/plain` both work, `values:batchGet`
  reads every sheet.

- The memory MCP with a real token. The real-token check (B-I3) passed on 2026-12-10 after D-CL: a
  throwaway public client "Clark token check" signed the owner in through the consent page with `resource` set; its
  token (`aal1`) had the expected `client_id`, `iss` and `session_id`, and the memory MCP answered 200 through the
  tunnel. That client stays registered in the hosted project (Authentication, OAuth Apps) and granted in
  `mem_clients` (Memory → Clients, Remove). The one-off check script was removed in the 2026-12-18 cleanup. The Worker was deployed the same day (version
  `4d6fef41`) and the Prototype's secrets checked: the public metadata answers 200, `/clark/clark-mem` answers 401
  naming it, and `aston4215.com/clark/` is gone (404).
- Echo check (`python -m clark.voice.checks echo`). Results:
  - Main Computer (BOOK-ASTON4215, 2026-12-10): FAIL with the endpoint's default effects (3.0 s of residual speech,
    whisper heard '감사합니다.'); PASS with Windows' Audio enhancements set to Voice Clarity (Voice Focus Automatic),
    peak 0.000. With Voice Clarity on and the owner saying "안녕" over the playback, whisper heard only '안녕 안녕':
    Clark's voice is removed and the owner's passes, so a cut-in works. Keep Voice Clarity on.
  - Laptop: the Main Computer is itself a laptop, and the owner counts its pass for the laptop case (2026-12-10). No
    second laptop was available to run it.

- Cloud speech check (`python -m clark.voice.checks cloud`). Results (Main Computer,
  2026-12-10): ElevenLabs STT PASS; Azure TTS PASS with `ko-KR-GookMinNeural`, FAIL with
  `ko-KR-Haena:MAI-Voice-2.1-Flash` (audio but no word boundaries), so the Azure default is the Neural voice.
- System voice check (`python -m clark.device system-check`): pending. The Main Computer has the en-US recognizer only.

## Open measurements

- `scripts\pc-control-check.cmd` (owner-run on each Windows computer, sitting at it): the screen tests, then it prints
  `capture.monitors()` (primary first; left, top, right, bottom per monitor; the one monitor of the builder's session
  made the multi-monitor code a test with fakes), then the guided walk-through, which now includes the settle test in
  Notepad. Send its lines to Claude.
- `uv run python -X utf8 bench\device_bench.py before|after [--only W1,A3]` (scenarios W1-W5 and A1-A5 of `git show
  b116bcf2:docs/research/computer-use.md`, section 3; results go to `bench/device-results.jsonl`). Owner-run with the
  Main Computer's device app running, the phone connected and nothing else measured. Recorded results: `before`
  (protocol 4, `main`): PENDING, to be measured from a `b7d6a18` worktree after the merge; `after`: PENDING, owner step
  after the merge (its gate syncs and restarts Clark) and the phone reinstall. The placeholders are filled in by the
  owner in a follow-up commit on `main`; no number is written before then.
- `uv run python -X utf8 bench\voice_bench.py [pilot|sweep|run|all]` (D-DV; method and results: `git show
  b116bcf2:docs/research/voice-latency.md`). Owner-run with Clark running and the phone on USB (adb allowed) with this
  repo's debug build as its digital assistant; nobody speaks. It needs a usable `elevenlabs` key (the utterances, made
  once into `bench\voice-utterances`, not committed) and a usable `azure` key in the key pool (D-DY; the key's region
  serves both Azure cells), and Core's model set. It turns the phone's bench mode and `svc power stayon usb` on and both
  off at the end, and puts back the owner's voice lists and Core's model. The adb key is `KEYCODE_ASSIST`
  (`CLARK_BENCH_KEY` overrides it); the pilot shows whether it reaches Clark's assistant session on the phone. Holds
  `.superpowers\bench.lock`.

- Not measured yet: the working sets of the voice and memory processes, which times 1.1 set `RESERVE_BYTES`
  (`clark.external.llm`, 4 GiB), and the longest prefill of the local models: when a prompt of 80 % of a model's window
  takes over 90 s, `tasks.stall_seconds` (120) is to be twice that, rounded up to 30 s, with a migration. The scripts
  that measured both are in git history (`git show b116bcf2:scripts/working-sets.cmd`, `scripts/measure_prefill.py`).
- Owner demo of the approvals and the MCP connector, run on this PC with the Supervisor running:
  1. Approvals: an Agent `demo` with `permissions` `{"approval": ["message_send"], "paths": ["<scratch folder>"], "mcp":
     ["echo"]}` and a route to Core; in the chat have it write, list and delete a file there (the file lands in the
     Recycle Bin) and message Core; then approve it in the chat.
  2. MCP connector: add `echo` on the Connections page (a command), Test, "Accept … tools and add", then ask
     `demo` to call it.
  3. Phone: approve, or see the result, from the phone.
