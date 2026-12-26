"use client";

import { Plus } from "lucide-react";
import { useCallback, useEffect, useId, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { PageHeader } from "@/components/ui/page-header";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import {
  ApiError,
  chat,
  orgs,
  schedules,
  type ChatAssistant,
  type Group,
  type Schedule,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatDateTime } from "@/lib/format";
import { isEmployee } from "@/lib/roles";
import { WEEKDAYS, browserZone, describeTiming, lastRunWords, type Cadence } from "@/lib/schedules";

function failed(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** Scheduled questions (services/schedules.py): an assistant asked
 *  something on a timetable. Each run asks as each recipient, in a new
 *  conversation of theirs in Chat, and emails them that it's ready. */
export default function ScheduledPage() {
  const [rows, setRows] = useState<Schedule[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [making, setMaking] = useState(false);

  const load = useCallback(async () => {
    try {
      setRows(await schedules.mine());
      setError(null);
    } catch (err) {
      setRows([]);
      setError(failed(err, "Couldn't load your schedules. Check your connection, then reload."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 p-4 sm:p-6">
      <PageHeader
        title="Scheduled"
        description="Ask an assistant something on a timetable. Each answer arrives in Chat as a new conversation you can reply to, and you get an email saying it's ready."
        actions={
          !making && (
            <Button onClick={() => setMaking(true)}>
              <Plus aria-hidden className="size-4" />
              New schedule
            </Button>
          )
        }
      />
      {making && (
        <ScheduleForm
          onCancel={() => setMaking(false)}
          onDone={async () => {
            setMaking(false);
            await load();
          }}
        />
      )}
      {error && <Alert>{error}</Alert>}
      {rows === null && !error && <Loading what="your schedules" rows={2} />}
      {rows?.length === 0 && !error && !making && (
        <EmptyState
          title="Nothing scheduled"
          description="For example: every weekday at 9:00, ask the IT helpdesk which tickets have been open for more than three days."
        />
      )}
      {rows && rows.length > 0 && (
        <ul className="flex flex-col gap-4">
          {rows.map((row) => (
            <ScheduleRow key={row.id} row={row} onChanged={load} />
          ))}
        </ul>
      )}
    </div>
  );
}

function ScheduleRow({ row, onChanged }: { row: Schedule; onChanged: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirm = useConfirm();
  const toast = useToast();
  const status = lastRunWords(row.last_status);

  const act = async (fn: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (done) toast(done, "success");
      await onChanged();
    } catch (err) {
      setError(failed(err, "That didn't work. Try again."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="border-border flex flex-col gap-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex min-w-0 flex-col gap-1">
          <p className="font-medium break-words">{row.name}</p>
          <p className="text-small text-muted-foreground">
            {row.assistant_name}, {describeTiming(row)}.{" "}
            {row.audience === "group"
              ? `For each member of ${row.group_name ?? "a deleted group"}.`
              : "For you."}
          </p>
        </div>
        {row.can_edit && (
          <div className="flex items-center gap-2">
            <span className="text-small text-muted-foreground" id={`on-${row.id}`}>
              {row.enabled ? "On" : "Paused"}
            </span>
            <Switch
              checked={row.enabled}
              disabled={busy}
              aria-labelledby={`on-${row.id}`}
              aria-label={row.enabled ? `Pause ${row.name}` : `Resume ${row.name}`}
              onCheckedChange={(v) =>
                void act(() => schedules.update(row.id, { enabled: v }), v ? "Resumed" : "Paused")
              }
            />
          </div>
        )}
      </div>
      <p className="text-body break-words whitespace-pre-wrap">{row.prompt}</p>
      <div className="text-small text-muted-foreground flex flex-wrap gap-x-4 gap-y-1">
        {row.enabled && row.next_run_at && <span>Next: {formatDateTime(row.next_run_at)}</span>}
        {row.last_run_at && (
          <span className="flex items-center gap-1.5">
            Last: {formatDateTime(row.last_run_at)}
            {status && (
              <Badge variant={row.last_status === "delivered" ? "muted" : "warning"}>
                {status}
              </Badge>
            )}
          </span>
        )}
      </div>
      {row.last_note && <p className="text-small text-muted-foreground">{row.last_note}</p>}
      {error && <Alert>{error}</Alert>}
      {row.can_edit && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() =>
              void act(
                () => schedules.runNow(row.id),
                "Running now. The answer arrives in Chat in a minute or two.",
              )
            }
          >
            Run now
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={async () => {
              const sure = await confirm({
                title: `Delete "${row.name}"?`,
                description: "It stops running. The conversations it started stay in Chat.",
                confirmLabel: "Delete schedule",
                destructive: true,
              });
              if (sure) await act(() => schedules.remove(row.id), "Schedule deleted");
            }}
          >
            Delete
          </Button>
        </div>
      )}
    </li>
  );
}

function ScheduleForm({ onCancel, onDone }: { onCancel: () => void; onDone: () => Promise<void> }) {
  const id = useId();
  const { activeOrgId, activeRole } = useAuth();
  const toast = useToast();
  const [assistants, setAssistants] = useState<ChatAssistant[] | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [assistantId, setAssistantId] = useState("");
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState("");
  const [cadence, setCadence] = useState<Cadence>("weekdays");
  const [weekday, setWeekday] = useState(0);
  const [at, setAt] = useState("09:00");
  const [zone, setZone] = useState(browserZone);
  const [audience, setAudience] = useState<"me" | "group">("me");
  const [groupId, setGroupId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // An Employee schedules for themselves; a group's is for the assistant's
  // builders and admins (the server checks which assistant is theirs).
  const mayGroup = !isEmployee(activeRole);

  useEffect(() => {
    chat
      .assistants()
      .then((list) => {
        setAssistants(list);
        if (list[0]) setAssistantId(list[0].id);
      })
      .catch(() => setAssistants([]));
    if (activeOrgId && mayGroup) {
      orgs
        .groups(activeOrgId)
        .then((g) => {
          setGroups(g);
          if (g[0]) setGroupId(g[0].id);
        })
        .catch(() => setGroups([]));
    }
  }, [activeOrgId, mayGroup]);

  const ready =
    assistantId &&
    name.trim() &&
    prompt.trim() &&
    at &&
    zone.trim() &&
    (audience === "me" || groupId);

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await schedules.create(assistantId, {
        name: name.trim(),
        prompt: prompt.trim(),
        cadence,
        weekday: cadence === "weekly" ? weekday : null,
        at,
        timezone: zone.trim(),
        audience,
        group_id: audience === "group" ? groupId : null,
      });
      toast("Scheduled", "success");
      await onDone();
    } catch (err) {
      setError(failed(err, "Couldn't save the schedule. Try again."));
    } finally {
      setBusy(false);
    }
  };

  if (assistants === null) return <Loading what="your assistants" rows={1} />;
  if (assistants.length === 0) {
    return (
      <Alert>
        No assistant answers in Chat for you yet. Once one does, you can schedule questions to it.
      </Alert>
    );
  }

  return (
    <form
      className="border-border flex flex-col gap-4 rounded-lg border p-4"
      aria-label="New schedule"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready) void save();
      }}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-assistant`}>Assistant</Label>
          <Select
            id={`${id}-assistant`}
            value={assistantId}
            onChange={(e) => setAssistantId(e.target.value)}
          >
            {assistants.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
          </Select>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-name`}>Name</Label>
          <Input
            id={`${id}-name`}
            value={name}
            maxLength={120}
            placeholder="Morning tickets"
            onChange={(e) => setName(e.target.value)}
          />
        </div>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-prompt`}>What to ask</Label>
        <Textarea
          id={`${id}-prompt`}
          rows={3}
          value={prompt}
          maxLength={4000}
          placeholder="Which tickets have been open for more than three days?"
          onChange={(e) => setPrompt(e.target.value)}
        />
      </div>
      <div className="flex flex-wrap gap-4">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-cadence`}>How often</Label>
          <Select
            id={`${id}-cadence`}
            value={cadence}
            onChange={(e) => setCadence(e.target.value as Cadence)}
          >
            <option value="daily">Every day</option>
            <option value="weekdays">Every weekday</option>
            <option value="weekly">Every week</option>
          </Select>
        </div>
        {cadence === "weekly" && (
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-day`}>On</Label>
            <Select
              id={`${id}-day`}
              value={weekday}
              onChange={(e) => setWeekday(Number(e.target.value))}
            >
              {WEEKDAYS.map((d, i) => (
                <option key={d} value={i}>
                  {d}
                </option>
              ))}
            </Select>
          </div>
        )}
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-at`}>At</Label>
          <Input
            id={`${id}-at`}
            type="time"
            className="w-32"
            value={at}
            onChange={(e) => setAt(e.target.value)}
          />
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor={`${id}-zone`}>Time zone</Label>
          <Input
            id={`${id}-zone`}
            className="w-48"
            value={zone}
            placeholder="Asia/Kolkata"
            onChange={(e) => setZone(e.target.value)}
          />
        </div>
      </div>
      {mayGroup && (
        <fieldset className="flex flex-col gap-2">
          <legend className="mb-1">Who gets it</legend>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name={`${id}-audience`}
              checked={audience === "me"}
              onChange={() => setAudience("me")}
            />
            Just me
          </label>
          <label className="flex items-center gap-2">
            <input
              type="radio"
              name={`${id}-audience`}
              checked={audience === "group"}
              disabled={groups.length === 0}
              onChange={() => setAudience("group")}
            />
            Each member of a group
          </label>
          {audience === "group" && (
            <div className="flex flex-col gap-1.5 pl-6">
              <Label htmlFor={`${id}-group`}>Group</Label>
              <Select
                id={`${id}-group`}
                value={groupId}
                onChange={(e) => setGroupId(e.target.value)}
              >
                {groups.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.name}
                  </option>
                ))}
              </Select>
              <p className="text-small text-muted-foreground max-w-[60ch]">
                Each member gets their own answer, asked as them, so each run is one answer per
                person, paid for. Only the assistant&apos;s builders and admins can schedule for a
                group, of up to 50 people.
              </p>
            </div>
          )}
        </fieldset>
      )}
      {error && <Alert>{error}</Alert>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={busy || !ready}>
          {busy ? "Saving…" : "Schedule it"}
        </Button>
        <Button type="button" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
