"""browser: Clark's own web browser (D-GD): one real Chrome (else Edge) with a profile that stays, shared by the Agents
that have `permissions.browser`, each with its own tabs."""

# `browser` on 127.0.0.1 only (D-AU). Not 56341-56349: Windows reserves blocks of ports there (D-GD)
BROWSER_PORT = 56339
