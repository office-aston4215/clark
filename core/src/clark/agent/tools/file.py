"""An Agent's file tools (D-DG, D-EU): read, write, list, search, copy, move, mkdir and delete under
`permissions.paths` on this computer, or with `device` under `permissions.device_paths` on a laptop or phone. The
operations are `clark.common.files` (Windows) and the phone's `PhoneFiles`; this module picks the folders, asks a
device through device-link's `/ask/<device id>` (`phone.ask_device`) and turns the result data into the text the model
reads. A change's request id is the call's effect key, so a repeat is the same request, and a timeout leaves its
outcome unknown (D-BQ). An existing file is replaced only with its current sha256 (`file_read` gives it). A delete goes
to the Recycle Bin when the drive has one and is permanent on a phone; the result and the audit row say which."""

import asyncio
import uuid
from uuid import UUID

from clark.agent.context import ToolContext
from clark.agent.tools.device import capable
from clark.agent.tools.phone import ask_device, unanswered
from clark.agent.tools.schema import text_schema
from clark.common import files
from clark.common.text import fenced
from clark.kernel import permissions
from clark.kernel.audit import audit
from clark.kernel.tool_result import ToolResult, failure
from clark.kernel.toolspec import ToolSpec
from clark.protocol.contracts import FileOp, FileRequest

DELETE_RESULT = {
    "recycled": "Moved to the Recycle Bin.",
    "no_bin": "Deleted permanently (this drive has no Recycle Bin).",
    "shell_error": "Deleted permanently (the Recycle Bin refused it).",
    "unconfirmed": "Deleted. It may have been deleted permanently: the Recycle Bin count did not rise (an item it cannot take is deleted for good).",
    "permanent": "Deleted permanently (a phone has no Recycle Bin).",
}
EFFECT = frozenset({"write", "copy", "move", "mkdir", "delete"})  # the operations that change something


def render(op: str, data: dict) -> str:
    """The text the model reads for an operation's result data (the same keys from every device)."""
    match op:
        case "read":
            note = "end of file" if data["next"] is None else f"next offset: {data['next']}"
            return (
                fenced("file", data["text"]) + f"\n{note}" + (f"\nsha256: {data['sha256']}" if data["sha256"] else "")
            )
        case "write":
            return f"Wrote {data['chars']} characters to {data['path']} (sha256 {data['sha256']})."
        case "list":
            names = "\n".join(
                f"{e['name']}/ | {e['modified']}" if e["dir"] else f"{e['name']} | {e['size']} bytes | {e['modified']}"
                for e in data["entries"]
            )
            return fenced("file names", names) if names else "(empty)"
        case "search":
            return fenced("file names", "\n".join(data["matches"])) if data["matches"] else "(no match)"
        case "copy":
            return f"Copied {data['src']} to {data['dst']}."
        case "move":
            return f"Moved {data['src']} to {data['dst']}."
        case "mkdir":
            return f"Created {data['path']}."
        case _:
            return DELETE_RESULT[data["outcome"]]


