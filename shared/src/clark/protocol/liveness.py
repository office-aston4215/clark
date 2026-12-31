"""The two numbers the device apps and device-link share about "in use". No imports: Core loads this module."""

IN_USE_INPUT_SECONDS = 120  # the owner's last keyboard or mouse input this recent means "in use" (hardening 4)
INPUT_REPORT_SECONDS = 60  # a device reports `last_input_at` only when it moved at least this much
