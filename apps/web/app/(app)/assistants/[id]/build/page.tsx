"use client";

import { useRouter, useSearchParams } from "next/navigation";
import { use, useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  BuilderFrame,
  BuilderHeader,
  BuilderLoading,
  CanvasStage,
  CompiledConfigView,
  TabPanel,
} from "@/components/canvas/BuilderChrome";
import { Canvas } from "@/components/canvas/Canvas";
import { LoadFailed, loadFailure, type LoadFailure } from "@/components/load-state";
import { NodeDrawer } from "@/components/canvas/NodeDrawer";
import { NodePalette } from "@/components/canvas/NodePalette";
import { SettingsView } from "@/components/canvas/SettingsView";
import { TraceOverlay } from "@/components/canvas/TraceOverlay";
import { TrafficSummary, TrafficToggle } from "@/components/canvas/TrafficOverlay";
import { AnalyticsPanel } from "@/components/analytics/AnalyticsPanel";
import {
  ApprovalPolicyPanel,
  ToolsPanel,
  type ApprovalMode,
} from "@/components/config/tool-settings";
import {
  GRID,
  addEdge,
  addNode,
  nextNodeId,
  patchNodeData,
  placeNear,
  removeEdges,
  wiredInto,
  connectionsOf,
  stationLabel,
  indexIssues,
  makeRoom,
  removeNodes,
  tidyLayout,
} from "@/components/canvas/graph-sync";
import {
  AgentPanel,
  GuardrailsPanel,
  JsonView,
  MemoryPanel,
  OutputPanel,
  RouterPanel,
  SubagentsPanel,
} from "@/components/config/panels";
import { HandoffPanel } from "@/components/config/HandoffPanel";
import { PlaybooksPanel } from "@/components/config/PlaybooksPanel";
import { PipelineRecommend } from "@/components/config/PipelineRecommend";
import { PromptAssist, type PromptAccept } from "@/components/config/PromptAssist";
import { EvalsManager } from "@/components/evals/EvalsManager";
import { DatabasesManager } from "@/components/databases/DatabasesManager";
import { AssistantBudget } from "@/components/usage/AssistantBudget";
import { McpServersManager } from "@/components/mcp/McpServersManager";
import { SourcesManager } from "@/components/sources/SourcesManager";
import { Dialog, usePrompt } from "@/components/ui/dialog";
import { useToast } from "@/components/ui/toast";
import { FeedbackPanel } from "@/components/feedback/FeedbackPanel";
import { ListingEditor } from "@/components/listing/ListingEditor";
import { tabPanelProps, type TabOption } from "@/components/ui/tabs";
import { VersionHistory } from "@/components/versions/VersionHistory";
import { ValidationList } from "@/components/canvas/ValidationList";
import {
  ApiError,
  assist,
  assistants,
  dataSources,
  dbConnections,
  meta,
  type AssistantConfig,
  type AssistantDetail,
  type DataSource,
  type DbConnection,
  type Graph,
  type GraphSchema,
  type ValidationResult,
  mcpServers,
  type McpServer,
  runs,
  type GraphFix,
  type RunTrace,
} from "@/lib/api";
import { applyFix, fixFocus } from "@/lib/graph-fixes";
import { previewHref } from "@/lib/assistant-lifecycle";
import { parseRunParam } from "@/lib/run-trace";
import { mergeRules } from "@/lib/prompt-assist";
import { useTraffic } from "@/lib/use-traffic";

// The URL-facing values stay as they were ("panels", "mcp", "json"); only
// the labels changed.
type Tab =
  | "canvas"
  | "panels"
  | "sources"
  | "databases"
  | "mcp"
  | "json"
  | "listing"
  | "history"
  | "evals"
  | "feedback"
  | "analytics";

const TAB_OPTIONS: TabOption<Tab>[] = [
  { value: "canvas", label: "Canvas" },
  { value: "panels", label: "Settings" },
  { value: "sources", label: "Sources", divider: true },
  { value: "databases", label: "Databases" },
  { value: "mcp", label: "MCP servers" },
  { value: "json", label: "Compiled config", divider: true },
  { value: "listing", label: "Listing" },
  { value: "history", label: "History" },
  { value: "evals", label: "Evals" },
  { value: "feedback", label: "Feedback" },
  { value: "analytics", label: "Analytics" },
];

/** Ids shared by the tab strip and its panels, and by the problem count
 *  and the list it opens. */
const TABS_ID = "builder";
const PROBLEMS_ID = "builder-problems";

/** Where focus goes when the node drawer closes: back to the station it was
 *  for, or, when that station is gone (removed), to the canvas itself, so
 *  it is never dropped on the page. */
