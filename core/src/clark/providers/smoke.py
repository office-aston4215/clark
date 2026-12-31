"""Manual smoke check: stream one Korean sentence from one provider.

uv run python -m clark.providers.smoke --provider anthropic --model <model> [--credential <keyring name>] [--auth oauth]
uv run python -m clark.providers.smoke --provider openai --model <model> --key-id <id> [--auth oauth] [--credential
key.<id>] [--patch-check] uv run python -m clark.providers.smoke --provider local --model NAME"""

import argparse
import asyncio
import logging
import sys
import tempfile

from clark.kernel.toolspec import ToolSpec
from clark.providers.base import NoEvents, TextDelta, ThinkingDelta, TurnEnd
from clark.providers.factory import default_factory

DIM, RESET = "\x1b[2m", "\x1b[0m"  # ANSI dim for thinking


class PrintEvents(NoEvents):
    async def started(self, call_id: str, name: str, args: dict) -> None:
        print(f"\n[recorded start] {name} {call_id}")

    async def finished(self, call_id: str, name: str, result) -> None:
        print(f"\n[recorded end] {name} {call_id}")


async def _never(args: dict):
    raise AssertionError("Codex's own shell serves this check")


async def run(entry: dict, patch_check: bool = False) -> None:
    # anthropic needs a workspace as its cwd; a throwaway folder is enough for a smoke check.
    provider = default_factory(entry, workspace=tempfile.mkdtemp(prefix="clark-smoke-"))
    text = "Reply with exactly one short sentence in Korean."
    tools, events = [], NoEvents()
    if patch_check:  # an unasked `bash` opens Codex's patch tool; the codex log line says which came first
        text = "Create a file order-check.txt containing the word hi, with apply_patch, then say done."
        tools, events = [ToolSpec("bash", "bash", {"type": "object"}, _never, effect=True)], PrintEvents()
        logging.basicConfig(format="[%(name)s] %(message)s")
        logging.getLogger("clark.providers.codex").setLevel(logging.INFO)
    transcript = [{"role": "user", "content": {"text": text}}]
    thinking = False
    try:
        async for delta in provider.stream("You are a smoke test.", transcript, tools, events):
            if isinstance(delta, ThinkingDelta):
                if not thinking:
                    print(f"{DIM}[thinking] ", end="")
                    thinking = True
                print(delta.text, end="", flush=True)
                continue
            if thinking:
                print(f"{RESET}\n", end="")
                thinking = False
            if isinstance(delta, TextDelta):
                print(delta.text, end="", flush=True)
            elif isinstance(delta, TurnEnd):
                print(f"\n[turn end] interrupted={delta.interrupted}")
    finally:
        if close := getattr(provider, "aclose", None):
            await close()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # pyright: ignore[reportAttributeAccessIssue] - a TextIOWrapper
    parser = argparse.ArgumentParser()
    parser.add_argument("--provider", required=True, choices=["anthropic", "openai", "google", "local"])
    parser.add_argument("--model", required=True)
    parser.add_argument("--credential", default="", help="keyring entry name under service clark.core")
    parser.add_argument(
        "--auth", default=None, choices=["oauth"], help="anthropic: a setup-token token; openai: a ChatGPT key"
    )
    parser.add_argument("--key-id", default=None, help="openai: the key's id (the models view); its CODEX_HOME")
    parser.add_argument("--base-url", default=None, help="OpenAI-compatible endpoint (local)")
    parser.add_argument(
        "--patch-check", action="store_true", help="openai: ask for a patch and print the recorded calls"
    )
    a = parser.parse_args()
    if a.provider == "openai" and not a.base_url and not a.key_id:  # codex runs in the key's own CODEX_HOME
        parser.error("--provider openai needs --key-id <id> (the key's CODEX_HOME folder name), or --base-url")
    asyncio.run(
        run(
            {
                "provider": a.provider,
                "model": a.model,
                "credential": a.credential,
                "base_url": a.base_url,
                "auth": a.auth,
                "key_id": a.key_id,
            },
            a.patch_check,
        )
    )


if __name__ == "__main__":
    main()
