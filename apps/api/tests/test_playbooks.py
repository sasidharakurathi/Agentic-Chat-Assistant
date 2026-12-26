"""Playbooks (`agent.caps_playbooks`): procedures the builder writes, kept on
the agent node and so approved with the version.

- **The config**: names unique (ignoring case), each field required and
  bounded, thirty at most.
- **The canvas**: they survive compiling the graph and projecting a config
  back onto it, so saving from either side keeps them.
- **The turn**: the prompt lists names and when to use them, never the
  steps; `read_playbook` hands back the steps of the one named, runs
  without asking, and is offered only when there are playbooks.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.agent.approvals import build_can_use_tool
from app.agent.caps_playbooks import PLAYBOOK_TOOL, build_playbook_tool
from app.agent.options import build_runtime_spec
from app.graph.compile import compile_graph
from app.graph.project import project_config
from app.schemas.assistant_config import AssistantConfig, Playbook
from httpx import AsyncClient
from pydantic import ValidationError

from test_audiences import Org, _org  # type: ignore[import-not-found]

pytestmark = pytest.mark.anyio

API = "/api/v1"
QUALIFIED = f"mcp__caps__{PLAYBOOK_TOOL}"

LAPTOP = {
    "name": "Reset a laptop",
    "when": "Someone's laptop won't start, or is frozen.",
    "steps": "1. Hold the power button for 15 seconds.\n2. Plug in the charger.\n3. Start it.",
}
REFUND = {
    "name": "Large refund",
    "when": "A refund over ₹5,000 is asked for.",
    "steps": "1. Check the order is under 30 days old.\n2. Ask a manager to approve it.",
}


def _config(*playbooks: dict[str, str]) -> AssistantConfig:
    return AssistantConfig.model_validate({"playbooks": list(playbooks)})


def test_names_are_unique_and_every_field_is_needed() -> None:
    assert [p.name for p in _config(LAPTOP, REFUND).playbooks] == ["Reset a laptop", "Large refund"]
    with pytest.raises(ValidationError, match="share a name"):
        _config(LAPTOP, {**REFUND, "name": "reset A LAPTOP"})
    for field in ("name", "when", "steps"):
        with pytest.raises(ValidationError):
            _config({**LAPTOP, field: "   "})
    with pytest.raises(ValidationError):
        _config(*({**LAPTOP, "name": f"P{i}"} for i in range(31)))
    tidy = Playbook.model_validate({**LAPTOP, "name": "  Reset   a laptop "})
    assert tidy.name == "Reset a laptop"


def test_they_survive_the_canvas_both_ways() -> None:
    config = _config(LAPTOP, REFUND)
    graph = project_config(config)
    agent = next(n for n in graph.nodes if n.type == "agent")
    assert [p.name for p in agent.data.playbooks] == ["Reset a laptop", "Large refund"]
    assert compile_graph(graph).playbooks == config.playbooks
    # Projected onto a graph that already exists, as a save from Settings is.
    again = project_config(_config(LAPTOP), graph)
    assert [p.name for p in compile_graph(again).playbooks] == ["Reset a laptop"]


def test_the_prompt_lists_them_and_the_tool_reads_one() -> None:
    spec = build_runtime_spec(_config(LAPTOP, REFUND), assistant_id=uuid.uuid4())
    assert QUALIFIED in spec.enabled_tools and QUALIFIED in spec.main_tools
    assert "**Reset a laptop**: Someone's laptop won't start" in spec.system_prompt
    assert "Hold the power button" not in spec.system_prompt, "steps only when read"
    bare = build_runtime_spec(AssistantConfig(), assistant_id=uuid.uuid4())
    assert QUALIFIED not in bare.enabled_tools
    assert "## Playbooks" not in bare.system_prompt


async def test_the_tool_hands_back_the_steps_of_the_one_named() -> None:
    tool = build_playbook_tool(_config(LAPTOP, REFUND).playbooks)
    got = await tool.handler({"name": " large  REFUND "})
    text = got["content"][0]["text"]
    assert text.startswith("# Large refund") and "Ask a manager" in text
    nope = await tool.handler({"name": "Order pizza"})
    assert nope.get("is_error") and '"Reset a laptop", "Large refund"' in nope["content"][0]["text"]


async def test_reading_one_needs_no_approval() -> None:
    can_use = build_can_use_tool(_config(LAPTOP).approval_policy)
    result: Any = await can_use(QUALIFIED, {"name": "Reset a laptop"}, None)  # type: ignore[arg-type]
    assert result.behavior == "allow"


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


async def test_they_are_saved_with_the_draft_and_checked(client: AsyncClient, org: Org) -> None:
    h = org.h("builder")
    aid = (await client.post(f"{API}/assistants", json={"name": "Desk"}, headers=h)).json()["id"]
    config = (await client.get(f"{API}/assistants/{aid}", headers=h)).json()["draft_config"]
    saved = await client.put(
        f"{API}/assistants/{aid}/draft-config", json={**config, "playbooks": [LAPTOP]}, headers=h
    )
    assert saved.status_code == 200, saved.text
    assert [p["name"] for p in saved.json()["config"]["playbooks"]] == ["Reset a laptop"]
    agent = next(n for n in saved.json()["graph"]["nodes"] if n["type"] == "agent")
    assert agent["data"]["playbooks"][0]["steps"].startswith("1. Hold")
    twice = await client.put(
        f"{API}/assistants/{aid}/draft-config",
        json={**config, "playbooks": [LAPTOP, LAPTOP]},
        headers=h,
    )
    assert twice.status_code == 422
