# Clark

**Until everything ends, always on your side.**

Clark is a personal assistant that runs on your own Windows PC. It works on your PC, phone and watch at the same time,
and stays with a task until it is done. You talk to it by text or voice.

Most assistants end with the conversation. Clark is built for work that outlasts it: a reply that comes on Friday, a
bill that arrives at night, a task that needs both the PC and the phone.

[Install](docs/install.md) | [How it works](docs/how-it-works.md) | [Security](docs/security.md) |
[Website](https://aston4215.com/projects/clark/)

## What it does

- **Uses your screens.** Clark reads, taps and types in apps the way you do, also in apps that offer no API. A red
  border shows where it is working, and one key takes the device back.
- **Reaches you the way that fits.** A notification, a spoken report, a phone call, or an alarm for what cannot wait.
- **Remembers.** People, plans and preferences, and how they are connected.
- **Starts by itself.** A schedule, an email, a calendar change, a file or a webhook can wake an Agent.
- **Works as a team.** You talk to one Agent, Core. Thirteen more are ready to switch on, for research, schedule,
  finances, devices and other work.
- **Leaves you in control.** You choose what each Agent may use and which actions need your approval. Any of your
  devices can stop everything.

One Clark serves one person. Its data stays in a database that you run. What a model needs for an answer goes to the
model you choose; a local model keeps that on your PC too.

## What you need

| | |
|---|---|
| PC | Windows 11 with virtualization on, and administrator rights for the installation |
| Account | An [aston4215.com](https://aston4215.com/signup/) account with a password and an authenticator app |
| AI model | A key or subscription for Claude, ChatGPT or Gemini, or a local model file |
| Phone and watch (optional) | Android 14 or newer, Wear OS 5 or newer, and an **invitation** |

**With or without an invitation.** Phones, watches and other computers reach your PC through an address service that
Aston4215 runs for invited people. Without an invitation, Clark works on the PC it is installed on, and what comes in
from outside does not. [The exact list](docs/install.md#with-and-without-an-invitation).

## Install

1. Get `Clark-Setup-1.0.0.exe` from the [Clark page](https://aston4215.com/projects/clark/), or
   [build it](docs/development.md#build-the-apps).
2. Run it, choose **Main PC**, keep **Local in WSL**, and wait while it downloads several GB.
3. Open Clark and sign in. Without an invitation, choose **Later** when it says that remote access is not set up.
4. In **Settings > Accounts and keys**, add a key for an AI model. On the **Agents** page, choose Core's model.
5. Say hello.

The [installation guide](docs/install.md) goes through every step, the phone and the watch, and what to do when a step
fails.

## Know this before you use it

Clark can act on your screens and accounts, so its mistakes have effects.

- **Most actions do not wait for your approval.** An Agent asks only before the tools on its approval list. Three of the
  ready-made Agents have a list, with sending mail on it; Core and the others have no such entry until you add it.
- **Text from outside can mislead an Agent.** Clark lowers the risk of prompt injection; it does not remove it.
- **An Agent that may run commands can do whatever your Windows account can.** Four of the ready-made Agents may, once you
  switch them on.

[docs/security.md](docs/security.md) lists the controls and every known weakness.

## Documents

| If you want to | Read |
|---|---|
| Install, update or remove Clark | [docs/install.md](docs/install.md) |
| Understand the ideas, the measured results and the limits | [docs/how-it-works.md](docs/how-it-works.md) |
| Know what is trusted, encrypted and weak | [docs/security.md](docs/security.md) |
| Build, test or change the code | [docs/development.md](docs/development.md) |
| Find your way in the code | [docs/architecture.md](docs/architecture.md) |
| Look up a table or a database function | [docs/data-model.md](docs/data-model.md) |
| Know why something is as it is (code cites `D-GU` and the like) | [docs/decisions.md](docs/decisions.md) |
| Configure or repair a part, look up a port | [docs/environment.md](docs/environment.md) |
| Run the address service and invite people | [docs/inviting.md](docs/inviting.md), [docs/owner.md](docs/owner.md) |

## License

Copyright 2027 Aston4215. Clark is source-available under the
[PolyForm Noncommercial License 1.0.0](LICENSE.md): you may use, change and share it for noncommercial purposes. The
license does not permit commercial use. It is not an open source license as the Open Source Initiative defines one.

Fonts, libraries, models and logos of others have their own terms: [NOTICE.md](NOTICE.md).
