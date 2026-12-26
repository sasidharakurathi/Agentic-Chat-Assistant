"use client";

import { useCallback, useEffect, useId, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { usePrompt } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { PageHeader } from "@/components/ui/page-header";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import { ApiError, knowledgeRequests, type KnowledgeRequest } from "@/lib/api";
import { formatRelative } from "@/lib/format";

function failed(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** Questions an assistant couldn't answer, put to you or to a group you are
 *  in (services/knowledge_requests.py). Your answer becomes a source you
 *  own on that assistant, and reaches Chat with its next approved version. */
export default function QuestionsPage() {
  const [rows, setRows] = useState<KnowledgeRequest[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setRows(await knowledgeRequests.mine());
      setError(null);
    } catch (err) {
      setRows([]);
      setError(failed(err, "Couldn't load your questions. Check your connection, then reload."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-6 p-4 sm:p-6">
      <PageHeader
        title="Questions for you"
        description="Questions an assistant couldn't answer, which someone thinks you can. Your answer becomes part of what it knows, once a new version is approved."
      />
      {error && <Alert>{error}</Alert>}
      {rows === null && !error && <Loading what="your questions" rows={2} />}
      {rows?.length === 0 && !error && (
        <EmptyState
          title="Nothing waiting for you"
          description="When a builder puts a question to you, or to a group you are in, it shows here and you get an email."
        />
      )}
      {rows && rows.length > 0 && (
        <ul className="flex flex-col gap-4">
          {rows.map((row) => (
            <Question key={row.id} row={row} onDone={load} />
          ))}
        </ul>
      )}
    </div>
  );
}

function Question({ row, onDone }: { row: KnowledgeRequest; onDone: () => Promise<void> }) {
  const id = useId();
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const askReason = usePrompt();
  const toast = useToast();

  const answer = async () => {
    setBusy(true);
    setError(null);
    try {
      await knowledgeRequests.answer(row.id, text);
      toast(`Your answer is now a source on ${row.assistant_name}`, "success");
      await onDone();
    } catch (err) {
      setError(failed(err, "Couldn't save your answer. Try again."));
    } finally {
      setBusy(false);
    }
  };

  const decline = async () => {
    const reason = (
      await askReason({
        title: "Not yours to answer?",
        label: "Why, or who can answer it",
        confirmLabel: "Decline",
      })
    )?.trim();
    if (!reason) return;
    setBusy(true);
    try {
      await knowledgeRequests.decline(row.id, reason);
      toast("Declined", "success");
      await onDone();
    } catch (err) {
      setError(failed(err, "Couldn't decline it. Try again."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <li className="border-border flex flex-col gap-3 rounded-lg border p-4">
      <div className="flex flex-col gap-1">
        <p className="text-small text-muted-foreground">
          For {row.assistant_name}
          {row.asked_kind === "group" && row.asked_name ? `, asked of ${row.asked_name}` : ""}
          {row.asked_by_name ? `, from ${row.asked_by_name}` : ""}, {formatRelative(row.created_at)}
        </p>
        <p className="font-medium break-words whitespace-pre-wrap">{row.question}</p>
        {row.note && (
          <p className="text-small text-muted-foreground break-words whitespace-pre-wrap">
            {row.note}
          </p>
        )}
      </div>
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void answer();
        }}
      >
        <Label htmlFor={`${id}-answer`}>Your answer</Label>
        <Textarea
          id={`${id}-answer`}
          rows={4}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Write it as you'd want the assistant to tell someone."
        />
        <p className="text-small text-muted-foreground">
          It becomes a source you own on {row.assistant_name}, reviewed every six months.
        </p>
        {error && <Alert>{error}</Alert>}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" size="sm" disabled={busy || !text.trim()}>
            {busy ? "Saving…" : "Add my answer"}
          </Button>
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={() => void decline()}
          >
            Not mine to answer
          </Button>
        </div>
      </form>
    </li>
  );
}
