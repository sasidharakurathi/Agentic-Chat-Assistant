"use client";

import { Plus, Trash2 } from "lucide-react";
import { useId, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { AssistantConfig } from "@/lib/api";

/** The API's limits (schemas/assistant_config.py). */
const NAME_MAX = 80;
const WHEN_MAX = 500;
const STEPS_MAX = 20_000;
export const PLAYBOOKS_MAX = 30;

export type Playbook = { name: string; when: string; steps: string };

const EMPTY: Playbook = { name: "", when: "", steps: "" };

/** Why a playbook can't be saved yet, or null. `taken`: the other names. */
export function playbookProblem(p: Playbook, taken: string[]): string | null {
  const name = p.name.trim().replace(/\s+/g, " ");
  if (!name) return "Give it a name.";
  if (taken.some((t) => t.trim().toLowerCase() === name.toLowerCase())) {
    return "Another playbook has this name.";
  }
  if (!p.when.trim()) return "Say when the assistant should use it.";
  if (!p.steps.trim()) return "Write its steps.";
  return null;
}

/** Playbooks: procedures the assistant follows when a request matches one
 *  (agent/caps_playbooks.py). Only each name and "when to use it" are in
 *  the instructions; the steps are read when needed. They are part of the
 *  version, so an admin approves them with it. */
export function PlaybooksPanel({
  config,
  onChange,
}: {
  config: AssistantConfig;
  onChange: (next: AssistantConfig) => void;
}) {
  const playbooks = ((config as { playbooks?: Playbook[] }).playbooks ?? []) as Playbook[];
  const [editing, setEditing] = useState<{ index: number | null; draft: Playbook } | null>(null);
  const save = (next: Playbook[]) =>
    onChange({ ...config, playbooks: next } as unknown as AssistantConfig);

  return (
    <section className="flex flex-col gap-3" aria-label="Playbooks">
      <p className="text-small text-muted-foreground max-w-[60ch]">
        Step-by-step procedures your team follows, like resetting a laptop or approving a large
        refund. The assistant reads one when a request matches it and follows its steps. They reach
        Chat with the next approved version.
      </p>
      {playbooks.length > 0 && (
        <ul className="border-border border-t">
          {playbooks.map((p, i) => (
            <li key={p.name} className="border-border flex items-center gap-2 border-b py-2">
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium" title={p.name}>
                  {p.name}
                </p>
                <p className="text-small text-muted-foreground truncate" title={p.when}>
                  {p.when}
                </p>
              </div>
              <Button size="sm" variant="ghost" onClick={() => setEditing({ index: i, draft: p })}>
                Edit
              </Button>
              <Button
                size="sm"
                variant="ghost"
                aria-label={`Remove ${p.name}`}
                onClick={() => save(playbooks.filter((_, j) => j !== i))}
              >
                <Trash2 aria-hidden className="size-4" />
              </Button>
            </li>
          ))}
        </ul>
      )}
      {editing ? (
        <PlaybookForm
          initial={editing.draft}
          taken={playbooks.filter((_, j) => j !== editing.index).map((p) => p.name)}
          onCancel={() => setEditing(null)}
          onSave={(saved) => {
            const next = [...playbooks];
            if (editing.index === null) next.push(saved);
            else next[editing.index] = saved;
            save(next);
            setEditing(null);
          }}
        />
      ) : playbooks.length >= PLAYBOOKS_MAX ? (
        <p className="text-small text-muted-foreground">
          An assistant can have up to {PLAYBOOKS_MAX} playbooks.
        </p>
      ) : (
        <Button
          size="sm"
          variant="outline"
          className="self-start"
          onClick={() => setEditing({ index: null, draft: { ...EMPTY } })}
        >
          <Plus aria-hidden className="size-4" />
          Add a playbook
        </Button>
      )}
    </section>
  );
}

function PlaybookForm({
  initial,
  taken,
  onCancel,
  onSave,
}: {
  initial: Playbook;
  taken: string[];
  onCancel: () => void;
  onSave: (playbook: Playbook) => void;
}) {
  const id = useId();
  const [draft, setDraft] = useState<Playbook>(initial);
  const [tried, setTried] = useState(false);
  const problem = playbookProblem(draft, taken);
  const set = (patch: Partial<Playbook>) => setDraft((d) => ({ ...d, ...patch }));

  return (
    <form
      className="border-border flex flex-col gap-3 rounded-md border p-3"
      aria-label={initial.name ? `Edit ${initial.name}` : "New playbook"}
      onSubmit={(e) => {
        e.preventDefault();
        setTried(true);
        if (problem) return;
        onSave({
          name: draft.name.trim().replace(/\s+/g, " "),
          when: draft.when.trim().replace(/\s+/g, " "),
          steps: draft.steps.trim(),
        });
      }}
    >
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-name`}>Name</Label>
        <Input
          id={`${id}-name`}
          value={draft.name}
          maxLength={NAME_MAX}
          placeholder="Reset a laptop"
          onChange={(e) => set({ name: e.target.value })}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-when`}>When to use it</Label>
        <Input
          id={`${id}-when`}
          value={draft.when}
          maxLength={WHEN_MAX}
          aria-describedby={`${id}-when-hint`}
          placeholder="Someone's laptop won't start, or is frozen."
          onChange={(e) => set({ when: e.target.value })}
        />
        <p id={`${id}-when-hint`} className="text-small text-muted-foreground">
          One sentence. The assistant decides from this whether the playbook applies.
        </p>
      </div>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-steps`}>Steps</Label>
        <Textarea
          id={`${id}-steps`}
          rows={8}
          value={draft.steps}
          maxLength={STEPS_MAX}
          placeholder={
            "1. Ask whether the charger light is on.\n2. Hold the power button for 15 seconds.\n3. If it still won't start, hand the conversation to IT."
          }
          onChange={(e) => set({ steps: e.target.value })}
        />
      </div>
      {tried && problem && <Alert>{problem}</Alert>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm">
          {initial.name ? "Save playbook" : "Add playbook"}
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}
