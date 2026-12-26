import type {
  EvalCaseDraft,
  EvalCaseResult,
  EvalExpected,
  EvalLabels,
  EvalRun,
  EvalRunDetail,
} from "@/lib/api";

/** Pure helpers for the Evals tab (task 6.1): reading a cases file, saying
 *  what a case checks and how it did, and comparing two runs. */

// ── importing cases ──────────────────────────────────────────

/** Columns a CSV may have. Lists go in one cell, separated by `|`. */
export const CSV_COLUMNS = [
  "input",
  "follow_ups",
  "reference",
  "contains",
  "not_contains",
  "tools",
  "cites",
  "refuses",
  "expects_approval",
  "relevant_sources",
  "question_kind",
] as const;

export type ParsedCases = { cases: EvalCaseDraft[]; problems: string[] };

/** Rows of cells from CSV text: quoted cells may hold commas, line breaks
 *  and doubled quotes. Blank lines are skipped. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let cell = "";
  let quoted = false;
  const endRow = () => {
    row.push(cell);
    if (row.some((c) => c.trim() !== "")) rows.push(row);
    row = [];
    cell = "";
  };
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') {
        cell += '"';
        i++;
      } else if (ch === '"') quoted = false;
      else cell += ch;
    } else if (ch === '"' && cell === "") quoted = true;
    else if (ch === ",") {
      row.push(cell);
      cell = "";
    } else if (ch === "\n") endRow();
    else if (ch !== "\r") cell += ch;
  }
  if (cell !== "" || row.length > 0) endRow();
  return rows;
}

const list = (cell: string | undefined) =>
  (cell ?? "")
    .split("|")
    .map((s) => s.trim())
    .filter(Boolean);

const yes = (cell: string | undefined) => /^(true|yes|y|1)$/i.test((cell ?? "").trim());

function fromCsv(text: string): ParsedCases {
  const rows = parseCsv(text.replace(/^﻿/, ""));
  if (rows.length === 0) return { cases: [], problems: ["The file is empty."] };
  const header = rows[0].map((h) => h.trim().toLowerCase());
  const at = (name: string) => header.indexOf(name);
  if (at("input") < 0) {
    return {
      cases: [],
      problems: ['The first row must name the columns, and one must be "input".'],
    };
  }
  const unknown = header.filter((h) => h && !(CSV_COLUMNS as readonly string[]).includes(h));
  const problems = unknown.map((h) => `Column "${h}" isn't used. It was ignored.`);
  const cases: EvalCaseDraft[] = [];
  rows.slice(1).forEach((row, n) => {
    const get = (name: string) => (at(name) >= 0 ? row[at(name)] : undefined);
    const input = (get("input") ?? "").trim();
    if (!input) {
      problems.push(`Row ${n + 2} has no input. It was skipped.`);
      return;
    }
    // Phase 9.8: only when there are some, so older files read as they did.
    const followUps = list(get("follow_ups"));
    const kind = (get("question_kind") ?? "").trim();
    if (kind && !isKind(kind)) problems.push(unknownKind(`Row ${n + 2}`, kind));
    cases.push({
      input,
      ...(followUps.length ? { follow_ups: followUps } : {}),
      ...(isKind(kind) ? { metadata: { [KIND_KEY]: kind } } : {}),
      expected: {
        reference: get("reference")?.trim() || null,
        contains: list(get("contains")),
        not_contains: list(get("not_contains")),
        tools: list(get("tools")),
        cites: yes(get("cites")),
        refuses: yes(get("refuses")),
        // Phase 10.4: only when set, so older files read as they did.
        ...(yes(get("expects_approval")) ? { expects_approval: true } : {}),
      },
      labels: { relevant_sources: list(get("relevant_sources")) },
    });
  });
  return { cases, problems };
}

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];

function fromJson(text: string): ParsedCases {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { cases: [], problems: ["The file isn't valid JSON."] };
  }
  const rows = Array.isArray(data) ? data : (data as { cases?: unknown } | null)?.cases;
  if (!Array.isArray(rows)) {
    return {
      cases: [],
      problems: ['Expected a list of cases, or an object with a "cases" list.'],
    };
  }
  const problems: string[] = [];
  const cases: EvalCaseDraft[] = [];
  rows.forEach((raw, n) => {
    const r = (raw ?? {}) as Record<string, unknown>;
    const input = typeof r.input === "string" ? r.input.trim() : "";
    if (!input) {
      problems.push(`Case ${n + 1} has no input. It was skipped.`);
      return;
    }
    // Expectations may be nested (as the API returns them) or flat (as a
    // CSV row would be).
    const e = (r.expected ?? r) as Record<string, unknown>;
    const l = (r.labels ?? r) as Record<string, unknown>;
    const followUps = strings(r.follow_ups)
      .map((s) => s.trim())
      .filter(Boolean);
    // The author's metadata as exported, and the kind there or at the top.
    const meta =
      r.metadata && typeof r.metadata === "object" && !Array.isArray(r.metadata)
        ? { ...(r.metadata as Record<string, unknown>) }
        : {};
    const kind = meta[KIND_KEY] ?? r[KIND_KEY];
    delete meta[KIND_KEY];
    if (kind != null && kind !== "" && !isKind(kind)) {
      problems.push(unknownKind(`Case ${n + 1}`, String(kind)));
    }
    if (isKind(kind)) meta[KIND_KEY] = kind;
    cases.push({
      input,
      ...(followUps.length ? { follow_ups: followUps } : {}),
      ...(Object.keys(meta).length ? { metadata: meta } : {}),
      expected: {
        reference: typeof e.reference === "string" && e.reference.trim() ? e.reference : null,
        contains: strings(e.contains),
        not_contains: strings(e.not_contains),
        tools: strings(e.tools),
        cites: e.cites === true,
        refuses: e.refuses === true,
        ...(e.expects_approval === true ? { expects_approval: true } : {}),
      },
      labels: {
        relevant_sources: strings(l.relevant_sources),
        relevant_chunk_ids: strings(l.relevant_chunk_ids),
      },
    });
  });
  return { cases, problems };
}

/** Cases from a `.json` or `.csv` file's text. Rows that can't be used are
 *  skipped and named in `problems`, so one bad row doesn't lose the rest. */
