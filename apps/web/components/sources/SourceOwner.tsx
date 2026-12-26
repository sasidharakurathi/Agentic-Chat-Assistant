"use client";

import { useId, useState } from "react";

import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Lamp } from "@/components/ui/lamp";
import { Select } from "@/components/ui/select";
import type { DataSource, Group, Member } from "@/lib/api";
import { formatDate } from "@/lib/format";

/** How often a source can be reviewed, in days. */
export const REVIEW_EVERY = [
  [30, "Every month"],
  [91, "Every 3 months"],
  [182, "Every 6 months"],
  [365, "Every year"],
] as const;

function every(days: number | null | undefined): string {
  const named = REVIEW_EVERY.find(([d]) => d === days);
  if (named) return named[1].toLowerCase();
  return days === 1 ? "every day" : `every ${days} days`;
}

/** Who owns a source and when it was last checked, in one line; with
 *  "Change" for its editors and "Mark reviewed" for whoever may review it. */
/** What the owner line and editor read: a source's, or a library item's. */
export type StewardedRow = Pick<
  DataSource,
  "owner" | "reviewed_at" | "review_every_days" | "review_overdue" | "review_due"
> & { reviewed_by_name?: string | null };

export function StewardshipLine({
  row,
  canEdit,
  busy,
  onChange,
  onReviewed,
}: {
  row: StewardedRow;
  canEdit: boolean;
  busy: boolean;
  onChange: () => void;
  onReviewed: () => void;
}) {
  const owner = row.owner ? `Owned by ${row.owner.name}` : "No owner";
  const reviewed = row.reviewed_at
    ? `reviewed ${formatDate(row.reviewed_at)}${row.reviewed_by_name ? ` by ${row.reviewed_by_name}` : ""}`
    : null;
  const schedule = row.review_every_days
    ? row.review_overdue && row.review_due
      ? `review was due ${formatDate(row.review_due)}`
      : row.review_due
        ? `next review ${formatDate(row.review_due)}, ${every(row.review_every_days)}`
        : null
    : "no review schedule";
  return (
    <div className="text-small text-muted-foreground flex flex-wrap items-center gap-x-1.5">
      {row.review_overdue && <Lamp tone="warning" label="Review overdue" />}
      <span className={row.review_overdue ? "text-foreground" : undefined}>
        {[owner, reviewed, schedule].filter(Boolean).join(", ")}.
      </span>
      {canEdit && (
        <button
          type="button"
          className="text-foreground underline underline-offset-2"
          onClick={onChange}
        >
          Change
        </button>
      )}
      {(row.review_every_days || row.reviewed_at) && (
        <button
          type="button"
          className="text-foreground underline underline-offset-2 disabled:opacity-50"
          disabled={busy}
          onClick={onReviewed}
        >
          Mark reviewed
        </button>
      )}
    </div>
  );
}

/** Pick a source's owner (a member or a group) and how often it is
 *  reviewed. */
export function StewardshipEditor({
  row,
  members,
  groups,
  busy,
  onSave,
  onCancel,
}: {
  row: StewardedRow;
  members: Member[];
  groups: Group[];
  busy: boolean;
  onSave: (body: {
    owner_user_id: string | null;
    owner_group_id: string | null;
    review_every_days: number | null;
  }) => void;
  onCancel: () => void;
}) {
  const id = useId();
  const current = row.owner ? `${row.owner.kind}:${row.owner.id}` : "";
  const [owner, setOwner] = useState(current);
  const [days, setDays] = useState(row.review_every_days ? String(row.review_every_days) : "");
  const active = members.filter((m) => m.is_active !== false);
  const known = REVIEW_EVERY.some(([d]) => String(d) === days);
  return (
    <form
      className="border-border flex flex-col gap-3 rounded-lg border p-3"
      onSubmit={(e) => {
        e.preventDefault();
        const [kind, ownerId] = owner.split(":");
        onSave({
          owner_user_id: kind === "user" ? ownerId : null,
          owner_group_id: kind === "group" ? ownerId : null,
          review_every_days: days ? Number(days) : null,
        });
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-owner`}>Owner</Label>
        <Select id={`${id}-owner`} value={owner} onChange={(e) => setOwner(e.target.value)}>
          <option value="">No owner</option>
          {groups.length > 0 && (
            <optgroup label="Groups">
              {groups.map((g) => (
                <option key={g.id} value={`group:${g.id}`}>
                  {g.name}
                </option>
              ))}
            </optgroup>
          )}
          <optgroup label="People">
            {active.map((m) => (
              <option key={m.user_id} value={`user:${m.user_id}`}>
                {m.name || m.email}
              </option>
            ))}
          </optgroup>
        </Select>
        <p className="text-small text-muted-foreground">
          Answers that cite it say who owns it, and the owner is emailed when a review is due.
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-every`}>Review</Label>
        <Select id={`${id}-every`} value={days} onChange={(e) => setDays(e.target.value)}>
          <option value="">Never</option>
          {REVIEW_EVERY.map(([d, label]) => (
            <option key={d} value={String(d)}>
              {label}
            </option>
          ))}
          {days && !known && <option value={days}>Every {days} days</option>}
        </Select>
        <p className="text-small text-muted-foreground">
          Counted from the last review, or from the last index if it was never reviewed. Overdue
          sources show an ochre lamp.
        </p>
      </div>
      <div className="flex gap-2">
        <Button type="submit" size="sm" disabled={busy}>
          Save owner and review
        </Button>
        <Button type="button" size="sm" variant="outline" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