class _Files:
    """The folders one Agent may use, here and on its devices, and how to work in them."""

    def __init__(self, agent_row: dict, ctx: ToolContext, open_ask):
        self.local, self.remote = permissions.allowed_paths(agent_row), permissions.allowed_device_paths(agent_row)
        self.permitted = permissions.allowed_devices(agent_row)
        self.ctx, self.open_ask = ctx, open_ask

    async def where(self, a: dict) -> tuple[str | None, list[str]] | ToolResult:
        """The device to ask (None: this computer) and its allowed folders, or the reason there are none."""
        device = a.get("device")
        if device is None:
            return (
                (None, self.local)
                if self.local
                else failure(
                    "No folder on this computer is permitted; give device.", "path_refused", effect_state="none"
                )
            )
        try:
            UUID(device)
        except (TypeError, ValueError, AttributeError):
            return failure("device must be a device id (device_list).", "path_refused", effect_state="none")
        if device not in self.permitted or not self.remote.get(device):
            return failure(
                "That device has no permitted folders (permissions.devices and permissions.device_paths).",
                "path_refused",
                effect_state="none",
            )
        rows = await self.ctx.db.select("devices", id=device)
        if not rows or not capable(rows[0], "files"):
            return failure("That device does not offer files.", "device_refused", effect_state="none")
        return device, self.remote[device]

    async def run(self, op: FileOp, name: str, a: dict) -> tuple[ToolResult, dict | None]:
        """Runs `op` where `a` says: the result, and its data when it succeeded."""
        effect = op in EFFECT
        place = await self.where(a)
        if isinstance(place, ToolResult):
            return place, None
        device, roots = place
        args = {k: v for k, v in a.items() if k != "device"}
        if device is None:
            ok, data, code = await asyncio.to_thread(files.answer, op, args, roots)
        else:
            request = UUID(self.ctx.effect_key(name, a)[:32]) if effect else uuid.uuid4()
            answer = await self.open_ask(device, FileRequest(request=request, op=op, args=args, roots=roots))
            if text := unanswered(answer, effect, "device"):
                return text, None
            ok, data, code = answer.get("ok") is True, answer.get("data") or {}, answer.get("code")
        if not ok:
            code = code or "device_refused"
            return failure(
                str(data.get("error") or code), code, effect_state="unknown" if code == "os_error" else "none"
            ), None
        try:
            text = render(op, data)
        except (KeyError, TypeError):
            return failure(
                "The result data does not fit the operation.",
                "device_refused",
                effect_state="unknown" if effect else "none",
            ), None
        return ToolResult(text, effect_state="completed" if effect else "none"), data

    async def delete(self, a: dict) -> ToolResult:
        result, data = await self.run("delete", "file_delete", a)
        if data is not None:
            details = {"recycled": data["outcome"] == "recycled", "outcome": data["outcome"]}
            if a.get("device") is not None:
                details["device"] = a["device"]
            await audit(self.ctx.db, "file.delete", str(data.get("path")), details)
        return result


def file_tools(agent_row: dict, ctx: ToolContext, open_ask=ask_device) -> list[ToolSpec]:
    folders = _Files(agent_row, ctx, open_ask)
    if not folders.local and not folders.remote:
        return []

    def spec(op: FileOp, description: str, schema: dict, handler=None) -> ToolSpec:
        async def call(a: dict) -> ToolResult:
            return (await folders.run(op, f"file_{op}", a))[0]

        schema["properties"]["device"] = {
            "type": "string",
            "description": "A laptop's or phone's id (device_list); without it, this computer.",
        }
        return ToolSpec(f"file_{op}", description, schema, handler or call, effect=op in EFFECT)

    write = text_schema(
        {"path": "File path.", "content": "Text."},
        {"expected_sha256": "The file's sha256 from file_read; needed to replace an existing file."},
    )
    write["properties"]["append"] = {"type": "boolean", "description": "True adds to the end of the file."}
    return [
        spec(
            "read",
            f"Read a text file, {files.FILE_READ_PAGE} characters from `offset`; the result gives the next "
            "offset, and the file's sha256 when it read the whole file.",
            text_schema({"path": "File path."}, {"offset": "Character offset (default 0)."}),
        ),
        spec(
            "write",
            "Write a text file (missing folders are created). An existing file is replaced only with "
            "`expected_sha256`, its sha256 from file_read, and only while it still has it; `append` true adds to the end.",
            write,
        ),
        spec(
            "list",
            "List a folder (name, size, modified time), optionally by a glob such as *.txt.",
            text_schema({"path": "Folder path."}, {"glob": "Glob pattern."}),
        ),
        spec(
            "search",
            "Find files and folders under a folder, in every subfolder, whose names match a glob such as "
            "*.pdf; case is ignored on Windows and on a phone.",
            text_schema({"path": "Folder to search.", "glob": "Glob on names, without a folder."}),
        ),
        spec(
            "copy",
            "Copy a file or folder; never replaces anything already there; both paths must be allowed.",
            text_schema({"src": "Path to copy.", "dst": "New path."}),
        ),
        spec(
            "move",
            "Move or rename a file or folder; both paths must be allowed.",
            text_schema({"src": "Current path.", "dst": "New path."}),
        ),
        spec("mkdir", "Create a folder, and any missing folders above it.", text_schema({"path": "Folder path."})),
        spec(
            "delete",
            "Delete a file or folder: on a computer to the Recycle Bin when the drive has one, on a phone permanently.",
            text_schema({"path": "Path to delete."}),
            folders.delete,
        ),
    ]
