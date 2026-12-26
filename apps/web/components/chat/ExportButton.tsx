"use client";

import { Download } from "lucide-react";
import { useState } from "react";

import { Button } from "@/components/ui/button";
import { useToast } from "@/components/ui/toast";
import { ApiError, exportConversation } from "@/lib/api";

/** Download the conversation as the server writes it: its messages and
 *  their sources. The Export button and the /export command both use it. */
export async function saveConversation(conversationId: string): Promise<void> {
  const { blob, filename } = await exportConversation(conversationId, "md");
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** What to say when saving fails. */
export function saveFailure(err: unknown): string {
  return err instanceof ApiError
    ? err.message
    : "Couldn't save the conversation. Check your connection, then try again.";
}

/** Save the conversation as a Markdown file (Phase 10.5): its messages and
 *  their sources, as you see them here. Anyone who may read it may export
 *  it; an admin's export goes with the reason they gave for opening it. */
export function ExportButton({ conversationId }: { conversationId: string }) {
  const [busy, setBusy] = useState(false);
  const toast = useToast();

  const save = async () => {
    setBusy(true);
    try {
      await saveConversation(conversationId);
    } catch (err) {
      toast(saveFailure(err), "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Button variant="ghost" size="sm" disabled={busy} onClick={() => void save()}>
      <Download aria-hidden className="size-4" />
      <span className="sr-only sm:not-sr-only">{busy ? "Saving…" : "Export"}</span>
    </Button>
  );
}
