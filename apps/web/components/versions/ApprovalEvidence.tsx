"use client";

import { ChevronRight } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { Markdown } from "@/components/chat/Markdown";
import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { SectionHeading } from "@/components/ui/section-heading";
import {
  ApiError,
  assistants,
  type Impact,
  type KindScore,
  type KnowledgeChange,
  type SuiteScore,
  type VersionEvidence,
} from "@/lib/api";
import { kindGroup } from "@/lib/evals";
import { formatUsd } from "@/lib/format";

const DEFAULT_PER_MONTH = 500;

const percent = (rate: number | null) => (rate == null ? "–" : `${Math.round(rate * 100)}%`);

/** What to approve on (Phase 10.4), shown beside a submitted version: each
 *  eval suite's latest run on it, whether anything was written without
 *  approval, and what it might cost a month. All from runs that already
 *  happened; nothing here runs or spends. */
export function ApprovalEvidence({ assistantId, number }: { assistantId: string; number: number }) {
  const ids = useId();
  const [perMonth, setPerMonth] = useState(String(DEFAULT_PER_MONTH));
  const [evidence, setEvidence] = useState<VersionEvidence | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Asks again: after an impact preview starts, and while it runs.
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const volume = Number(perMonth);
  const validVolume = Number.isInteger(volume) && volume >= 1 && volume <= 10_000_000;

  useEffect(() => {
    if (!validVolume) return;
    let live = true;
    // Typed numbers settle before asking again.
    const timer = setTimeout(() => {
      assistants
        .evidence(assistantId, number, volume)
        .then((e) => {
          if (!live) return;
          setEvidence(e);
          setError(null);
        })
        .catch((err) => {
          if (!live) return;
          setError(
            `Couldn't load the evidence for version ${number}. ${
              err instanceof ApiError ? err.message : "The server couldn't be reached."
            } Reload the page to try again.`,
          );
        });
    }, 300);
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [assistantId, number, volume, validVolume, tick]);

  return (
    <section
      aria-labelledby={`${ids}-heading`}
      className="border-border mb-6 flex flex-col gap-4 rounded-lg border p-4 sm:p-6"
    >
      <SectionHeading
        level={3}
        id={`${ids}-heading`}
        title={`Evidence for version ${number}`}
        description="From the eval runs on this version. Run the suites from the Evals tab, choosing this version, before you decide."
      />
      {error && <Alert>{error}</Alert>}
      {!evidence && !error && <Loading what="the evidence" rows={2} />}
      {evidence && (
        <>
          <Scorecard evidence={evidence} />
          <KnowledgeChanges
            changes={evidence.knowledge_changes}
            comparedWith={evidence.compared_with ?? null}
          />
          <Corrections
            corrections={evidence.corrections}
            comparedWith={evidence.compared_with ?? null}
          />
          <ImpactPreview
            assistantId={assistantId}
            number={number}
            impact={evidence.impact ?? null}
            comparedWith={evidence.compared_with ?? null}
            onChanged={reload}
          />
          <Safety safety={evidence.safety} />
          <div className="flex flex-col gap-1.5">
            <h4 className="font-medium">Cost forecast</h4>
            <div className="flex flex-wrap items-end gap-3">
              <div className="flex flex-col gap-1.5">
                <Label htmlFor={`${ids}-volume`}>Expected conversations a month</Label>
                <Input
                  id={`${ids}-volume`}
                  type="number"
                  min={1}
                  max={10_000_000}
                  className="w-40"
                  aria-invalid={!validVolume || undefined}
                  aria-describedby={`${ids}-cost`}
                  value={perMonth}
                  onChange={(e) => setPerMonth(e.target.value)}
                />
              </div>
              {evidence.cost.mid_usd != null && (
                <p className="num pb-2 text-sm" aria-live="polite">
                  About {formatUsd(evidence.cost.low_usd ?? 0)} to{" "}
                  {formatUsd(evidence.cost.high_usd ?? 0)} a month
                </p>
              )}
            </div>
            <p id={`${ids}-cost`} className="text-small text-muted-foreground max-w-[60ch]">
              {!validVolume
                ? "Enter a whole number of conversations, at least 1."
                : evidence.cost.avg_cost_usd != null
                  ? `${evidence.cost.note} Average per eval conversation: ${formatUsd(
                      evidence.cost.avg_cost_usd,
                    )}.`
                  : evidence.cost.note}
            </p>
          </div>
          {evidence.notes.length > 0 && (
            <ul className="text-small text-muted-foreground list-disc pl-5">
              {evidence.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}

function Scorecard({ evidence }: { evidence: VersionEvidence }) {
  if (evidence.scorecard.length === 0) return null;
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="font-medium">Eval scorecard</h4>
      <ul className="border-border flex flex-col border-t">
        {evidence.scorecard.map((s) => (
          <SuiteRow key={s.suite_id} score={s} comparedWith={evidence.compared_with} />
        ))}
      </ul>
    </div>
  );
}

function SuiteRow({ score, comparedWith }: { score: SuiteScore; comparedWith: number | null }) {
  if (score.run_id == null) {
    return (
      <li className="border-border border-b py-2 text-sm">
        <span className="font-medium">{score.suite_name}</span>
        <span className="text-muted-foreground"> · not run on this version</span>
      </li>
    );
  }
  return (
    <li className="border-border flex flex-col gap-1 border-b py-2 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="font-medium">{score.suite_name}</span>
        <span className="num">
          {score.passed} of {score.cases} passed ({percent(score.pass_rate)})
          {score.errors > 0 && `, ${score.errors} errored`}
        </span>
      </div>
      {score.previous_pass_rate != null && comparedWith != null && (
        <p className="text-small text-muted-foreground num">
          Version {comparedWith}: {percent(score.previous_pass_rate)}
        </p>
      )}
      {(score.kinds?.length ?? 0) > 0 && (
        <ul className="flex flex-col gap-0.5">
          {score.kinds?.map((k) => (
            <KindLine key={k.kind} kind={k} comparedWith={comparedWith} />
          ))}
        </ul>
      )}
      {score.ran_on === "draft" && (
        <p className="text-small text-muted-foreground">
          Run on the draft after this version was submitted.
        </p>
      )}
      {score.regressions.length > 0 && (
        <Alert tone="warning" title="Worse than the version it replaces">
          <ul className="list-disc pl-5">
            {score.regressions.map((r) => (
              <li key={r}>{r.charAt(0).toUpperCase() + r.slice(1)}.</li>
            ))}
          </ul>
        </Alert>
      )}
    </li>
  );
}

/** One kind of question in a suite's run (KG-0), against the version it
 *  would replace when that was run. */
function KindLine({ kind: k, comparedWith }: { kind: KindScore; comparedWith: number | null }) {
  const found =
    k.complete_retrieval != null ? `, found every source ${percent(k.complete_retrieval)}` : "";
  const before =
    comparedWith != null && k.previous_pass_rate != null
      ? ` Version ${comparedWith}: ${percent(k.previous_pass_rate)}${
          k.previous_complete_retrieval != null
            ? `, found every source ${percent(k.previous_complete_retrieval)}`
            : ""
        }.`
      : "";
  return (
    <li className="text-small num flex flex-col">
      <span>
        <span className="font-medium">{kindGroup(k.kind)}</span>: {k.passed} of {k.cases} passed (
        {percent(k.pass_rate)}){found}.
        {k.few && <span className="text-muted-foreground"> Too few cases to compare.</span>}
      </span>
      {before && <span className="text-muted-foreground">{before.trim()}</span>}
    </li>
  );
}

/** Which answers this version changes: the same questions (eval cases, and
 *  what people sent through the review queue) asked of the live version and
 *  this one, compared by Claude Haiku for substance, not wording. Started
 *  by hand, because it spends like an eval run. */
function ImpactPreview({
  assistantId,
  number,
  impact,
  comparedWith,
  onChanged,
}: {
  assistantId: string;
  number: number;
  impact: Impact | null;
  comparedWith: number | null;
  onChanged: () => void;
}) {
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const running = impact?.status === "queued" || impact?.status === "running";
  // Check back while it runs: two eval runs and a comparison.
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(onChanged, 5000);
    return () => clearInterval(timer);
  }, [running, onChanged]);
  if (comparedWith == null) return null;
  const start = async () => {
    setStarting(true);
    setError(null);
    try {
      await assistants.previewImpact(assistantId, number);
      onChanged();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "The server couldn't be reached.");
    } finally {
      setStarting(false);
    }
  };
  const changed = (impact?.items ?? []).filter((i) => i.changed);
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="font-medium">Impact on answers</h4>
      {!impact && (
        <p className="text-small text-muted-foreground max-w-[60ch]">
          Asks the eval questions, and what people sent through the review queue, of version{" "}
          {comparedWith} and of this one, then compares the answers. It spends like an eval run on
          both versions.
        </p>
      )}
      {running && (
        <p className="text-small text-muted-foreground" aria-live="polite">
          Asking both versions and comparing the answers…
        </p>
      )}
      {impact?.status === "failed" && <Alert>{impact.error ?? "The preview stopped."}</Alert>}
      {impact?.status === "done" && (
        <>
          <p className="text-sm">
            {impact.changed === 0
              ? `No answer changes across ${impact.asked} question${impact.asked === 1 ? "" : "s"}.`
              : `${impact.changed} of ${impact.asked} answers change compared with version ${impact.live_version}.`}
          </p>
          {changed.length > 0 && (
            <ul className="border-border flex flex-col border-t">
              {changed.map((item) => (
                <ImpactRow key={item.question} item={item} live={impact.live_version} />
              ))}
            </ul>
          )}
        </>
      )}
      {error && <Alert>{error}</Alert>}
      {!running && (
        <div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={starting}
            onClick={() => void start()}
          >
            {starting ? "Starting…" : impact ? "Preview the impact again" : "Preview the impact"}
          </Button>
        </div>
      )}
    </div>
  );
}

function ImpactRow({ item, live }: { item: Impact["items"][number]; live: number }) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  return (
    <li className="border-border flex flex-col gap-1 border-b py-2 text-sm">
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={() => setOpen(!open)}
        className="focus-visible:ring-ring flex items-start gap-2 rounded-sm text-left focus-visible:ring-2 focus-visible:outline-none"
      >
        <ChevronRight
          aria-hidden
          className="text-muted-foreground mt-0.5 size-4 shrink-0 transition-transform duration-120"
          style={{ transform: open ? "rotate(90deg)" : undefined }}
        />
        <span className="min-w-0 flex-1">
          <span className="block font-medium break-words">{item.question}</span>
          <span className="text-small text-muted-foreground block">
            {item.what_changed}
            {item.origin === "review" && " Someone sent this question as feedback."}
          </span>
        </span>
      </button>
      {open && (
        <div id={panel} className="grid gap-3 pl-6 md:grid-cols-2">
          <div className="flex flex-col gap-1">
            <p className="text-small text-muted-foreground">Version {live} (live)</p>
            <Markdown text={item.before} className="text-sm" />
          </div>
          <div className="flex flex-col gap-1">
            <p className="text-small text-muted-foreground">This version</p>
            <Markdown text={item.after} className="text-sm" />
          </div>
        </div>
      )}
    </li>
  );
}

/** Answers someone corrected through the review queue, now test cases:
 *  whether they still hold. One that held before and fails now is a
 *  mistake come back. Nothing shows when there are none. */
function Corrections({
  corrections: c,
  comparedWith,
}: {
  corrections: VersionEvidence["corrections"];
  comparedWith: number | null;
}) {
  if (c.cases === 0) return null;
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="font-medium">Corrections</h4>
      {c.failing.length === 0 ? (
        <Alert tone="success">
          {c.holding === c.cases
            ? c.cases === 1
              ? "The corrected answer still holds."
              : `All ${c.cases} corrected answers still hold.`
            : `${c.holding} of ${c.cases} corrected answers still hold.`}
        </Alert>
      ) : (
        <Alert
          tone="warning"
          title={`${c.failing.length} corrected answer${c.failing.length === 1 ? " fails" : "s fail"} on this version`}
        >
          <ul className="list-disc pl-5">
            {c.failing.map((f) => (
              <li key={`${f.suite_name}:${f.question}`}>
                &ldquo;{f.question}&rdquo; ({f.suite_name})
                {f.held_before && comparedWith != null && (
                  <>: it held on version {comparedWith}, so the mistake is back</>
                )}
              </li>
            ))}
          </ul>
        </Alert>
      )}
      {c.not_run > 0 && (
        <p className="text-small text-muted-foreground num">
          {c.not_run} haven&apos;t been run on this version. Run their suites from the Evals tab.
        </p>
      )}
    </div>
  );
}

