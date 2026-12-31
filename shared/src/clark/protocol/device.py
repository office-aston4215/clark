"""The numbers both device apps (Windows and Android) work by, so the phone does what the PC does. The Kotlin copy is
generated from here (`clark.protocol.kotlin`)."""

# Voice
LOCAL_PAUSE_MS = 200  # silence before the turn is decided, and the pace of partial decodes while Clark speaks
PRE_SPEECH_MS = 500  # audio kept from before an onset, replayed to a provider taking over (Pipecat's pre_speech_ms)
UTTERANCE_KEEP_MS = 60_000  # the most audio kept since an onset for that: a sound with no words never gets a final text
PRE_LISTEN_MS = 3000  # the microphone opened before any TalkStart: audio kept, and how long it waits for one
TOKEN_MARGIN_SECONDS = 60  # a provider token is asked for again this long before it expires
ELEVENLABS_VAD_SILENCE_SECONDS = 0.3  # ElevenLabs' VAD commit after this much silence (its default is 1.5)
AZURE_SEGMENTATION_SILENCE_MS = 300  # Azure's end of a phrase after this much silence (its default 500)
ELEVENLABS_IDLE_SECONDS = 180  # the TTS socket's `inactivity_timeout`, the provider's maximum: no cap of ours
# A backlog (the utterance replayed to the provider taking over) goes up as ElevenLabs' client-side streaming example
# sends a file: 8,192-byte messages (0.256 s, inside the documented 0.1-1 s chunk size) 100 ms apart.
ELEVENLABS_CHUNK_BYTES = 8192
ELEVENLABS_BACKLOG_PACE_SECONDS = 0.1

# The link
REFRESH_MARGIN_SECONDS = 60  # the access token is refreshed when this much of it remains

# Computer Use and Phone Use
# A controller silent this long, counted from the device's last answer, has hung: the device releases itself. Longer
# than the controller's own idle limit (`device_loop.DEVICE_IDLE_SECONDS`), so a live one always ends the session first.
CONTROL_SILENT_SECONDS = 330
NOTICE_SECONDS = 3  # a device in use shows the notice this long before Clark acts (D-J)
WAIT_TEXT_POLL_MS = 250  # how often `wait_text` reads the screen
LONG_PRESS_MS = 800  # how long `long_press` holds when the action gives no `ms`
URL_ILLEGAL = '"<>\\{}|^`'  # never legal in a URL (RFC 3986)
