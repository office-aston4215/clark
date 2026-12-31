"""The Windows device app: a WebSocket to device-link, toasts for the notification state, and this computer's lock,
screen and earphones state. Runs on the owner's laptop and, as the supervisor's `device` process, on the Main
Computer. Imports nothing of clark-core: only the shared `clark.common` and `clark.protocol`, and this client's
`clark.screen`."""