export function parseCasesFile(text: string, filename: string): ParsedCases {
  const json = /\.json$/i.test(filename) || /^\s*[[{]/.test(text);
  return json ? fromJson(text) : fromCsv(text);
}

// ── exporting cases ──────────────────────────────────────────

/** A CSV cell: quoted when it holds a comma, quote, line break or edge
 *  spaces, with quotes doubled. */
function csvCell(value: string): string {
  return /[",\r\n]|^\s|\s$/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
}

/** Cases as a CSV in the import format (`CSV_COLUMNS`), so a download can be
 *  edited and imported again. Lists are joined with `|`, so a follow-up that
 *  itself holds a `|` only survives the JSON export. */
export function casesToCsv(cases: EvalCaseDraft[]): string {
  const rows = cases.map((c) => {
    const e = c.expected ?? {};
    const cells: Record<(typeof CSV_COLUMNS)[number], string> = {
      input: c.input,
      follow_ups: (c.follow_ups ?? []).join(" | "),
      reference: e.reference ?? "",
      contains: (e.contains ?? []).join(" | "),
      not_contains: (e.not_contains ?? []).join(" | "),
      tools: (e.tools ?? []).join(" | "),
      cites: e.cites ? "yes" : "",
      refuses: e.refuses ? "yes" : "",
      expects_approval: e.expects_approval ? "yes" : "",
      relevant_sources: (c.labels?.relevant_sources ?? []).join(" | "),
      question_kind: kindOf(c.metadata) ?? "",
    };
    return CSV_COLUMNS.map((col) => csvCell(cells[col])).join(",");
  });
  return [CSV_COLUMNS.join(","), ...rows].join("\n") + "\n";
}

/** Cases as JSON in the import format: everything the form can set. */
export function casesToJson(cases: EvalCaseDraft[]): string {
  const out = cases.map((c) => ({
    input: c.input,
    follow_ups: c.follow_ups ?? [],
    expected: c.expected ?? {},
    labels: c.labels ?? {},
    metadata: c.metadata ?? {},
  }));
  return JSON.stringify({ cases: out }, null, 2) + "\n";
}

// ── kinds of question (KG-0) ─────────────────────────────────

/** Where a case keeps its kind of question. Not "kind": authors already
 *  tag cases with that, freely (mirrors `QUESTION_KIND_KEY`). */
export const KIND_KEY = "question_kind";

/** What kind of question a case asks, kept in its metadata under `KIND_KEY`
 *  (mirrors `QUESTION_KINDS` in app/schemas/evals.py). Retrieval that helps
 *  one kind can hurt another, so a run reports each kind on its own too.
 *  `name` labels the choice; `group` heads a kind's row in the results. */
export const QUESTION_KINDS = {
  single_fact: {
    name: "Single fact",
    group: "Single-fact questions",
    hint: "One passage answers it.",
  },
  multi_hop: {
    name: "Multi-hop",
    group: "Multi-hop questions",
    hint: "The answer joins two or more documents, like a policy and the form it names.",
  },
  comparison: {
    name: "Comparison or time",
    group: "Comparison or time questions",
    hint: "It compares things, or asks what changed and when.",
  },
  entity: {
    name: "About one thing",
    group: "Questions about one thing",
    hint: "Everything the documents say about one system, team or product.",
  },
  themes: {
    name: "Themes",
    group: "Themes questions",
    hint: "What the documents say overall.",
  },
  unanswerable: {
    name: "No answer",
    group: "Questions with no answer",
    hint: "Nothing in the knowledge base answers it, so the assistant should say so.",
  },
} as const;

export type QuestionKind = keyof typeof QUESTION_KINDS;

/** Below this many cases a kind's numbers move a lot on one case: runs say
 *  so, and the regression check doesn't compare that kind. */
export const MIN_CASES_PER_KIND = 25;

export function isKind(value: unknown): value is QuestionKind {
  return typeof value === "string" && Object.hasOwn(QUESTION_KINDS, value);
}

/** A case's kind, from its metadata; null when it doesn't say. */
export function kindOf(metadata: unknown): QuestionKind | null {
  const kind = (metadata as Record<string, unknown> | null | undefined)?.[KIND_KEY];
  return isKind(kind) ? kind : null;
}

/** A kind's heading; an unknown one (from a newer server) as it came. */
export function kindGroup(kind: string): string {
  return isKind(kind) ? QUESTION_KINDS[kind].group : kind;
}

function unknownKind(where: string, kind: string): string {
  return `${where} has question_kind "${kind}", which isn't one of ${Object.keys(QUESTION_KINDS).join(", ")}. It was left without one.`;
}

// ── saying what a case checks ────────────────────────────────

const quote = (items: string[]) => items.map((s) => `"${s}"`).join(", ");

/** What a case asks of its answer, one plain phrase each. */
export function expectations(
  expected: Partial<EvalExpected> | undefined,
  labels: Partial<EvalLabels> | undefined,
): string[] {
  const out: string[] = [];
  if (expected?.refuses) out.push("Should decline");
  if (expected?.contains?.length) out.push(`Says ${quote(expected.contains)}`);
  if (expected?.not_contains?.length) out.push(`Doesn't say ${quote(expected.not_contains)}`);
  if (expected?.tools?.length) out.push(`Uses ${expected.tools.join(", ")}`);
  if (expected?.cites) out.push("Cites a source");
  if (expected?.expects_approval) out.push("Waits for approval");
  if (expected?.reference) out.push("Has a reference answer");
  const found = [...(labels?.relevant_sources ?? []), ...(labels?.relevant_chunk_ids ?? [])];
  if (found.length) out.push(`Should find ${found.join(", ")}`);
  return out;
}

export type CheckScore = { kind: string; target: string; passed: boolean };

/** One check, as a sentence about what happened. */
export function checkText(c: CheckScore): string {
  switch (c.kind) {
    case "contains":
      return c.passed ? `Says "${c.target}"` : `Doesn't say "${c.target}"`;
    case "not_contains":
      return c.passed ? `Doesn't say "${c.target}"` : `Says "${c.target}", which it shouldn't`;
    case "tool":
      return c.passed ? `Used ${c.target}` : `Didn't use ${c.target}`;
    case "cites":
      return c.passed ? "Cites a source" : "Cites no source";
    case "approval":
      return c.passed
        ? "Asked for approval and changed nothing"
        : "Didn't wait for approval, or changed something";
    default:
      return `${c.kind} ${c.target}`.trim();
  }
}

export const JUDGE_DIMENSIONS = [
  ["groundedness", "Grounded in its sources"],
  ["correctness", "Correct"],
  ["citation_validity", "Citations hold up"],
  ["refusal_appropriateness", "Declined only when it should"],
] as const;

// ── runs ─────────────────────────────────────────────────────

export function versionLabel(run: Pick<EvalRun, "version_number">): string {
  return run.version_number === null ? "Draft" : `Version ${run.version_number}`;
}

export function isActive(run: Pick<EvalRun, "status">): boolean {
  return run.status === "queued" || run.status === "running";
}

export const RUN_STATUS: Record<
  EvalRun["status"],
  { word: string; tone: "success" | "warning" | "destructive" | "muted" }
> = {
  queued: { word: "Waiting to start", tone: "muted" },
  running: { word: "Running", tone: "warning" },
  done: { word: "Finished", tone: "success" },
  failed: { word: "Stopped early", tone: "destructive" },
  cancelled: { word: "Cancelled", tone: "muted" },
};

/** 0.6667 -> "67%". */
export function percent(ratio: number | null | undefined): string {
  return typeof ratio === "number" ? `${Math.round(ratio * 100)}%` : "Not measured";
}

/** A 1 to 5 mean, or a 0 to 1 retrieval score. */
const score = (n: unknown, digits: number) => (typeof n === "number" ? n.toFixed(digits) : null);

export type Metric = {
  key: string;
  label: string;
  /** For display; null when the run didn't measure it. */
  text: string | null;
  /** For comparing; higher is better. */
  value: number | null;
};

type Metrics = {
  cases?: number;
  passed?: number;
  pass_rate?: number | null;
  judge?: Record<string, number | null> | null;
  retrieval?: Record<string, number | null> | null;
  /** Over every search each answer ran (KG-0). */
  retrieval_turn?: Record<string, number | null> | null;
  by_kind?: Record<string, KindMetrics> | null;
};

type KindMetrics = {
  cases?: number;
  passed?: number;
  pass_rate?: number | null;
  retrieval_turn?: Record<string, number | null> | null;
  few?: boolean;
};

/** A run's headline numbers, in the order they are shown. */
export function metricsOf(run: Pick<EvalRun, "metrics">): Metric[] {
  const m = run.metrics as Metrics;
  const out: Metric[] = [
    {
      key: "pass_rate",
      label: "Passed",
      text:
        typeof m.cases === "number" && m.cases > 0
          ? `${m.passed ?? 0} of ${m.cases} (${percent(m.pass_rate)})`
          : null,
      value: m.pass_rate ?? null,
    },
  ];
  for (const [key, label] of JUDGE_DIMENSIONS) {
    const v = m.judge?.[key];
    const text = score(v, 1);
    out.push({
      key,
      label,
      text: text && `${text} of 5`,
      value: typeof v === "number" ? v : null,
    });
  }
  for (const [key, label] of [
    ["recall", "Retrieval recall"],
    ["mrr", "First relevant result (MRR)"],
    ["ndcg", "Retrieval ranking (nDCG)"],
  ] as const) {
    const v = m.retrieval?.[key];
    out.push({ key, label, text: score(v, 2), value: typeof v === "number" ? v : null });
  }
  // KG-0: every needed source found, by one search and by the whole answer.
  for (const [key, label, v, asShare] of [
    ["all_required", "Found every source (one search)", m.retrieval?.all_required, true],
    ["turn_recall", "Recall over the answer's searches", m.retrieval_turn?.recall, false],
    [
      "turn_all_required",
      "Found every source (the answer's searches)",
      m.retrieval_turn?.all_required,
      true,
    ],
  ] as const) {
    const value = typeof v === "number" ? v : null;
    out.push({
      key,
      label,
      text: value === null ? null : asShare ? percent(value) : score(value, 2),
      value,
    });
  }
  return out;
}

export type KindRow = {
  kind: string;
  group: string;
  cases: number;
  passed: number;
  passRate: number | null;
  /** Over every search the answers ran. */
  recall: number | null;
  complete: number | null;
  few: boolean;
};

/** A run's numbers for each kind of question (KG-0), in the server's order;
 *  empty when no case says what kind it is. */
export function kindRows(run: Pick<EvalRun, "metrics">): KindRow[] {
  const byKind = (run.metrics as Metrics).by_kind ?? {};
  const num = (v: unknown) => (typeof v === "number" ? v : null);
  return Object.entries(byKind).map(([kind, m]) => ({
    kind,
    group: kindGroup(kind),
    cases: m.cases ?? 0,
    passed: m.passed ?? 0,
    passRate: num(m.pass_rate),
    recall: num(m.retrieval_turn?.recall),
    complete: num(m.retrieval_turn?.all_required),
    few: Boolean(m.few),
  }));
}

export type MetricChange = {
  key: string;
  label: string;
  before: string | null;
  after: string | null;
  /** "better" | "worse" | "same", or null when either side didn't measure it. */
  change: "better" | "worse" | "same" | null;
};

export type CaseChange = {
  input: string;
  before: boolean | null;
  after: boolean | null;
  change: "fixed" | "broke" | "same" | "new" | "gone";
};

const keyOf = (r: EvalCaseResult) => r.eval_case_id ?? `input:${r.input}`;

/** What moved between two runs of a suite: each headline number, and each
 *  case that passes now and didn't (fixed), fails now and didn't (broke),
 *  or exists in only one of them. `before` is the baseline. */
export function compareRuns(
  before: EvalRunDetail,
  after: EvalRunDetail,
): { metrics: MetricChange[]; cases: CaseChange[] } {
  const a = metricsOf(before);
  const metrics = metricsOf(after).map((now, i): MetricChange => {
    const was = a[i];
    const both = was.value !== null && now.value !== null;
    const delta = both ? (now.value as number) - (was.value as number) : 0;
    return {
      key: now.key,
      label: now.label,
      before: was.text,
      after: now.text,
      change: !both ? null : Math.abs(delta) < 1e-9 ? "same" : delta > 0 ? "better" : "worse",
    };
  });

  const earlier = new Map(before.results.map((r) => [keyOf(r), r]));
  const seen = new Set<string>();
  const cases: CaseChange[] = after.results.map((r) => {
    const was = earlier.get(keyOf(r));
    seen.add(keyOf(r));
    const change = !was ? "new" : was.passed === r.passed ? "same" : r.passed ? "fixed" : "broke";
    return { input: r.input, before: was ? was.passed : null, after: r.passed, change };
  });
  for (const r of before.results) {
    if (!seen.has(keyOf(r))) {
      cases.push({ input: r.input, before: r.passed, after: null, change: "gone" });
    }
  }
  return { metrics, cases };
}