function restoreCanvasFocus(nodeId: string | null, { onlyIfLost = false } = {}) {
  // After React has committed the close (the drawer is gone by then).
  window.setTimeout(() => {
    const active = document.activeElement;
    const lost = !active || active === document.body || !active.isConnected;
    // A line removed from the drawer leaves focus in the drawer, where the
    // person is working: only a line removed on the canvas loses it.
    if (onlyIfLost && !lost) return;
    const station = nodeId
      ? document.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(nodeId)}"]`)
      : null;
    if (station) {
      station.focus();
      return;
    }
    if (lost) {
      document.getElementById(tabPanelProps(TABS_ID, "canvas").id)?.focus();
    }
  }, 0);
}

/** "Not saved" in the order the design asks for: what happened, why, and
 *  what to do. Names the field when the API does. */
function describeSaveError(err: unknown): string {
  if (!(err instanceof ApiError)) {
    return "Your change wasn't saved because the server couldn't be reached. Check your connection, then make the change again.";
  }
  const first = (
    err.details as { errors?: { loc?: (string | number)[]; msg?: string }[] } | undefined
  )?.errors?.[0];
  const loc = first?.loc?.filter((x) => x !== "body").map(String) ?? [];
  if (loc.length > 0) {
    const words = loc[loc.length - 1].replace(/_/g, " ");
    const field = words.charAt(0).toUpperCase() + words.slice(1);
    return `Your change wasn't saved. ${field}: ${first?.msg ?? "not accepted"}. The saved value is back; try a different one.`;
  }
  return `Your change wasn't saved. ${err.message.replace(/[.!?]+$/, "")}. The saved version is back on screen.`;
}