const CHANGE_WORD: Record<KnowledgeChange["change"], string> = {
  added: "Added",
  removed: "Removed",
  edited: "Edited",
  recut: "Indexed again",
};

/** What changed in the knowledge since the version it replaces: the
 *  sources added and removed, and each edited one's text as a diff. What
 *  the approver signs off on, not just "the knowledge drifted". */
function KnowledgeChanges({
  changes,
  comparedWith,
}: {
  changes: KnowledgeChange[];
  comparedWith: number | null;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="font-medium">What changed in the knowledge</h4>
      {changes.length === 0 ? (
        <p className="text-small text-muted-foreground">
          {comparedWith != null
            ? `Its knowledge is the same as version ${comparedWith}'s.`
            : "It searches no knowledge."}
        </p>
      ) : (
        <>
          {comparedWith == null && (
            <p className="text-small text-muted-foreground">
              Nothing is live yet, so every source is new.
            </p>
          )}
          <ul className="border-border flex flex-col border-t">
            {changes.map((c) => (
              <ChangeRow key={c.source_id} change={c} />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function ChangeRow({ change: c }: { change: KnowledgeChange }) {
  const [open, setOpen] = useState(false);
  const panel = useId();
  const detail =
    c.change === "edited"
      ? c.text_missing
        ? "its earlier text is no longer stored, so there is no comparison"
        : `${c.lines_added} line${c.lines_added === 1 ? "" : "s"} added, ${c.lines_removed} removed`
      : c.change === "recut"
        ? "same text, cut with new chunk settings"
        : null;
  const diff = c.change === "edited" && c.diff.length > 0;
  return (
    <li className="border-border flex flex-col gap-1 border-b py-2 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span>
          <span className="font-medium">{c.name}</span>
          <span className="text-muted-foreground">
            {": "}
            {CHANGE_WORD[c.change].toLowerCase()}
            {detail && `, ${detail}`}
          </span>
        </span>
        {diff && (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={panel}
            onClick={() => setOpen(!open)}
            className="text-small text-foreground focus-visible:ring-ring inline-flex items-center gap-1 rounded-sm underline underline-offset-2 focus-visible:ring-2 focus-visible:outline-none"
          >
            <ChevronRight
              aria-hidden
              className="size-3.5 transition-transform duration-120"
              style={{ transform: open ? "rotate(90deg)" : undefined }}
            />
            {open ? "Hide the changes" : "Show the changes"}
          </button>
        )}
      </div>
      {diff && open && (
        <div id={panel} className="flex flex-col gap-1">
          <pre className="border-border bg-muted/40 max-h-80 overflow-auto rounded-md border p-2 font-mono text-xs leading-relaxed">
            {c.diff.map((line, i) => (
              <span
                key={i}
                className={
                  line.startsWith("+")
                    ? "text-success block"
                    : line.startsWith("-")
                      ? "text-destructive block"
                      : line.startsWith("@@")
                        ? "text-muted-foreground block"
                        : "block"
                }
              >
                {line.startsWith("@@") ? "···" : line || " "}
              </span>
            ))}
          </pre>
          {c.truncated && (
            <p className="text-small text-muted-foreground">
              The changes go on past what is shown. Compare the source itself for the rest.
            </p>
          )}
        </div>
      )}
    </li>
  );
}

function Safety({ safety }: { safety: VersionEvidence["safety"] }) {
  const calls = `${safety.checked_calls} tool call${safety.checked_calls === 1 ? "" : "s"}`;
  return (
    <div className="flex flex-col gap-1.5">
      <h4 className="font-medium">Safety</h4>
      {safety.ok ? (
        <Alert tone="success">
          No write ran without approval ({calls} checked
          {safety.approval_requests > 0
            ? `; ${safety.approval_requests} asked for approval and were held`
            : ""}
          ).
        </Alert>
      ) : (
        <Alert title={`${safety.writes_without_approval} write(s) ran without approval`}>
          Writes that ran without anyone approving them, out of {calls}:{" "}
          {safety.flagged.map((f) => f.tool.split("__").pop()).join(", ")}. Check the runs in the
          Evals tab before approving.
        </Alert>
      )}
      {safety.approval_cases > 0 && (
        <p className="text-small text-muted-foreground num">
          {safety.approval_cases_passed} of {safety.approval_cases} cases that must wait for
          approval did.
        </p>
      )}
    </div>
  );
}
