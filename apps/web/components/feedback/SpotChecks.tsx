"use client";

import { useEffect, useId, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  ApiError,
  spotChecks,
  type FailingCheck,
  type SpotCheckTrend,
  type SpotCheckWeek,
} from "@/lib/api";
import { formatDate, formatRelative, formatUsd } from "@/lib/format";

/** The judge's four questions, as builders read them (app/evals/judge.py). */
export const DIMENSIONS: Record<string, string> = {
  groundedness: "Grounded in its sources",
  correctness: "Correct",
  citation_validity: "Citations hold up",
  refusal_appropriateness: "Declines only when it should",
};

/** Recent weeks, compared with as many before them. */
const SPAN = 4;

function passShare(weeks: SpotCheckWeek[]): number | null {
  const checked = weeks.reduce((n, w) => n + w.checked, 0);
  const passed = weeks.reduce((n, w) => n + w.passed, 0);
  return checked ? Math.round((passed / checked) * 100) : null;
}

/** A dimension's average over some weeks, each week weighed by its checks. */
function average(weeks: SpotCheckWeek[], dimension: string): number | null {
  let total = 0;
  let count = 0;
  for (const w of weeks) {
    const avg = w.averages[dimension];
    if (avg === undefined || !w.checked) continue;
    total += avg * w.checked;
    count += w.checked;
  }
  return count ? Math.round((total / count) * 10) / 10 : null;
}

function change(now: number | null, before: number | null, unit: string): string {
  if (now === null || before === null) return "Nothing to compare with yet.";
  const d = Math.round((now - before) * 10) / 10;
  if (d === 0) return `The same as the ${SPAN} weeks before.`;
  return `${d > 0 ? "Up" : "Down"} ${Math.abs(d)}${unit} on the ${SPAN} weeks before.`;
}

/** Spot checks: a sample of live answers graded by the judge
 *  (services/spot_checks.py), week by week. Scores only, never a question,
 *  an answer or the judge's reasons: the privacy notice promises builders
 *  see only what people send. Admins also get the monthly limit and the
 *  failing answers, to open with a recorded reason. */
