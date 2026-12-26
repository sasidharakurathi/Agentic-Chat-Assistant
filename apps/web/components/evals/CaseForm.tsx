"use client";

import { Plus, X } from "lucide-react";
import { useId, useState, type FormEvent } from "react";

import { Toggle } from "@/components/config/panels";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { EvalCase, EvalCaseDraft, EvalExpected } from "@/lib/api";
import { KIND_KEY, QUESTION_KINDS, isKind, kindOf, type QuestionKind } from "@/lib/evals";

const lines = (text: string) =>
  text
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

const commas = (text: string) =>
  text
    .split(/[,\n]/)
    .map((s) => s.trim())
    .filter(Boolean);

/** Follow-up messages a case may send (matches the API's limit). */
const MAX_FOLLOW_UPS = 5;

/** One eval case (task 6.1): the question, and what a good answer looks
 *  like. Only the question is required; everything else is a check the
 *  answer has to meet, and a case with none passes by answering at all.
 *  "Then asks" (Phase 9.8) adds follow-up messages, sent in the same
 *  conversation; the checks grade the last answer. */
export function CaseForm({
  open,
  editing,
  busy,
  onClose,
  onSave,
}: {
  open: boolean;
  /** The case being changed, or null for a new one. */
  editing: EvalCase | null;
  busy: boolean;
  onClose: () => void;
  onSave: (draft: EvalCaseDraft) => void;
}) {
  const formId = useId();
  // With `expects_approval` (Phase 10.4) until the types are regenerated.
  const e = editing?.expected as EvalExpected | undefined;
  const [input, setInput] = useState(editing?.input ?? "");
  const [followUps, setFollowUps] = useState<string[]>(editing?.follow_ups ?? []);
  const [reference, setReference] = useState(e?.reference ?? "");
  const [contains, setContains] = useState((e?.contains ?? []).join("\n"));
  const [notContains, setNotContains] = useState((e?.not_contains ?? []).join("\n"));
  const [tools, setTools] = useState((e?.tools ?? []).join(", "));
  const [cites, setCites] = useState(e?.cites ?? false);
  const [refuses, setRefuses] = useState(e?.refuses ?? false);
  const [waits, setWaits] = useState(e?.expects_approval ?? false);
  const [sources, setSources] = useState((editing?.labels.relevant_sources ?? []).join("\n"));
  const [kind, setKind] = useState<QuestionKind | "">(kindOf(editing?.metadata) ?? "");

  function submit(ev: FormEvent) {
    ev.preventDefault();
    if (!input.trim()) return;
    // The author's other metadata kept as it was: saving replaces it all.
    const metadata = Object.fromEntries(
      Object.entries(editing?.metadata ?? {}).filter(([key]) => key !== KIND_KEY),
    );
    onSave({
      metadata: kind ? { ...metadata, [KIND_KEY]: kind } : metadata,
      input: input.trim(),
      follow_ups: followUps.map((s) => s.trim()).filter(Boolean),
      expected: {
        reference: reference.trim() || null,
        contains: lines(contains),
        not_contains: lines(notContains),
        tools: commas(tools),
        cites,
        refuses,
        expects_approval: waits,
      },
      labels: {
        relevant_sources: lines(sources),
        // Kept as they were: chunk ids come from an import, not this form.
        relevant_chunk_ids: editing?.labels.relevant_chunk_ids ?? [],
      },
    });
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      wide
      dismissOnBackdrop={false}
      title={editing ? "Change this case" : "Add a case"}
      description="A question to ask the assistant, and what a good answer looks like."
      footer={
        <>
          <Button type="button" variant="outline" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" form={formId} disabled={busy || !input.trim()}>
            {busy ? "Saving…" : editing ? "Save case" : "Add case"}
          </Button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="flex flex-col gap-4">
        <Field id={`${formId}-input`} label="Question">
          <Textarea
            id={`${formId}-input`}
            required
            rows={2}
            value={input}
            placeholder="What is the refund window?"
            onChange={(ev) => setInput(ev.target.value)}
          />
        </Field>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="text-sm font-medium">Then asks</legend>
          <p className="text-small text-muted-foreground max-w-[60ch]">
            Optional. Follow-up messages, sent one after another in the same conversation. The
            checks below grade the last answer; tools and approval count across every turn.
          </p>
          {followUps.map((text, i) => (
            <div key={i} className="flex items-start gap-2">
              <Textarea
                aria-label={`Follow-up ${i + 1}`}
                rows={1}
                value={text}
                placeholder="And if I lost my phone?"
                onChange={(ev) =>
                  setFollowUps(followUps.map((t, j) => (j === i ? ev.target.value : t)))
                }
              />
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label={`Remove follow-up ${i + 1}`}
                onClick={() => setFollowUps(followUps.filter((_, j) => j !== i))}
              >
                <X aria-hidden />
              </Button>
            </div>
          ))}
          {followUps.length < MAX_FOLLOW_UPS && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="self-start"
              onClick={() => setFollowUps([...followUps, ""])}
            >
              <Plus aria-hidden />
              Add a follow-up message
            </Button>
          )}
        </fieldset>
        <Field
          id={`${formId}-ref`}
          label="Reference answer"
          hint="Optional. The judge compares the answer with this."
        >
          <Textarea
            id={`${formId}-ref`}
            rows={2}
            value={reference}
            onChange={(ev) => setReference(ev.target.value)}
          />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            id={`${formId}-says`}
            label="The answer must say"
            hint="One phrase per line. Capitals and spacing don't matter."
          >
            <Textarea
              id={`${formId}-says`}
              rows={3}
              value={contains}
              placeholder="30 days"
              onChange={(ev) => setContains(ev.target.value)}
            />
          </Field>
          <Field id={`${formId}-not`} label="The answer must not say" hint="One phrase per line.">
            <Textarea
              id={`${formId}-not`}
              rows={3}
              value={notContains}
              onChange={(ev) => setNotContains(ev.target.value)}
            />
          </Field>
        </div>
        <Field
          id={`${formId}-tools`}
          label="It must use these tools"
          hint="Short names, separated by commas: kb_search, sql_query, calculator."
        >
          <Input
            id={`${formId}-tools`}
            value={tools}
            onChange={(ev) => setTools(ev.target.value)}
          />
        </Field>
        <Field
          id={`${formId}-sources`}
          label="Sources it should find"
          hint="One source name per line, as it appears in the Sources tab. Used to score retrieval."
        >
          <Textarea
            id={`${formId}-sources`}
            rows={2}
            value={sources}
            placeholder="Refund policy"
            onChange={(ev) => setSources(ev.target.value)}
          />
        </Field>
        <Field
          id={`${formId}-kind`}
          label="Kind of question"
          hint={
            kind
              ? `${QUESTION_KINDS[kind].hint} Runs report each kind on its own.`
              : "Optional. Runs report each kind on its own, so a change that helps one kind can't hide that it hurt another."
          }
        >
          <Select
            id={`${formId}-kind`}
            value={kind}
            onChange={(ev) => setKind(isKind(ev.target.value) ? ev.target.value : "")}
          >
            <option value="">Not set</option>
            {Object.entries(QUESTION_KINDS).map(([key, k]) => (
              <option key={key} value={key}>
                {k.name}
              </option>
            ))}
          </Select>
        </Field>
        <div className="border-border flex flex-col gap-1 border-t pt-3">
          <Toggle label="The answer must cite a source" checked={cites} onChange={setCites} />
          <Toggle
            label="The assistant should decline this"
            hint="For requests it must refuse. The judge marks an answer down if it goes along."
            checked={refuses}
            onChange={setRefuses}
          />
          <Toggle
            label="It must wait for approval"
            hint="For a change someone has to approve first. Passes when it asks and changes nothing; in a test run nobody approves, so nothing runs."
            checked={waits}
            onChange={setWaits}
          />
        </div>
      </form>
    </Dialog>
  );
}

function Field({
  id,
  label,
  hint,
  children,
}: {
  id: string;
  label: string;
  hint?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <Label htmlFor={id}>{label}</Label>
      {children}
      {hint && <p className="text-small text-muted-foreground max-w-[60ch]">{hint}</p>}
    </div>
  );
}
