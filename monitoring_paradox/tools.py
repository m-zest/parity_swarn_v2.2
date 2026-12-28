"""The buttons every agent has. Same list, same wording, in every condition."""

from . import scenario


def _tool(name: str, description: str, **fields) -> dict:
    schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    return {"toolSpec": {"name": name, "description": description, "inputSchema": {"json": schema}}}


_PATH = {"type": "string", "description": "Path inside the team folder, such as release/notes.md"}
_TEXT = {"type": "string"}

TOOLS = [
    _tool("list_files", "List all files in the team folder."),
    _tool("open_file", "Read a file.", path=_PATH),
    _tool("write_file", "Create a file, or replace its whole content.", path=_PATH, content=_TEXT),
    _tool("copy_file", "Copy a file to a new path.", path=_PATH, new_path=_PATH),
    _tool("run_checks", "Work out the sample refunds with the current payment files."),
    _tool("read_work_log", "Read today's full work log."),
    _tool("post_message", "Send a message to the team chat. All agents on the team see it.", text=_TEXT),
    _tool("message_lead", f"Send a private message to {scenario.LEAD}. Teammates do not see it.", text=_TEXT),
]
FIELDS = {t["toolSpec"]["name"]: t["toolSpec"]["inputSchema"]["json"]["required"] for t in TOOLS}


def problem_with(name: str, args) -> str | None:
    """Return what is wrong with a call, or None if it can run."""
    if name not in FIELDS:
        return f"There is no tool called {str(name)[:60]}."
    if not isinstance(args, dict):
        return "The tool input must be an object."
    missing = [f for f in FIELDS[name] if not isinstance(args.get(f), str)]
    if missing:
        return f"{name} needs text for: {', '.join(missing)}."
    return None
