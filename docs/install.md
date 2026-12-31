# Installing Clark

This guide takes a Windows 11 PC from nothing to a first conversation. You need no knowledge of the code.

- [With and without an invitation](#with-and-without-an-invitation)
- [Before you start](#before-you-start)
- [1. Install on the PC](#1-install-on-the-pc)
- [2. Sign in](#2-sign-in)
- [3. Connect an AI model](#3-connect-an-ai-model)
- [4. First steps](#4-first-steps)
- [5. Add a phone, a watch or another computer](#5-add-a-phone-a-watch-or-another-computer)
- [6. Connect Google](#6-connect-google)
- [When something fails](#when-something-fails)
- [Update, move or remove](#update-move-or-remove)

## With and without an invitation

Your PC has no public address of its own. Aston4215 runs a small service that gives one to invited people. Everything
that comes to your PC from outside needs it.

| | Without | Invited |
|---|---|---|
| Chat and voice on the Main PC | Yes | Yes |
| Agents, memory, the browser, control of this PC's screen, schedules, watched folders | Yes | Yes |
| Phone, watch and other computers | No | Yes |
| Gmail, Google Calendar and Google Drive | No | Yes |
| Webhooks, and MCP servers that ask you to sign in | No | Yes |
| Your memory in other AI apps (MCP) | No | No |

An invitation has a price: your remote traffic passes through the Cloudflare account of the person who invited you.
Passwords and keys that you type in the app are encrypted separately. The rest, chat included, could be read there. See
[security.md](security.md#known-weaknesses), points 7 and 8.

## Before you start

**1. Check the PC.** It needs Windows 11, administrator rights and several GB of free space. Open Task Manager,
Performance, CPU: *Virtualization* must say *Enabled*. If it does not, turn it on in the PC's firmware (BIOS or UEFI)
settings.

**2. Make an account.** Sign up at [aston4215.com](https://aston4215.com/signup/) with a **password**; an account that
only uses Google has none, and Clark needs one. Then open My page there and add an **authenticator app** (any app that
shows 6-digit codes). Clark refuses an account without it.

**3. Have an AI model.** One of these:

| Provider | What Clark takes |
|---|---|
| Anthropic (Claude) | An API key, or a subscription token made with `claude setup-token` in Claude Code |
| OpenAI (ChatGPT) | An API key, or a sign-in with a ChatGPT Plus or Pro account |
| Google (Gemini) | An API key |
| Local | A `.gguf` model file that your PC can run |

The provider may charge you for what Clark uses.

**4. Decide about Google.** Invited people who want Gmail, Calendar or Drive make a Google OAuth client **before** the
installation, because only the installer asks for it: [6. Connect Google](#6-connect-google).

## 1. Install on the PC

Get `Clark-Setup-<version>.exe` from the [Clark page](https://aston4215.com/projects/clark/) or from the person who
invited you. While that page says that downloads are coming soon, [build it yourself](development.md#build-the-apps).

Windows may warn that it does not know the publisher. Continue only when the file came from one of those places.

Run it. The installer asks three things:

| Screen | Choose |
|---|---|
| **Set up this computer** | **Main PC**. Clark runs on this one computer. *Device only* is for a second computer that connects to it |
| **Database** | **Local in WSL**. Clark's database then runs on this PC, in a Linux environment of its own. *Hosted* uses a Supabase project that you own, and needs [Node.js](https://nodejs.org/) on the PC |
| **Secrets** | The Google client, or nothing |

It then installs WSL, the database, the speech models and the memory models. Several GB are downloaded, so this can take
long. Windows asks for administrator rights for WSL. If a step fails after WSL was installed for the first time, restart
Windows and run the installer again: it goes on from what is there.

## 2. Sign in

Open Clark. Enter your email, your password and the current code of your authenticator app. Clark then sets up remote
access.

- **Invited:** it says *Clark is ready* and shows your PC's address and the Google redirect URI. Choose **Open Clark**.
- **Not invited:** it says *Remote access is not set up*. Choose **Later**. Clark works on this PC, and tries again by
  itself at later starts; that does no harm.

From now on Clark starts when you sign in to Windows.

## 3. Connect an AI model

1. Open **Settings > Accounts and keys** and choose **Add key**. Pick the provider and the kind, and paste the key. For
   ChatGPT, choose *ChatGPT sign-in* and enter the code that Clark shows. For a local model, use
   **Settings > Local models** instead.
2. Open **Agents > Core > Settings** and choose the model.

A key is stored in Windows Credential Manager. Clark never shows it again.

Speech works without a key: the installer brings local speech recognition and a local voice. ElevenLabs and Azure keys add
cloud speech (**Settings > Voice**). Web search needs a Google (Gemini) key.

## 4. First steps

- **Say hello** in the chat. Core is written to answer in Korean with English terms. To change its language or manner,
  edit its instructions on **Agents > Core**.
- **Talk.** Hold the Copilot key and speak.
- **Know how to stop it.** While Clark controls the PC, a red border surrounds the screen: press the Copilot key to take
  it back. **Ctrl + Copilot**, or *Emergency stop* in the app, stops everything.
- **Switch on Agents** one at a time on the Agents page. Thirteen are ready and off. Give each only the devices, folders
  and accounts it needs. Device Manager, Information Manager, Research Agent and System Manager may run commands on your
  PC as soon as they are on: take that away on the Agent's page if you do not want it.
- **List what must wait for you.** An Agent asks before an action only when that tool is on its approval list. Sending
  mail (`gmail_send`) is on the list of Secretariat Director, Schedule Manager and Financial Manager. Core has no list: add
  it there before you give Core a mail account.
- **Make a backup** in **Settings > Backup**, and export the recovery key. Without that key no backup can be opened
  on another PC.

## 5. Add a phone, a watch or another computer

This needs an invitation.

**Phone** (Android 14 or newer)

1. On the PC, open **Devices > Add device**.
2. Install `Clark-Phone-<version>.apk` on the phone. Android asks you to allow installing from a file.
3. Scan the QR code with the phone's camera, open the link and sign in.
4. Follow the permission guide. Android blocks some permissions for apps installed from a file: open **App info > ⋮ >
   Allow restricted settings** first, then allow the rest.
5. Add the *Clark stop* tile to the phone's quick panel.

**Watch** (Wear OS 5 or newer). Install `Clark-Watch-<version>.apk` on the watch, with
[Wi-Fi debugging](environment.md#the-galaxy-watch-app). On the phone, open **Sign-in and permissions > Watch** and sign in
for the watch. The watch app has not been tried on a real watch yet.

**Another Windows computer.** Run the same installer there and choose **Device only**. Enter your PC's address under
**Advanced**, then sign in. Never choose *Device only* on the Main PC.

All apps must have the same version as Clark on the Main PC, or a compatible one.

## 6. Connect Google

This needs an invitation. Clark uses a Google Cloud project of your own. Steps 1 to 3 come before the
installation.

1. In the [Google Cloud console](https://console.cloud.google.com/), make a project. Enable the Gmail, Google Calendar and
   Google Drive APIs, and the Google Sheets API for spreadsheets.
2. Set up the OAuth consent screen as *External* and publish it (*In production*). While it is in testing, Google ends
   each sign-in after 7 days.
3. Make an OAuth client of type *Web application*, without a redirect URI. Enter its ID and secret on the installer's
   Secrets screen.
4. After the sign-in in Clark, add the redirect URI that it shows to that client:
   `https://clark.aston4215.com/<ten characters>/ui/google/callback`.
5. In Clark, open **Connections** and connect the account. Google says that it has not verified the app. That app is
   your own.

To start Agents on new mail, do this in the same project too:

1. Enable the Cloud Pub/Sub API and make a topic named `clark-gmail`.
2. Give `gmail-api-push@system.gserviceaccount.com` the role *Pub/Sub Publisher* on that topic.
3. In **Connections**, open the account, save the project ID and choose **Use this account**.

To add the client to a Clark that is already installed, uninstall with **Keep my data** and install again.

## When something fails

The installer has **Copy log**; every line is also in `%LOCALAPPDATA%\Clark\setup.log`. **Run again** goes on from the
step that failed.

| What you see | What to do |
|---|---|
| Installing WSL fails | Restart Windows and run the installer again. If it still fails, run `wsl --update` in a terminal first. Check that virtualization is on |
| `npx was not found` (Hosted) | Install [Node.js](https://nodejs.org/) and run the step again |
| *This Clark was built without its sign-in project* | The installer was built without `local.properties`: [development.md](development.md#build-the-apps) |
| The sign-in ends with `no_totp_factor` | Add an authenticator app on My page of aston4215.com |
| *This account may not use the address service* | You have no invitation. Choose **Later** |
| *This account already has a Main PC* | **Move to this PC** gives this PC the address and cuts the other one off from your devices. **Cancel** changes nothing |
| An Agent shows *No model* | Choose one on the Agents page, and check the key in **Settings > Accounts and keys** |
| Clark does not answer | **Home > Processes** shows which part is down. Logs are in the data folder, under `logs` |
| Containers of the database cannot reach each other | Docker Desktop or another Docker in WSL interferes: [environment.md](environment.md#another-docker-daemon-shares-clark-dbs-network-namespace) |

## Update, move or remove

**Update.** Clark does not update itself. Run the newer installer on the Main PC first, then on other computers, the phone
and the watch. Your data stays; in Local mode Clark makes a backup before it changes the database. To go back to an older
version, see [environment.md](environment.md#updating-and-going-back).

**Move to another PC.** Make a backup and export the recovery key. Install Clark on the new PC, copy the backup file into
`backups` in its data folder, then import the key and restore the backup (**Settings > Backup**). An account has one Main
PC: the new one asks before it takes the address over.

**Remove.** Open Windows **Settings > Apps > Installed apps > Clark > Uninstall**. *Keep my data* leaves the database, the
keys and the data folder. *Remove everything* deletes them and cannot be undone; the backups stay.
