"""Which adapter serves a chain entry. Each SDK is imported only when an entry needs it."""

from clark.providers.base import Provider


def default_factory(entry: dict, workspace: str | None = None, core: bool = False) -> Provider:
    """Map a chain entry (the pair, with its key for a keyed provider) to its provider.

    `workspace` is the agent's folder, required by anthropic (the Agent SDK's cwd) and by openai without a base_url
    (codex app-server's cwd). The executor builds the chain
    with `ModelChain(pair, functools.partial(default_factory, workspace=agent_workspace, core=is_core), keys, db=db)`.
    `core` marks Core's own chain: its conversation lasts, so anthropic keeps its prompt cache for an hour.
    """
    name, model, credential = entry["provider"], entry["model"], entry.get("credential")
    if name == "anthropic":
        from clark.providers.claude_sdk import ClaudeSdkProvider

        return ClaudeSdkProvider(model, credential, workspace, entry.get("auth"), cache_1h=core)
    if name == "openai" and not entry.get("base_url"):  # every OpenAI key, ChatGPT or API, through codex (D-EK)
        from clark.kernel.keys import codex_home
        from clark.providers.codex import CodexProvider

        api_key = None if entry.get("auth") == "oauth" else credential  # a ChatGPT key signs in through its folder
        return CodexProvider(model, codex_home(entry["key_id"]), workspace, api_key)
    if name in ("openai", "local"):
        from clark.external.llm import URL
        from clark.providers.openai_api import OpenAiProvider

        base_url = entry.get("base_url") or (URL if name == "local" else None)
        return OpenAiProvider(model, credential, base_url, local=name == "local")
    if name == "google":
        from clark.providers.gemini import GeminiProvider

        return GeminiProvider(model, credential)
    raise ValueError(f"unknown model provider '{name}'; expected anthropic, openai, google or local")
