"""The `read_playbook` tool: a procedure the builder wrote, read when needed.

An assistant's playbooks are part of its version (`AssistantConfig.playbooks`),
so only procedures an admin approved reach Chat. The system prompt lists
each one's name and when to use it; the steps come from this tool, so a
long procedure costs nothing until a request needs it.

Read-only: it hands back text the version already holds, and is allowed
without asking (`approvals._READ_ONLY_CAPS`).
"""

from __future__ import annotations

from typing import Any

from app.agent.caps import CapabilityTool, _err, _text
from app.schemas.assistant_config import PLAYBOOK_NAME_MAX, Playbook

PLAYBOOK_TOOL = "read_playbook"


def _key(name: str) -> str:
    return " ".join(name.split()).casefold()


def build_playbook_tool(playbooks: list[Playbook]) -> CapabilityTool:
    by_name = {_key(p.name): p for p in playbooks}
    names = ", ".join(f'"{p.name}"' for p in playbooks)

    async def handler(args: dict[str, Any]) -> dict[str, Any]:
        found = by_name.get(_key(str(args.get("name") or "")))
        if found is None:
            return _err(f"error: there is no playbook by that name. The playbooks are: {names}.")
        return _text(f"# {found.name}\n\n{found.steps}")

    return CapabilityTool(
        name=PLAYBOOK_TOOL,
        description=(
            "Read the steps of one of this assistant's playbooks, by its name. Call it "
            "when a request matches a playbook's 'when to use', then follow the steps."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "maxLength": PLAYBOOK_NAME_MAX,
                    "description": "The playbook's name, as listed in your instructions.",
                }
            },
            "required": ["name"],
            "additionalProperties": False,
        },
        handler=handler,
        read_only=True,
    )


def prompt_section(playbooks: list[Playbook]) -> str:
    """What the system prompt says: each playbook's name and when to use it."""
    lines = "\n".join(f"- **{p.name}**: {p.when}" for p in playbooks)
    return (
        "## Playbooks\n"
        "These are procedures your team wrote. When a request matches one, call "
        f"{PLAYBOOK_TOOL} with its name before you answer, and follow its steps in "
        "order. If a step can't be done, say which and why. Don't mention a playbook "
        "that doesn't apply.\n" + lines
    )


__all__ = ["PLAYBOOK_TOOL", "build_playbook_tool", "prompt_section"]
