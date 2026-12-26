"""``compile_graph(graph) -> AssistantConfig``.

Pure, deterministic, total on valid graphs, no I/O. It walks the edges into the
single ``agent`` node and projects the wired nodes onto the config. An invalid
graph raises :class:`GraphCompileError` (call :func:`~app.graph.validate.validate_graph`
first if you want the warnings too).
"""

from __future__ import annotations

from app.graph.nodes import DataSourceNode, Graph, OutputNode
from app.graph.validate import validate_graph
from app.schemas.assistant_config import (
    AssistantConfig,
    DatabaseRef,
    Guardrails,
    HttpAction,
    HttpRequestTool,
    McpServerRef,
    MemoryConfig,
    ModelRoles,
    RagConfig,
    RouterConfig,
    SubagentsConfig,
    ToggleTool,
    ToolsConfig,
    WebSearchTool,
)


class GraphCompileError(ValueError):
    def __init__(self, messages: list[str]):
        self.messages = messages
        super().__init__("; ".join(messages))


def _adjacency(graph: Graph) -> dict[str, list[str]]:
    adj: dict[str, list[str]] = {n.id: [] for n in graph.nodes}
    for e in graph.edges:
        if e.source in adj:
            adj[e.source].append(e.target)
    return adj


def _as_int(value: object, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.lstrip("-").isdigit():
        return int(value)
    return default


def _as_str_list(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(x) for x in value]
    return []


def _reaches(start: str, target: str, adj: dict[str, list[str]]) -> bool:
    seen: set[str] = set()
    stack = [start]
    while stack:
        u = stack.pop()
        if u == target:
            return True
        if u in seen:
            continue
        seen.add(u)
        stack.extend(adj.get(u, []))
    return False


def _subagents(graph: Graph, agent_id: str, models: ModelRoles) -> SubagentsConfig:
    """Which subagent roles are on, each with its node's `model` / `max_turns`
    as that role's own model settings (task 5.1).

    Before 5.1 one shared subagent model role served every subagent, so one
    node's overrides won (the retrieval node's) and the others' were silently
    ignored. A node without overrides leaves its role on the shared one."""
    sub = SubagentsConfig(retrieval=False, sql=False, research=False)
    nodes = [n for n in graph.nodes if n.type == "subagent" and agent_id in graph.outgoers(n.id)]
    for n in nodes:
        setattr(sub, n.data.role, True)
        if n.data.model is None and n.data.max_turns is None:
            continue
        spec = (n.data.model or models.subagent).model_copy(deep=True)
        if n.data.max_turns is not None:
            spec = spec.model_copy(update={"max_turns": n.data.max_turns})
        sub.models[n.data.role] = spec
    return sub


def compile_graph(graph: Graph) -> AssistantConfig:
    result = validate_graph(graph)
    if not result.ok:
        raise GraphCompileError([e.message for e in result.errors])

    by_id = graph.by_id()
    adj = _adjacency(graph)
    agent_node = next(n for n in graph.nodes if n.type == "agent")
    agent_id = agent_node.id

    def wired_to_agent(node_id: str) -> bool:
        return _reaches(node_id, agent_id, adj)

    # Who may use each capability (task 5.10): an edge to the agent gives it
    # to the main agent; an edge to a subagent (itself wired to the agent)
    # gives it to that subagent. Before, anything that reached the agent at
    # all went to the main agent, so wiring a database to the sql subagent
    # alone changed nothing.
    sub_roles = {
        n.id: n.data.role
        for n in graph.nodes
        if n.type == "subagent" and agent_id in graph.outgoers(n.id)
    }

    def scope(node_id: str) -> dict[str, object] | None:
        outs = graph.outgoers(node_id)
        roles = sorted({sub_roles[o] for o in outs if o in sub_roles})
        if agent_id not in outs and not roles:
            return None
        return {"agent": agent_id in outs, "subagents": roles}

    # ── models (agent node, router node overrides) ───────────
    models = agent_node.data.models.model_copy(deep=True)
    # Wired to the agent like every other capability. An unwired router used
    # to rewrite models.router anyway, with no orphan warning to say so.
    router_nodes = [n for n in graph.nodes if n.type == "router" and wired_to_agent(n.id)]
    if router_nodes:
        models = ModelRoles(
            router=router_nodes[0].data.model.model_copy(deep=True),
            main=models.main,
            subagent=models.subagent,
            judge=models.judge,
        )

    # ── guardrails / memory ──────────────────────────────────
    guard_nodes = [n for n in graph.nodes if n.type == "guardrail" and wired_to_agent(n.id)]
    guardrails = (
        Guardrails.model_validate(guard_nodes[0].data.model_dump()) if guard_nodes else Guardrails()
    )
    mem_nodes = [n for n in graph.nodes if n.type == "memory" and wired_to_agent(n.id)]
    memory = (
        MemoryConfig.model_validate(mem_nodes[0].data.model_dump()) if mem_nodes else MemoryConfig()
    )

    # ── rag (knowledge_base node + feeding data_source nodes) ─
    # The output node's `citations` is the answer-side switch: numbered
    # citations are shown only if both it and the knowledge base allow them.
    # It was written by the projection and read by nothing.
    output_citations = next(
        (n.data.citations for n in graph.nodes if isinstance(n, OutputNode)), True
    )
    kb_nodes = [n for n in graph.nodes if n.type == "knowledge_base" and scope(n.id)]
    if kb_nodes:
        kb = kb_nodes[0]
        source_ids = sorted(
            node.data.data_source_id
            for s in graph.incomers(kb.id)
            if isinstance(node := by_id[s], DataSourceNode)
        )
        rag = RagConfig(
            enabled=True,
            embedder=kb.data.embedder,
            reranker=kb.data.reranker,
            chunking=kb.data.chunking.model_copy(deep=True),
            contextual_retrieval=kb.data.contextual_retrieval,
            retrieval=kb.data.retrieval.model_copy(deep=True),
            citations=kb.data.citations and output_citations,
            source_ids=source_ids,
            **scope(kb.id) or {},
        )
    else:
        rag = RagConfig(citations=output_citations)

    # ── databases ────────────────────────────────────────────
    databases = sorted(
        (
            DatabaseRef(
                connection_id=n.data.connection_id,
                nl2sql=n.data.nl2sql,
                expose_write=n.data.expose_write,
                actions=[a.model_copy(deep=True) for a in n.data.actions],
                **scope(n.id) or {},
            )
            for n in graph.nodes
            if n.type == "database" and scope(n.id)
        ),
        key=lambda d: d.connection_id,
    )

    # ── tools ────────────────────────────────────────────────
    tools = ToolsConfig()
    for n in graph.nodes:
        if n.type != "tool" or not (who := scope(n.id)):
            continue
        key = n.data.key
        cfg = n.data.config
        if key == "web_search":
            tools.web_search = WebSearchTool(
                enabled=True,
                max_uses=_as_int(cfg.get("max_uses"), 5),
                allowed_domains=_as_str_list(cfg.get("allowed_domains")),
                **who,
            )
        elif key == "http_request":
            raw_actions = cfg.get("actions")
            tools.http_request = HttpRequestTool(
                enabled=True,
                allowed_domains=_as_str_list(cfg.get("allowed_domains")),
                approval=n.data.approval,
                # Declared calls (Phase 9.3), checked as the config is.
                actions=[
                    HttpAction.model_validate(a)
                    for a in (raw_actions if isinstance(raw_actions, list) else [])
                ],
                **who,
            )
        elif key == "calculator":
            tools.calculator = ToggleTool(enabled=True, **who)
        elif key == "datetime":
            tools.datetime = ToggleTool(enabled=True, **who)

    # ── mcp servers ──────────────────────────────────────────
    # The node's allowlist and approval were dropped here before task 4.6:
    # the config carried only which servers, never which of their tools.
    mcp_servers = sorted(
        (
            McpServerRef(
                id=n.data.mcp_server_id,
                tools=list(n.data.tool_allowlist),
                approval=n.data.approval,
                tool_approvals=dict(n.data.tool_approvals),
                **scope(n.id) or {},
            )
            for n in graph.nodes
            if n.type == "mcp_server" and scope(n.id)
        ),
        key=lambda m: m.id,
    )

    # ── subagents ────────────────────────────────────────────
    sub = _subagents(graph, agent_id, models)

    return AssistantConfig(
        models=models,
        system_prompt=agent_node.data.system_prompt,
        guardrails=guardrails,
        rag=rag,
        databases=databases,
        tools=tools,
        mcp_servers=mcp_servers,
        subagents=sub,
        memory=memory,
        approval_policy=agent_node.data.approval_policy.model_copy(deep=True),
        router=RouterConfig(enabled=bool(router_nodes)),
        handoff=agent_node.data.handoff.model_copy(deep=True),
        playbooks=[p.model_copy() for p in agent_node.data.playbooks],
    )


__all__ = ["GraphCompileError", "compile_graph"]
