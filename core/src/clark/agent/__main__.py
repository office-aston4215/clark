"""`python -m clark.agent --agent <slug>`: one Agent's executor process."""

import argparse
import functools
from pathlib import Path

from clark.agent.ledger import Ledger
from clark.agent.run.scheduler import Executor, wait_for_model
from clark.agent.tools import tools_for
from clark.kernel.db import Db
from clark.kernel.keys import KeyStore
from clark.kernel.proc import agent_workspace, run_process
from clark.providers.base import ModelChain
from clark.providers.factory import default_factory


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m clark.agent")
    parser.add_argument("--agent", required=True, help="the Agent's slug")
    slug = parser.parse_args(argv).agent

    async def run(db: Db) -> None:
        rows = await db.select("agents", slug=slug)
        if not rows:
            raise SystemExit(f"There is no agent with slug {slug!r}. The Agents page shows the agents.")
        (agent,) = rows
        if (
            not agent["model"] or agent["model_gone"]
        ):  # said once, then waits: no restart every second while the row stays so
            await wait_for_model(db, agent)
            return
        workspace = agent_workspace(agent)
        Path(workspace).mkdir(parents=True, exist_ok=True)
        # One chain for the whole process: it holds the limits; each conversation takes its own session().
        factory = functools.partial(default_factory, workspace=workspace, core=bool(agent.get("human_channel")))
        chain = ModelChain(agent["model"], factory, keys=KeyStore(db), db=db)
        tools = functools.partial(tools_for, {**agent, "workspace": workspace})
        # The executor gets the row as read: any later change to it ends the process.
        await Executor(db, agent, chain, Ledger(db, agent["id"]), tools).run()

    run_process(f"agent:{slug}", run)


if __name__ == "__main__":
    main()
