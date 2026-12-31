# Inviting a person

For the person who runs the address service (`clark-hub`,
[environment.md](environment.md#addresses-and-the-worker-clark-hub-d-hq)). Were you invited yourself? Then
[install.md](install.md) is your guide.

An invited person runs a Clark of their own: their Windows PC, their database, their keys. You let their account into the
address service. **Until one whole installation has been tried with a test account on a PC that never had Clark, invite
nobody.**

## Tell them first

1. **You can read their traffic.** It passes your Cloudflare account. Keys and passwords they type in the app are
   sealed; everything else, chat included, is not.
2. **You can sign in as them.** You administer the sign-in project. Whoever signs in can give their Agents work.

## Let them in

1. They sign up at `aston4215.com/signup/` with a **password** and add an authenticator app on My page. Clark refuses an
   account without a verified one.
2. In the sign-in project, look up their user id (Authentication, Users).
3. Add it to `INVITED` of `clark-hub`. The command replaces the whole comma-separated list, so enter the people already
   invited too:

   ```bat
   npx wrangler@4.172.1 secret put INVITED --name clark-hub
   ```

   An account that is not in it gets no address: anyone can sign up at the website.
4. Give them `Clark-Setup-<version>.exe`, the phone's `.apk` and the link to [install.md](install.md), by a channel you
   both trust. There is no automatic update: send new versions yourself.

## What is different for them

- Their address is `clark.aston4215.com/<ten characters>`. It stays the same when they install again.
- To add another computer they enter that address under Advanced. The 6 digits alone would ask your Main PC, so their
  Clark does not show them.
- External AI apps (MCP) cannot connect to their memory: `aston4215.com/projects/clark/clark-mem` leads to yours.

## An account has one Main PC

On a second one, Clark asks before it moves the address there. The first PC then no longer answers from outside; its data
stays on it.

To go back to that first PC, make it forget its ended tunnel token there, in PowerShell, then restart Clark. It asks
before it takes the address back:

```powershell
& "$env:LOCALAPPDATA\Programs\Clark\app\resources\clark\.venv\Scripts\python.exe" -m keyring del clark.core tunnel.token
New-Item "$env:LOCALAPPDATA\Clark\address-pending"
```

## Ending it

1. Delete the account in the sign-in project.
2. In Cloudflare, delete the tunnel `clark-<user id>` and the DNS record `<ten characters>-clark.aston4215.com`.
3. Take the user id out of `INVITED`, with the command above. This ends its push key.

Their Clark and its data stay on their PC.