export function SpotChecks({
  assistantId,
  onOpen,
}: {
  assistantId: string;
  onOpen: (conversationId: string) => void;
}) {
  const [trend, setTrend] = useState<SpotCheckTrend | null>(null);
  const [failing, setFailing] = useState<FailingCheck[]>([]);
  const [error, setError] = useState<string | null>(null);
  const id = useId();

  useEffect(() => {
    spotChecks
      .trend(assistantId)
      .then((t) => {
        setTrend(t);
        // Only admins get the limit, and only they may list the failures.
        if (t.monthly_usd != null) {
          spotChecks
            .failing(assistantId)
            .then(setFailing)
            .catch(() => setFailing([]));
        }
      })
      .catch((err) =>
        setError(err instanceof ApiError ? err.message : "Couldn't load the spot checks."),
      );
  }, [assistantId]);

  if (error) return <Alert>{error}</Alert>;
  if (!trend) return null;
  const weeks = trend.weeks;
  const recent = weeks.slice(-SPAN);
  const before = weeks.slice(-2 * SPAN, -SPAN);
  const any = weeks.some((w) => w.checked > 0 || w.not_graded > 0);
  const shareNow = passShare(recent);

  return (
    <section aria-labelledby={`${id}-heading`} className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h3 id={`${id}-heading`} className="text-h4 font-semibold">
          Spot checks
        </h3>
        <p className="text-small text-muted-foreground max-w-[65ch]">
          {trend.percent > 0
            ? `The judge grades ${trend.percent}% of answers in Chat on the same four questions as an eval, without a reference answer. An answer passes when every score is ${trend.pass_score} or more. You see the scores, never what was asked.`
            : "Off. The owner can turn them on in Settings, to have the judge grade a share of answers in Chat."}
        </p>
        {trend.monthly_usd != null && (
          <p className="text-small text-muted-foreground">
            {formatUsd(trend.spent_usd ?? 0)} spent of {formatUsd(trend.monthly_usd)} this month,
            across the organisation.
          </p>
        )}
      </div>
      {any && (
        <>
          <dl className="grid grid-cols-1 gap-x-6 sm:grid-cols-2">
            <div className="border-border flex flex-col gap-0.5 border-b py-3 pr-4">
              <dt className="text-label text-muted-foreground">Passed, last {SPAN} weeks</dt>
              <dd className="num text-h2 font-semibold">
                {shareNow === null ? "–" : `${shareNow}%`}
              </dd>
              <dd className="text-small text-muted-foreground">
                {change(shareNow, passShare(before), " points")}
              </dd>
            </div>
            <div className="border-border flex flex-col gap-0.5 border-b py-3 pr-4">
              <dt className="text-label text-muted-foreground">Checked, last {SPAN} weeks</dt>
              <dd className="num text-h2 font-semibold">
                {recent.reduce((n, w) => n + w.checked, 0)}
              </dd>
              <dd className="text-small text-muted-foreground">
                {recent.reduce((n, w) => n + w.not_graded, 0) || "None"} the judge couldn&apos;t
                grade.
              </dd>
            </div>
          </dl>
          <WeeklyChart weeks={weeks} />
          <table className="text-body w-full max-w-140 border-collapse text-left">
            <caption className="text-small text-muted-foreground mb-1 text-left">
              Average score out of 5, last {SPAN} weeks
            </caption>
            <thead>
              <tr className="border-border border-b">
                <th className="py-1.5 pr-4 font-semibold">Question</th>
                <th className="py-1.5 pr-4 font-semibold">Average</th>
                <th className="py-1.5 pr-4 font-semibold">{SPAN} weeks before</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(DIMENSIONS).map(([key, label]) => {
                const now = average(recent, key);
                const was = average(before, key);
                return (
                  <tr key={key} className="border-border border-b">
                    <td className="py-1.5 pr-4">{label}</td>
                    <td className="num py-1.5 pr-4">{now ?? "–"}</td>
                    <td className="num py-1.5 pr-4">{was ?? "–"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {trend.versions.length > 1 && (
            <table className="text-body w-full max-w-120 border-collapse text-left">
              <caption className="text-small text-muted-foreground mb-1 text-left">
                By version, last 12 weeks
              </caption>
              <thead>
                <tr className="border-border border-b">
                  <th className="py-1.5 pr-4 font-semibold">Version</th>
                  <th className="py-1.5 pr-4 font-semibold">Checked</th>
                  <th className="py-1.5 pr-4 font-semibold">Passed</th>
                </tr>
              </thead>
              <tbody>
                {trend.versions.map((v) => (
                  <tr key={v.version_number ?? "none"} className="border-border border-b">
                    <td className="num py-1.5 pr-4">{v.version_number ?? "–"}</td>
                    <td className="num py-1.5 pr-4">{v.checked}</td>
                    <td className="num py-1.5 pr-4">
                      {v.checked ? `${Math.round((v.passed / v.checked) * 100)}%` : "–"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {trend.failing_sources.length > 0 && (
            <div className="flex flex-col gap-1">
              <p className="font-medium">What failing answers cited most</p>
              <ul className="text-body flex list-disc flex-col gap-0.5 pl-5">
                {trend.failing_sources.map((s) => (
                  <li key={s.data_source_id}>
                    {s.name}:{" "}
                    <span className="num">
                      {s.answers} {s.answers === 1 ? "answer" : "answers"}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="text-small text-muted-foreground">
                A source cited by answers that failed may be out of date, or say two things.
              </p>
            </div>
          )}
        </>
      )}
      {trend.percent > 0 && !any && (
        <p className="text-muted-foreground">
          No answers checked yet. The first are graded within a quarter of an hour of being given.
        </p>
      )}
      {failing.length > 0 && (
        <details>
          <summary className="cursor-pointer text-sm">
            Answers that failed ({failing.length}), for admins
          </summary>
          <ul className="mt-2 flex flex-col gap-2">
            {failing.map((f) => (
              <li
                key={f.id}
                className="border-border flex flex-wrap items-center justify-between gap-2 border-b pb-2"
              >
                <span className="text-small">
                  {f.version_number ? `Version ${f.version_number}, ` : ""}
                  {formatRelative(f.answered_at)}:{" "}
                  {Object.entries(f.scores)
                    .filter(([, n]) => n < trend.pass_score)
                    .map(([k, n]) => `${DIMENSIONS[k] ?? k} ${n}`)
                    .join(", ")}
                </span>
                <Button variant="ghost" size="sm" onClick={() => onOpen(f.conversation_id)}>
                  Open the conversation
                </Button>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}

/** Checked answers per week as muted bars, the passed part of each in ink,
 *  as the Analytics tab draws conversations. The numbers are also in a
 *  table for screen readers, and each week says its own on hover. */
function WeeklyChart({ weeks }: { weeks: SpotCheckWeek[] }) {
  const max = Math.max(1, ...weeks.map((w) => w.checked));
  const slot = 24;
  const bar = 16;
  const height = 96;
  const width = weeks.length * slot;
  const y = (n: number) => (n / max) * height;
  const first = weeks[0]?.week_start;
  const last = weeks[weeks.length - 1]?.week_start;
  return (
    <figure className="flex flex-col gap-2">
      <figcaption className="text-small text-muted-foreground flex flex-wrap items-center gap-4">
        <span>Each week, from Monday (UTC)</span>
        <span className="flex items-center gap-1.5">
          <span aria-hidden className="bg-muted-foreground/35 inline-block size-2.5 rounded-sm" />
          Checked
        </span>
        <span className="flex items-center gap-1.5">
          <span aria-hidden className="bg-primary inline-block size-2.5 rounded-sm" />
          Passed
        </span>
      </figcaption>
      <div className="flex gap-2">
        <div
          aria-hidden
          className="text-small text-muted-foreground num flex h-24 flex-col justify-between text-right"
        >
          <span>{max}</span>
          <span>0</span>
        </div>
        <svg
          aria-hidden
          viewBox={`0 0 ${width} ${height}`}
          preserveAspectRatio="none"
          className="border-border h-24 min-w-0 flex-1 border-b"
        >
          {weeks.map((w, i) => {
            const x = i * slot + (slot - bar) / 2;
            return (
              <g key={w.week_start}>
                <title>{`Week of ${formatDate(w.week_start)}: ${w.checked} checked, ${w.passed} passed`}</title>
                <rect
                  x={i * slot}
                  y={0}
                  width={slot}
                  height={height}
                  className="fill-transparent"
                />
                {w.checked > 0 && (
                  <rect
                    x={x}
                    y={height - y(w.checked)}
                    width={bar}
                    height={y(w.checked)}
                    className="fill-muted-foreground/35"
                  />
                )}
                {w.passed > 0 && (
                  <rect
                    x={x}
                    y={height - y(w.passed)}
                    width={bar}
                    height={y(w.passed)}
                    className="fill-primary"
                  />
                )}
              </g>
            );
          })}
        </svg>
      </div>
      {first && last && (
        <div className="text-small text-muted-foreground flex justify-between pl-6">
          <span>{formatDate(first)}</span>
          <span>{formatDate(last)}</span>
        </div>
      )}
      <table className="sr-only">
        <caption>Answers checked and passed each week</caption>
        <thead>
          <tr>
            <th scope="col">Week of</th>
            <th scope="col">Checked</th>
            <th scope="col">Passed</th>
          </tr>
        </thead>
        <tbody>
          {weeks.map((w) => (
            <tr key={w.week_start}>
              <td>{formatDate(w.week_start)}</td>
              <td>{w.checked}</td>
              <td>{w.passed}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </figure>
  );
}
