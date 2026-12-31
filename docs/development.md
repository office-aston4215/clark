# Developing Clark

How to get the code, check it and build the apps. To only use Clark, read [install.md](install.md).

## What is where

| Folder | What |
|---|---|
| `core/` | The processes of the Main Computer: supervisor, Agents, voice, memory, browser, device link, app server (Python) |
| `shared/` | The message contracts and helpers both Python sides use |
| `clients/windows/` | The `device` process: microphone, speaker and screen of a Windows computer (Python) |
| `clients/ui/` | The app's screens (`shared/`) and the Windows app (`desktop/`), Compose Multiplatform |
| `clients/android/` | The phone and watch app, and the Gradle build of all Kotlin code |
| `contracts/` | Sample messages that both sides of each protocol are tested against |
| `supabase/` | Database migrations and their tests |
| `worker/` | Cloudflare Workers: `clark-hub` in front of every Main PC, `clark-mem` in front of the memory server |
| `scripts/` | Checks and builds |
| `bench/` | Measurements that a person starts at the PC |

Start reading at [architecture.md](architecture.md): it follows a message, a voice turn, a scheduled task and a device
action through the code.

## Requirements

- Windows 11
- [uv](https://docs.astral.sh/uv/); it installs Python 3.12 from `.python-version`
- WSL with the `clark-db` distribution, for the database tests. The installer makes it ([install.md](install.md))
- Node.js, for the Workers' tests
- For the apps: Android Studio (its JDK is used by default), the "Android 37.1" SDK platform, and JDK 27 for the
  Android unit tests and the Windows installer

## Set up a checkout

In the repository's folder:

```bat
uv sync
git config core.hooksPath .githooks
git config blame.ignoreRevsFile .git-blame-ignore-revs
```

`uv sync` makes `.venv` with every Python package of the workspace. Do not stop it halfway: that leaves a broken `.venv`
(repair it with `uv sync --reinstall-package <name>`). The hooks run the full checks before a push and a merge.

**An installed Clark on the same computer is separate and live.** It uses ports 56320-56349 and its own database.
Tests refuse to connect to it. Do not start processes from a checkout while it runs.

## Run the checks

```bat
scripts\check.cmd
```

This is the full gate: ruff, pyright, all Python tests, the database tests, the Kotlin tests and the Workers' tests. It
runs `scripts/test_stack.py`, which prepares a test database of its own (`clark-test`, ports 56430-56439) and then
runs `scripts/check.py`. Do not run `scripts/check.py` by itself: it has no test database then. A skipped test fails
the full gate, except the tests that would drive the screen.

| Command | Runs |
|---|---|
| `scripts\check.cmd --pytest core/tests/agent -q` | Some Python tests, with the test database |
| `scripts\check.cmd --pgtap` | The database tests |
| `scripts\check.cmd --stop` | Stops the test database |
| `uv run ruff check` and `uv run ruff format --check` | Lint and layout |
| `uv run pyright` | Types |

Tests that need no database also run directly, from the member's folder:

```bat
cd shared
uv run python -m pytest -q
```

Kotlin layout: `.\gradlew.bat --configure-on-demand :formatKotlin` in `clients\android`.

How the test database is kept apart from an installed Clark is in
[environment.md](environment.md#tests-use-an-isolated-local-stack).

## Build the apps

First write `clients/android/local.properties`. Git ignores it.

| Key | Needed for | Value |
|---|---|---|
| `clark.authUrl` | The Windows installer | The sign-in project: `HOSTED_URL` in `shared/src/clark/common/hosted.py` |
| `clark.hostedPublishableKey` | The Windows installer and the phone and watch apps | Its public key: `HOSTED_KEY` in the same file |
| `clark.firebaseApiKey`, `clark.firebaseAppId`, `clark.firebaseProjectId`, `clark.firebaseSenderId` | A release of the phone and watch apps | A Firebase project with the Android app `com.aston4215.clark` |

For the Windows installer the first two lines are enough:

```properties
clark.authUrl=<HOSTED_URL>
clark.hostedPublishableKey=<HOSTED_KEY>
```

Then:

| Command | Result |
|---|---|
| `scripts\build-exe.cmd` | The Windows installer, `Clark-Setup-<version>.exe` |
| `scripts\build-apk.cmd` | The signed phone app, `Clark-Phone-<version>.apk`; `--watch` for the watch, `Clark-Watch-<version>.apk`; `--install` to install it over USB |
| `scripts\ui-demo.cmd` | Runs the Windows app from the checkout |

The built files go to the top of the repository; git ignores them. The first `.apk` build makes a signing key. Back it up:
Android refuses an update signed with another key.

## Run it without Aston4215's services

A build as it stands signs in at Aston4215's sign-in project and asks Aston4215's address service. **Running all of this on your own
is not supported by a setting and has not been tried.** You would need your own domain at Cloudflare, Supabase project
for the sign-in and Firebase project, and these places name the present ones:

| What | Where |
|---|---|
| Sign-in project | `shared/src/clark/common/hosted.py`, `clients/android/app/src/main/java/com/aston4215/clark/link/Hosted.kt`, `worker/clark-hub/wrangler.toml`, `supabase/migrations/010000_v1_0_0.sql`, `local.properties` |
| Public address | `API_HOST` in `shared/src/clark/common/config.py`, `clark.apiHost` in `clients/android/gradle.properties`, `HUB_URL` in `core/src/clark/external/hub.py`, both `wrangler.toml` files under `worker/` |
| Consent page for MCP clients | `SITE` in `shared/src/clark/common/config.py`; the page itself is part of the website, not of this repository |

[environment.md](environment.md#addresses-and-the-worker-clark-hub-d-hq) describes how the pieces fit together.

## Conventions

- One number stands for a release: apps, packages, protocols and migrations (D-HR in [decisions.md](decisions.md)).
- A comment states its rule itself or cites a decision, such as `D-GU`. `shared/tests/test_docs.py` fails when a document
  links to a missing file or a cited decision does not exist.
- `Contract.kt`, `UiContract.kt` and `UiViews.kt` are generated: change the Python side, then run
  `uv run python -m clark.protocol.kotlin`.
- What you pass on stays under the [license](../LICENSE.md) and keeps the `Required Notice:` line of
  [NOTICE.md](../NOTICE.md).