export default function BuildPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [detail, setDetail] = useState<AssistantDetail | null>(null);
  const [graph, setGraph] = useState<Graph | null>(null);
  const [config, setConfig] = useState<AssistantConfig | null>(null);
  const [validation, setValidation] = useState<ValidationResult>({ errors: [], warnings: [] });
  const [models, setModels] = useState<string[]>([]);
  const [schema, setSchema] = useState<GraphSchema | null>(null);
  const [sources, setSources] = useState<DataSource[]>([]);
  const [databases, setDatabases] = useState<DbConnection[]>([]);
  const [mcps, setMcps] = useState<McpServer[]>([]);
  // Emails link straight to a tab: `?tab=history` for a version to review,
  // `?tab=sources` for a source to review.
  const query = useSearchParams();
  const tabParam = query.get("tab");
  const [tab, setTab] = useState<Tab>(() =>
    TAB_OPTIONS.some((o) => o.value === tabParam) ? (tabParam as Tab) : "canvas",
  );
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // "Saving…" while any save is in flight, then "Saved" (announced).
  const [saving, setSaving] = useState(0);
  const [savedOnce, setSavedOnce] = useState(false);
  // The canvas problems list, which the header's problem count opens.
  const [problemsOpen, setProblemsOpen] = useState(true);
  const [problemsFocus, setProblemsFocus] = useState(0);

  // A run shown on the canvas (task 5.9): `?run=<conversation>.<run>`, from
  // "Show on canvas" in a chat's run details.
  const router = useRouter();
  const runParam = query.get("run");
  const [trace, setTrace] = useState<RunTrace | null>(null);
  const [traceStep, setTraceStep] = useState<number | null>(null);
  const [traceError, setTraceError] = useState<string | null>(null);
  useEffect(() => {
    const ref = parseRunParam(runParam);
    setTrace(null);
    setTraceStep(null);
    setTraceError(null);
    if (!ref) return;
    let live = true;
    runs
      .trace(ref.conversationId, ref.runId)
      .then((t) => {
        if (!live) return;
        if (t.assistant_id !== id) {
          setTraceError(
            "That run belongs to another assistant, so it can't be shown here. Open it from that assistant's chat.",
          );
        } else setTrace(t);
      })
      .catch(
        () =>
          live &&
          setTraceError(
            "Couldn't load that run. Check your connection, then open it again from the chat.",
          ),
      );
    return () => {
      live = false;
    };
  }, [runParam, id]);
  const highlight = useMemo(() => {
    if (!trace) return null;
    if (traceStep === null) return new Set(trace.nodes);
    // One step: the stations it touched, plus what made the call (its
    // subagent, else the agent), so the line it travelled lights too.
    const step = trace.timeline[traceStep];
    if (!step) return new Set<string>();
    const parent = step.parent_id ? trace.timeline.find((s) => s.id === step.parent_id) : undefined;
    const caller = parent
      ? parent.nodes
      : (graph?.nodes.filter((n) => n.type === "agent").map((n) => n.id) ?? []);
    return new Set([...step.nodes, ...caller]);
  }, [trace, traceStep, graph]);
  // The time a shown run spent at each station, when the trace has it.
  const times = useMemo(() => {
    if (!trace) return undefined;
    const steps = traceStep === null ? trace.timeline : [trace.timeline[traceStep]];
    const spent = new Map<string, number>();
    for (const s of steps) {
      if (s?.duration_ms == null) continue;
      for (const nodeId of s.nodes) spent.set(nodeId, (spent.get(nodeId) ?? 0) + s.duration_ms);
    }
    return spent;
  }, [trace, traceStep]);
  const closeTrace = useCallback(() => router.replace(`/assistants/${id}/build`), [router, id]);
  const [recommending, setRecommending] = useState(false);
  // Traffic on the canvas (Phase 10.2): off by default, polled while on
  // and the canvas is showing.
  const [showTraffic, setShowTraffic] = useState(false);
  const { traffic, error: trafficError } = useTraffic(id, showTraffic && tab === "canvas");

  const [failure, setFailure] = useState<LoadFailure | null>(null);

  const reload = useCallback(async () => {
    const loaded = await Promise.all([
      assistants.get(id),
      meta.configSchema(),
      meta.graphSchema(),
      // Data source nodes reference these by id; the canvas needs their names
      // to show anything more useful than a uuid.
      dataSources.list(id).catch(() => [] as DataSource[]),
      dbConnections.list(id).catch(() => [] as DbConnection[]),
      mcpServers.list(id).catch(() => [] as McpServer[]),
    ]).catch((err: unknown) => {
      setFailure(loadFailure(err));
      return null;
    });
    if (!loaded) return;
    const [d, m, gs, srcs, dbs, servers] = loaded;
    setDetail(d);
    setGraph(d.draft_graph);
    setConfig(d.draft_config);
    setValidation(d.draft_validation);
    setModels(m.allowed_models);
    setSchema(gs);
    setSources(srcs);
    setDatabases(dbs);
    setMcps(servers);
  }, [id]);

  useEffect(() => {
    void reload();
  }, [reload]);

  // The Sources tab can add or delete sources while this page stays mounted,
  // and the palette + data-source node labels are built from that list — so
  // refresh it whenever the canvas comes back into view rather than trusting
  // the copy fetched on mount.
  useEffect(() => {
    if (tab !== "canvas") return;
    void dataSources
      .list(id)
      .then(setSources)
      .catch(() => {});
    void dbConnections
      .list(id)
      .then(setDatabases)
      .catch(() => {});
    // Discovering a server's tools happens in the MCP tab; the node drawer
    // lists them, so it needs the fresh copy too.
    void mcpServers
      .list(id)
      .then(setMcps)
      .catch(() => {});
  }, [tab, id]);

  // A rejected save (e.g. a budget of 0, which the schema refuses) used to
  // leave the edited value on screen as if it had been saved: the UI updated
  // optimistically and nothing caught the error. Now it reverts to what the
  // server holds and says why, naming the field when the API does.
  const [saveError, setSaveError] = useState<string | null>(null);
  const [configStale, setConfigStale] = useState(false);
  const saveGraph = useCallback(
    async (next: Graph) => {
      const before = graph;
      setGraph(next);
      setBusy(true);
      setSaving((n) => n + 1);
      setSaveError(null);
      try {
        const res = await assistants.putDraftGraph(id, next);
        setGraph(res.graph);
        setValidation(res.validation);
        if (res.config) setConfig(res.config);
        // No config back means the graph could not be compiled at all, so the
        // one shown is the last one that could.
        setConfigStale(!res.config);
        setSavedOnce(true);
      } catch (err) {
        if (before) setGraph(before);
        setSaveError(describeSaveError(err));
      } finally {
        setBusy(false);
        setSaving((n) => n - 1);
      }
    },
    [id, graph],
  );

  const saveConfig = useCallback(
    async (next: AssistantConfig) => {
      const before = config;
      setConfig(next);
      setBusy(true);
      setSaving((n) => n + 1);
      setSaveError(null);
      try {
        const res = await assistants.putDraftConfig(id, next);
        setConfig(res.config);
        setGraph(res.graph);
        setValidation(res.validation);
        setSavedOnce(true);
      } catch (err) {
        if (before) setConfig(before);
        setSaveError(describeSaveError(err));
      } finally {
        setBusy(false);
        setSaving((n) => n - 1);
      }
    },
    [id, config],
  );

  const patchNode = useCallback(
    (nodeId: string, patch: Record<string, unknown>) => {
      if (!graph) return;
      void saveGraph(patchNodeData(graph, nodeId, patch));
    },
    [graph, saveGraph],
  );

  // An accepted "Write it for me" draft (task 5.5): the prompt into the agent
  // node and the rules merged into the guardrail node's, in one save so the
  // draft never holds one without the other.
  const acceptPrompt = useCallback(
    ({ systemPrompt, rules }: PromptAccept) => {
      if (!graph) return;
      const agentNode = graph.nodes.find((n) => n.type === "agent");
      if (!agentNode) return;
      let next = patchNodeData(graph, agentNode.id, { system_prompt: systemPrompt });
      const guard = graph.nodes.find((n) => n.type === "guardrail");
      if (guard && rules.length > 0) {
        const existing = (guard.data.rules as string[] | undefined) ?? [];
        next = patchNodeData(next, guard.id, { rules: mergeRules(existing, rules) });
      }
      void saveGraph(next);
    },
    [graph, saveGraph],
  );

  const moveNode = useCallback(
    (nodeId: string, position: { x: number; y: number }) => {
      if (!graph) return;
      void saveGraph({
        ...graph,
        nodes: graph.nodes.map((n) => (n.id === nodeId ? { ...n, position } : n)),
      });
    },
    [graph, saveGraph],
  );

  // ── canvas structure edits (task 2.13) ───────────────────
  //
  // Every one of these goes through saveGraph, i.e. PUT /draft-graph, which
  // recompiles and revalidates server-side. Wiring a knowledge_base node into
  // the agent is literally what sets `rag.enabled` — there is no separate
  // toggle to keep in sync.

  const addKnowledgeBase = useCallback(() => {
    if (!graph) return;
    const nodeId = nextNodeId(graph, "kb");
    const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
    let next = addNode(graph, {
      id: nodeId,
      type: "knowledge_base",
      position: placeNear(graph, "agent", 0),
      data: {},
    });
    // Pre-wire it to the agent: an unconnected knowledge base compiles to
    // nothing, so leaving that step to the user just means the first thing
    // they see is a warning about an orphan node.
    if (agentId) next = addEdge(next, nodeId, agentId);
    void saveGraph(next);
    setSelectedId(nodeId);
  }, [graph, saveGraph]);

  const addDataSource = useCallback(
    (dataSourceId: string) => {
      if (!graph) return;
      const existing = graph.nodes.find(
        (x) => x.type === "data_source" && x.data.data_source_id === dataSourceId,
      );
      if (existing) {
        setSelectedId(existing.id);
        return;
      }
      const nodeId = nextNodeId(graph, "ds");
      const count = graph.nodes.filter((x) => x.type === "data_source").length;
      let next = addNode(graph, {
        id: nodeId,
        type: "data_source",
        position: placeNear(graph, "knowledge_base", count + 1),
        data: { data_source_id: dataSourceId },
      });
      const kbId = graph.nodes.find((x) => x.type === "knowledge_base")?.id;
      if (kbId) next = addEdge(next, nodeId, kbId);
      void saveGraph(next);
      setSelectedId(nodeId);
    },
    [graph, saveGraph],
  );

  const addDatabase = useCallback(
    (connectionId: string) => {
      if (!graph) return;
      const existing = graph.nodes.find(
        (x) => x.type === "database" && x.data.connection_id === connectionId,
      );
      if (existing) {
        setSelectedId(existing.id);
        return;
      }
      const nodeId = nextNodeId(graph, "db");
      const count = graph.nodes.filter((x) => x.type === "database").length;
      const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
      let next = addNode(graph, {
        id: nodeId,
        type: "database",
        position: placeNear(graph, "agent", count + 3),
        // Read-only until someone deliberately turns writes on, in both the
        // connection's permissions and this node's drawer.
        data: { connection_id: connectionId, nl2sql: true, expose_write: false },
      });
      if (agentId) next = addEdge(next, nodeId, agentId);
      void saveGraph(next);
      setSelectedId(nodeId);
    },
    [graph, saveGraph],
  );

  const addMcpServer = useCallback(
    (serverId: string) => {
      if (!graph) return;
      const existing = graph.nodes.find(
        (x) => x.type === "mcp_server" && x.data.mcp_server_id === serverId,
      );
      if (existing) {
        setSelectedId(existing.id);
        return;
      }
      // The same id the server's projection gives it, so a node added here
      // and one projected from the config are the same node.
      const nodeId = nextNodeId(graph, `mcp:${serverId}`);
      const count = graph.nodes.filter((x) => x.type === "mcp_server").length;
      const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
      let next = addNode(graph, {
        id: nodeId,
        type: "mcp_server",
        position: placeNear(graph, "agent", count + 9),
        // Nothing allowed until someone ticks it in the drawer, which opens
        // straight away.
        data: { mcp_server_id: serverId, tool_allowlist: [], approval: null, tool_approvals: {} },
      });
      if (agentId) next = addEdge(next, nodeId, agentId);
      void saveGraph(next);
      setSelectedId(nodeId);
    },
    [graph, saveGraph],
  );

  const addTool = useCallback(
    (key: string) => {
      if (!graph) return;
      const existing = graph.nodes.find((x) => x.type === "tool" && x.data.key === key);
      if (existing) {
        setSelectedId(existing.id);
        return;
      }
      const nodeId = nextNodeId(graph, `tool:${key}`);
      const count = graph.nodes.filter((x) => x.type === "tool").length;
      const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
      let next = addNode(graph, {
        id: nodeId,
        type: "tool",
        position: placeNear(graph, "agent", count + 6),
        // Writes ask a person until someone decides otherwise in the drawer.
        data: { key, config: {}, approval: "require" },
      });
      // A tool only does anything once it is wired to the agent.
      if (agentId) next = addEdge(next, nodeId, agentId);
      void saveGraph(next);
      setSelectedId(nodeId);
    },
    [graph, saveGraph],
  );

  // Subagents and the router (task 5.10). A subagent is wired to the agent
  // (it may be delegated to); a capability wired into it becomes its own.
  const addSubagent = useCallback(
    (role: string) => {
      if (!graph) return;
      const existing = graph.nodes.find((x) => x.type === "subagent" && x.data.role === role);
      if (existing) {
        setSelectedId(existing.id);
        return;
      }
      const nodeId = nextNodeId(graph, `sub:${role}`);
      const count = graph.nodes.filter((x) => x.type === "subagent").length;
      const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
      let next = addNode(graph, {
        id: nodeId,
        type: "subagent",
        position: placeNear(graph, "agent", count + 12),
        data: { role, model: null, max_turns: null },
      });
      if (agentId) next = addEdge(next, nodeId, agentId);
      void saveGraph(next);
      setSelectedId(nodeId);
    },
    [graph, saveGraph],
  );

  const addRouter = useCallback(() => {
    if (!graph) return;
    const existing = graph.nodes.find((x) => x.type === "router");
    if (existing) {
      setSelectedId(existing.id);
      return;
    }
    const agentId = graph.nodes.find((x) => x.type === "agent")?.id;
    if (!agentId) return;
    const nodeId = nextNodeId(graph, "router");
    // Every message passes the router on its way to the agent: it takes the
    // place of the guardrails' (or the input's) edge into the agent.
    const before = graph.edges.find(
      (e) =>
        e.target === agentId &&
        ["guardrail", "input"].includes(graph.nodes.find((n) => n.id === e.source)?.type ?? ""),
    );
    const routerModel = (
      graph.nodes.find((n) => n.type === "agent")?.data.models as { router?: unknown } | undefined
    )?.router;
    const agentAt = graph.nodes.find((x) => x.id === agentId)?.position ?? { x: 1040, y: 0 };
    // On the main line: the agent's row, halfway from the guardrails. A
    // capability already there (older layouts had them on that row) moves
    // off it, so the two never stack.
    const g = graph.nodes.find((x) => x.type === "guardrail")?.position ?? {
      x: agentAt.x - 520,
      y: agentAt.y,
    };
    const routerAt = { x: Math.round((g.x + agentAt.x) / 2 / GRID) * GRID, y: agentAt.y };
    let next = addNode(makeRoom(graph, routerAt), {
      id: nodeId,
      type: "router",
      position: routerAt,
      data: { model: routerModel ?? { model: "haiku" } },
    });
    if (before) {
      next = removeEdges(next, [{ source: before.source, target: agentId }]);
      next = addEdge(next, before.source, nodeId);
    }
    next = addEdge(next, nodeId, agentId);
    void saveGraph(next);
    setSelectedId(nodeId);
  }, [graph, saveGraph]);

  // A suggested fix (task 5.11): its operations applied to the canvas, then
  // the normal save, which revalidates. What it added or changed is selected.
  const applySuggestedFix = useCallback(
    (fix: GraphFix) => {
      if (!graph) return;
      void saveGraph(applyFix(graph, fix));
      const focus = fixFocus(fix);
      if (focus) setSelectedId(focus);
    },
    [graph, saveGraph],
  );

  // What just happened to the drawing, said once for a screen reader: a
  // line appearing or a station vanishing is otherwise silent (task 6.8).
  const [announcement, setAnnouncement] = useState("");
  const labelsRef = useRef<Record<string, string>>({});
  const nameOf = useCallback(
    (nodeId: string) => {
      const n = graph?.nodes.find((x) => x.id === nodeId);
      return n ? stationLabel(n, labelsRef.current) : "a node";
    },
    [graph],
  );

  const connect = useCallback(
    (source: string, target: string) => {
      if (!graph) return;
      void saveGraph(addEdge(graph, source, target));
      setAnnouncement(`Connected ${nameOf(source)} to ${nameOf(target)}.`);
    },
    [graph, saveGraph, nameOf],
  );

  const deleteNodes = useCallback(
    (ids: string[]) => {
      if (!graph || ids.length === 0) return;
      setSelectedId((cur) => (cur && ids.includes(cur) ? null : cur));
      const after = removeNodes(graph, ids);
      void saveGraph(after);
      const gone = graph.nodes.filter((n) => !after.nodes.some((m) => m.id === n.id));
      if (gone.length > 0) {
        setAnnouncement(`Removed ${gone.map((n) => nameOf(n.id)).join(", ")} from the canvas.`);
      }
      // The focused station (or the drawer's Remove button) just went.
      restoreCanvasFocus(null);
    },
    [graph, saveGraph, nameOf],
  );

  const deleteEdges = useCallback(
    (pairs: { source: string; target: string }[]) => {
      if (!graph || pairs.length === 0) return;
      void saveGraph(removeEdges(graph, pairs));
      setAnnouncement(
        pairs.map((p) => `Disconnected ${nameOf(p.source)} from ${nameOf(p.target)}.`).join(" "),
      );
      // The focused line just went: to the station it left, if focus is lost.
      restoreCanvasFocus(pairs[0].source, { onlyIfLost: true });
    },
    [graph, saveGraph, nameOf],
  );

  const [publishError, setPublishError] = useState<string | null>(null);

  const askNote = usePrompt();
  const toast = useToast();

  // Remounts History after a submission, so the new version is listed.
  const [historyKey, setHistoryKey] = useState(0);
  const publish = useCallback(async () => {
    // A note travels with the version into History; it is what the admin
    // reviewing it reads first, so it is asked for every time.
    const note = await askNote({
      title: "Submit for review",
      description:
        "An admin reviews this version before anyone can chat with it. Until then, test it in Preview.",
      label: "What changed? (optional)",
      placeholder: "e.g. Added the refund policy source",
      confirmLabel: "Submit for review",
    });
    if (note === null) return;
    setBusy(true);
    setPublishError(null);
    try {
      const version = await assistants.submit(id, note.trim());
      await reload();
      setHistoryKey((k) => k + 1);
      toast(`Submitted version ${version.version_number} for review`, "success");
    } catch (err) {
      // A refused submission (invalid graph, a wrong reference) used to
      // vanish into an unhandled rejection: the button simply did nothing.
      setPublishError(
        err instanceof ApiError
          ? `Couldn't submit. ${err.message.replace(/[.!?]+$/, "")}. Fix what it names, then submit again.`
          : "Couldn't submit because the server couldn't be reached. Check your connection, then try again.",
      );
    } finally {
      setBusy(false);
    }
  }, [id, reload, askNote, toast]);

  const issues = useMemo(() => indexIssues(validation), [validation]);
  // One map for both node kinds — a data_source node looks up its source's
  // name, a database node its connection's.
  const sourceLabels = useMemo(
    () =>
      Object.fromEntries([
        ...sources.map((src) => [src.id, src.name] as const),
        ...databases.map((db) => [db.id, db.name] as const),
        ...mcps.map((s) => [s.id, s.name] as const),
      ]),
    [sources, databases, mcps],
  );
  labelsRef.current = sourceLabels;
  // MCP server nodes whose server is switched off: drawn hollow.
  const switchedOff = useMemo(() => {
    const off = new Set(mcps.filter((s) => !s.enabled).map((s) => s.id));
    return new Set(
      (graph?.nodes ?? [])
        .filter((n) => n.type === "mcp_server" && off.has(String(n.data.mcp_server_id ?? "")))
        .map((n) => n.id),
    );
  }, [graph, mcps]);

  // The problem count opens the list and moves focus to it.
  const showProblems = () => {
    if (tab !== "canvas" && tab !== "panels") setTab("canvas");
    setProblemsOpen(true);
    setProblemsFocus((n) => n + 1);
  };
  useEffect(() => {
    if (problemsFocus === 0) return;
    const el = document.getElementById(PROBLEMS_ID);
    el?.scrollIntoView({ block: "nearest" });
    el?.focus();
  }, [problemsFocus]);

  const selectedNode = graph?.nodes.find((n) => n.id === selectedId) ?? null;
  const nodeByType = (t: string) => graph?.nodes.find((n) => n.type === t) ?? null;

  if (failure) return <LoadFailed failure={failure} what="assistant" />;
  if (!detail || !graph || !config) return <BuilderLoading />;

  const input = nodeByType("input");
  const agent = nodeByType("agent");
  const guardrail = nodeByType("guardrail");
  const memory = nodeByType("memory");
  const output = nodeByType("output");
  const promptAssist = agent && (
    <PromptAssist
      assistantId={id}
      currentPrompt={String(agent.data.system_prompt ?? "")}
      model={
        (agent.data.models as { main?: { model?: string } } | undefined)?.main?.model ??
        "the main model"
      }
      canApplyRules={guardrail !== null}
      onAccept={acceptPrompt}
    />
  );

  return (
    <BuilderFrame>
      {/* Said, not shown: see `announcement` above. */}
      <p role="status" aria-live="polite" className="sr-only">
        {announcement}
      </p>
      <BuilderHeader
        name={detail.name}
        status={detail.status}
        saveText={saving > 0 ? "Saving…" : saveError ? "Not saved" : savedOnce ? "Saved" : ""}
        saveFailed={saving === 0 && Boolean(saveError)}
        errors={validation.errors.length}
        warnings={validation.warnings.length}
        problemsId={PROBLEMS_ID}
        onShowProblems={showProblems}
        chatHref={previewHref(id)}
        onPublish={publish}
        busy={busy}
        alerts={[saveError, publishError].filter((a): a is string => Boolean(a))}
        onDismissAlerts={() => {
          setSaveError(null);
          setPublishError(null);
        }}
        tabsId={TABS_ID}
        tab={tab}
        onTabChange={setTab}
        tabOptions={TAB_OPTIONS}
      />

      {tab === "canvas" && (
        <CanvasStage
          tabsId={TABS_ID}
          canvas={
            <Canvas
              graph={graph}
              schema={schema}
              issues={issues}
              sourceLabels={sourceLabels}
              selectedId={selectedId}
              onSelect={setSelectedId}
              onNodeMoved={moveNode}
              onConnect={connect}
              onDeleteNodes={deleteNodes}
              onDeleteEdges={deleteEdges}
              highlight={highlight}
              switchedOff={switchedOff}
              times={times}
              drawKey={trace?.id ?? null}
              traffic={showTraffic ? traffic : null}
            />
          }
          palette={
            <NodePalette
              className="max-h-full"
              sources={sources}
              databases={databases}
              hasKnowledgeBase={graph.nodes.some((x) => x.type === "knowledge_base")}
              onAddKnowledgeBase={addKnowledgeBase}
              onAddDataSource={addDataSource}
              onAddDatabase={addDatabase}
              toolsOnCanvas={graph.nodes
                .filter((x) => x.type === "tool")
                .map((x) => String(x.data.key))}
              onAddTool={addTool}
              mcpServers={mcps}
              onAddMcpServer={addMcpServer}
              subagentsOnCanvas={graph.nodes
                .filter((x) => x.type === "subagent")
                .map((x) => String(x.data.role))}
              hasRouter={graph.nodes.some((x) => x.type === "router")}
              onAddSubagent={addSubagent}
              onAddRouter={addRouter}
              onGoTo={setTab}
            />
          }
          onSuggest={() => setRecommending(true)}
          onTidy={() => graph && void saveGraph(tidyLayout(graph))}
          trafficToggle={<TrafficToggle on={showTraffic} onChange={setShowTraffic} />}
          trafficSummary={showTraffic && <TrafficSummary traffic={traffic} error={trafficError} />}
          traceError={traceError}
          onDismissTraceError={closeTrace}
          trace={
            trace && (
              <TraceOverlay
                trace={trace}
                graph={graph}
                selected={traceStep}
                onSelect={setTraceStep}
                onClose={closeTrace}
              />
            )
          }
          problems={
            <ValidationList
              id={PROBLEMS_ID}
              graph={graph}
              validation={validation}
              sourceLabels={sourceLabels}
              onSelectNode={setSelectedId}
              onFix={applySuggestedFix}
              busy={busy}
              open={problemsOpen}
              onOpenChange={setProblemsOpen}
            />
          }
          drawer={
            <NodeDrawer
              assistantId={id}
              node={selectedNode}
              models={models}
              sources={sources}
              databases={databases}
              httpPolicy={
                ((config?.approval_policy as { http_non_get?: string } | undefined)?.http_non_get ??
                  "require") as ApprovalMode
              }
              mcpServers={mcps}
              mcpDefault={
                ((config?.approval_policy as { mcp_default?: string } | undefined)?.mcp_default ??
                  "require") as ApprovalMode
              }
              agentAssist={promptAssist}
              sharedSubagentModel={
                (config?.models as { subagent?: { model?: string } } | undefined)?.subagent
                  ?.model ?? ""
              }
              wiredIn={wiredInto(graph, selectedId, sourceLabels)}
              connections={
                selectedId
                  ? connectionsOf(graph, selectedId, schema?.allowed_edges ?? null, sourceLabels)
                  : null
              }
              onConnect={connect}
              onDisconnect={(source, target) => deleteEdges([{ source, target }])}
              onPatch={(patch) => selectedNode && patchNode(selectedNode.id, patch)}
              onDelete={(nodeId) => deleteNodes([nodeId])}
              onClose={() => {
                setSelectedId(null);
                restoreCanvasFocus(selectedId);
              }}
            />
          }
        />
      )}

      {tab === "panels" && (
        <TabPanel tabsId={TABS_ID} value="panels" layout="scroll">
          <SettingsView
            graph={graph}
            validation={validation}
            sections={[
              input && {
                id: "input",
                title: "Input",
                stopType: "input",
                types: ["input"],
                description: "Every message comes in here. There is nothing to set.",
                body: null,
              },
              guardrail && {
                id: "guardrails",
                title: "Guardrails",
                stopType: "guardrail",
                types: ["guardrail"],
                description: "Rules and checks every message passes before the agent sees it.",
                body: (
                  <GuardrailsPanel
                    data={guardrail.data}
                    onChange={(p) => patchNode(guardrail.id, p)}
                  />
                ),
              },
              {
                id: "router",
                title: "Router",
                stopType: "router",
                types: ["router"],
                description: "Picks the effort for each message before the agent answers.",
                body: (
                  <RouterPanel
                    config={config}
                    models={models}
                    onChange={(next) => void saveConfig(next)}
                  />
                ),
              },
              agent && {
                id: "agent",
                title: "Agent",
                stopType: "agent",
                types: ["agent"],
                description: "The model and instructions that answer each message.",
                body: (
                  <AgentPanel
                    data={agent.data}
                    models={models}
                    onChange={(p) => patchNode(agent.id, p)}
                    assist={promptAssist}
                  />
                ),
              },
              memory && {
                id: "memory",
                title: "Memory",
                sub: true,
                types: ["memory"],
                description: "What the assistant keeps between chats.",
                body: <MemoryPanel data={memory.data} onChange={(p) => patchNode(memory.id, p)} />,
              },
              {
                id: "tools",
                title: "Tools",
                sub: true,
                types: ["tool"],
                description: "Built-in tools the agent can call.",
                body: <ToolsPanel config={config} onChange={(next) => void saveConfig(next)} />,
              },
              {
                id: "approvals",
                title: "Approvals",
                sub: true,
                types: [],
                description: "Which actions wait for a person to approve them.",
                body: (
                  <ApprovalPolicyPanel config={config} onChange={(next) => void saveConfig(next)} />
                ),
              },
              {
                id: "playbooks",
                title: "Playbooks",
                sub: true,
                types: [],
                description: "Procedures the assistant follows when a request matches one.",
                body: <PlaybooksPanel config={config} onChange={(next) => void saveConfig(next)} />,
              },
              {
                id: "handoff",
                title: "Hand-off",
                sub: true,
                types: [],
                description: "Who gets the conversation when the assistant can't help.",
                body: <HandoffPanel config={config} onChange={(next) => void saveConfig(next)} />,
              },
              {
                id: "budget",
                title: "Budget",
                sub: true,
                types: [],
                description: "A spending limit for this assistant.",
                body: <AssistantBudget assistantId={id} />,
              },
              {
                id: "subagents",
                title: "Subagents",
                sub: true,
                types: ["subagent"],
                description: "Helpers the agent can hand a task to.",
                body: (
                  <SubagentsPanel
                    config={config}
                    models={models}
                    onChange={(next) => void saveConfig(next)}
                  />
                ),
              },
              output && {
                id: "output",
                title: "Output",
                stopType: "output",
                types: ["output"],
                description: "How answers go back to the person asking.",
                body: <OutputPanel data={output.data} onChange={(p) => patchNode(output.id, p)} />,
              },
            ]}
            problems={
              // The same issues as on the canvas, with their fixes (task
              // 5.11): Settings used to show only the header count.
              <ValidationList
                id={PROBLEMS_ID}
                graph={graph}
                validation={validation}
                sourceLabels={sourceLabels}
                onFix={applySuggestedFix}
                floating={false}
                busy={busy}
              />
            }
          />
        </TabPanel>
      )}

      {tab === "sources" && (
        <TabPanel tabsId={TABS_ID} value="sources" layout="stack">
          <SourcesManager assistantId={id} />
        </TabPanel>
      )}

      {tab === "databases" && (
        <TabPanel tabsId={TABS_ID} value="databases" layout="stack">
          <DatabasesManager assistantId={id} />
        </TabPanel>
      )}

      {tab === "mcp" && (
        <TabPanel tabsId={TABS_ID} value="mcp" layout="stack">
          <McpServersManager assistantId={id} />
        </TabPanel>
      )}

      {tab === "feedback" && (
        <TabPanel tabsId={TABS_ID} value="feedback" layout="stack">
          <FeedbackPanel assistantId={id} />
        </TabPanel>
      )}

      {tab === "analytics" && (
        <TabPanel tabsId={TABS_ID} value="analytics" layout="stack">
          <AnalyticsPanel assistantId={id} />
        </TabPanel>
      )}

      {tab === "listing" && (
        <TabPanel tabsId={TABS_ID} value="listing" layout="stack">
          <ListingEditor
            assistantId={id}
            canEdit={Boolean(detail?.can_edit)}
            description={detail?.description ?? ""}
            onDescriptionSaved={() => void reload()}
          />
        </TabPanel>
      )}

      {tab === "history" && (
        <TabPanel tabsId={TABS_ID} value="history" layout="stack">
          <VersionHistory
            key={historyKey}
            assistant={detail}
            sourceLabels={sourceLabels}
            onChanged={reload}
          />
        </TabPanel>
      )}

      {tab === "evals" && (
        <TabPanel tabsId={TABS_ID} value="evals" layout="stack">
          <EvalsManager assistantId={id} />
        </TabPanel>
      )}

      {tab === "json" && (
        <TabPanel tabsId={TABS_ID} value="json" layout="scroll">
          <CompiledConfigView stale={configStale}>
            <JsonView value={config} />
          </CompiledConfigView>
        </TabPanel>
      )}

      <Dialog
        open={recommending}
        onClose={() => setRecommending(false)}
        title="Suggest a pipeline"
        // It holds a typed description: a stray click outside must not lose it.
        dismissOnBackdrop={false}
        description="Knowledge base, databases, tools and a system prompt chosen for what this assistant is for. Nothing changes until you apply it."
        wide
      >
        {recommending && (
          <PipelineRecommend
            initialDescription={detail.description}
            request={(description) => assist.recommendPipeline(id, { description })}
            applyLabel="Apply to the draft"
            onApply={async (suggestion) => {
              // The normal config save: it lays out the graph, keeping nodes
              // already on the canvas where they are.
              await saveConfig(suggestion.config);
              setRecommending(false);
              setTab("canvas");
            }}
            onCancel={() => setRecommending(false)}
          />
        )}
      </Dialog>
    </BuilderFrame>
  );
}
