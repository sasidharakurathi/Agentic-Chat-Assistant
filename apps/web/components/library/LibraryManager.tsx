"use client";

import { Upload } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { accessLabel, SourceAccessEditor } from "@/components/sources/SourceAccess";
import { StewardshipEditor, StewardshipLine } from "@/components/sources/SourceOwner";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { Segmented } from "@/components/ui/segmented";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/components/ui/toast";
import {
  ApiError,
  collectAll,
  dataSources,
  library,
  orgs,
  type Group,
  type LibraryItem,
  type Member,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatBytes, formatRelative } from "@/lib/format";

const TYPE_LABEL: Record<LibraryItem["type"], string> = {
  file: "File",
  url: "Web page",
  text: "Pasted text",
  google_drive: "Google Drive",
};

type AddMode = "file" | "url" | "text" | "drive";

function failed(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** The organisation's knowledge library (services/library.py): documents
 *  kept once and used by many assistants. Each assistant that uses an
 *  item has a linked copy of it; changing the item here changes every copy,
 *  which reaches Chat with that assistant's next approved version. */
export function LibraryManager() {
  const { activeOrgId } = useAuth();
  const [rows, setRows] = useState<LibraryItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [groups, setGroups] = useState<Group[]>([]);
  const [members, setMembers] = useState<Member[]>([]);

  const load = useCallback(async () => {
    try {
      setRows(await library.list());
      setError(null);
    } catch (err) {
      setRows([]);
      setError(failed(err, "Couldn't load the library. Check your connection, then reload."));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!activeOrgId) return;
    orgs
      .groups(activeOrgId)
      .then(setGroups)
      .catch(() => setGroups([]));
    collectAll((c) => orgs.members(activeOrgId, c))
      .then(setMembers)
      .catch(() => setMembers([]));
  }, [activeOrgId]);

  return (
    <div className="flex flex-col gap-6">
      <AddToLibrary onAdded={load} />
      {error && <Alert>{error}</Alert>}
      {rows === null && !error && <Loading what="the library" rows={3} />}
      {rows?.length === 0 && !error && (
        <EmptyState
          title="The library is empty"
          description="Add a document every assistant should answer from the same way: the HR handbook, the holiday list. Then add it to each assistant from its Sources tab."
        />
      )}
      {rows && rows.length > 0 && (
        <ul className="border-border border-t">
          {rows.map((row) => (
            <LibraryRow key={row.id} row={row} groups={groups} members={members} onChanged={load} />
          ))}
        </ul>
      )}
    </div>
  );
}

function LibraryRow({
  row,
  groups,
  members,
  onChanged,
}: {
  row: LibraryItem;
  groups: Group[];
  members: Member[];
  onChanged: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState<"access" | "owner" | null>(null);
  const confirm = useConfirm();
  const toast = useToast();

  const act = async (fn: () => Promise<unknown>, done?: string) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      if (done) toast(done, "success");
      setEditing(null);
      await onChanged();
    } catch (err) {
      setError(failed(err, "That didn't work. Try again."));
    } finally {
      setBusy(false);
    }
  };

  const size = formatBytes(row.bytes);
  return (
    <li className="border-border flex flex-col gap-2 border-b py-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="min-w-0 font-medium break-words">{row.name}</p>
        <span className="text-small text-muted-foreground">
          {[TYPE_LABEL[row.type], size].filter(Boolean).join(", ")}
          {row.created_by_name ? `. Added by ${row.created_by_name}` : ""},{" "}
          {formatRelative(row.created_at)}
        </span>
      </div>
      {editing === "owner" ? (
        <StewardshipEditor
          row={row}
          members={members}
          groups={groups}
          busy={busy}
          onSave={(body) => void act(() => library.setStewardship(row.id, body), "Saved")}
          onCancel={() => setEditing(null)}
        />
      ) : (
        <StewardshipLine
          row={row}
          canEdit={row.can_edit}
          busy={busy}
          onChange={() => setEditing("owner")}
          onReviewed={() =>
            void act(() => library.markReviewed(row.id), "Marked reviewed everywhere")
          }
        />
      )}
      {editing === "access" ? (
        <SourceAccessEditor
          row={row}
          groups={groups}
          busy={busy}
          onSave={(access) => void act(() => library.setAccess(row.id, access), "Saved")}
          onCancel={() => setEditing(null)}
        />
      ) : (
        <p className="text-small text-muted-foreground">
          Who can read it: {accessLabel(row, groups)}.{" "}
          {row.can_edit && (
            <button
              type="button"
              className="text-foreground underline underline-offset-2"
              onClick={() => setEditing("access")}
            >
              Change
            </button>
          )}
        </p>
      )}
      <div className="text-small text-muted-foreground flex flex-wrap items-center gap-x-2 gap-y-1">
        {row.used_by.length === 0 ? (
          <span>Not used by any assistant yet: add it from an assistant&apos;s Sources tab.</span>
        ) : (
          <>
            <span>Used by</span>
            {row.used_by.map((u) => (
              <Badge
                key={u.data_source_id}
                variant={
                  u.status === "error" ? "destructive" : u.status === "ready" ? "muted" : "warning"
                }
                title={u.error ?? undefined}
              >
                {u.assistant_name}
                {u.status === "ready" ? "" : `: ${u.status === "error" ? "failed" : u.status}`}
              </Badge>
            ))}
          </>
        )}
      </div>
      {error && <Alert>{error}</Alert>}
      {row.can_edit && (
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            disabled={busy || row.used_by.length === 0}
            onClick={() =>
              void act(async () => {
                const { queued } = await library.reindex(row.id);
                toast(
                  `Reading it again in ${queued} assistant${queued === 1 ? "" : "s"}`,
                  "success",
                );
              })
            }
          >
            Reindex everywhere
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={async () => {
              const sure = await confirm({
                title: `Delete "${row.name}" from the library?`,
                description:
                  "It can only be deleted once no assistant uses it. Remove it from each assistant's Sources first.",
                confirmLabel: "Delete",
                destructive: true,
              });
              if (sure) await act(() => library.remove(row.id), "Deleted from the library");
            }}
          >
            Delete
          </Button>
        </div>
      )}
    </li>
  );
}

function AddToLibrary({ onAdded }: { onAdded: () => Promise<void> }) {
  const id = useId();
  const toast = useToast();
  const [mode, setMode] = useState<AddMode>("file");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [value, setValue] = useState("");
  const [drive, setDrive] = useState<{ enabled: boolean; account?: string | null } | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    dataSources
      .driveStatus()
      .then(setDrive)
      .catch(() => setDrive(null));
  }, []);

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    try {
      const done = await fn();
      toast(done, "success");
      setName("");
      setValue("");
      await onAdded();
    } catch (err) {
      setError(failed(err, "Couldn't add it. Try again."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section
      aria-labelledby={`${id}-add`}
      className="border-border bg-card flex flex-col gap-4 rounded-lg border p-4 sm:p-6"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id={`${id}-add`} className="text-h3 font-semibold">
          Add to the library
        </h3>
        <Segmented
          label="Kind of document"
          value={mode}
          onChange={(m) => {
            setMode(m);
            setError(null);
          }}
          options={[
            { value: "file", label: "File" },
            { value: "url", label: "Web page" },
            { value: "text", label: "Text" },
            ...(drive?.enabled ? [{ value: "drive" as const, label: "Google Drive" }] : []),
          ]}
        />
      </div>
      {mode === "file" && (
        <div className="flex flex-col items-start gap-2">
          <p className="text-small text-muted-foreground">
            PDF, Word (DOCX), Markdown, HTML or plain text, up to 50 MB.
          </p>
          <input
            ref={fileInput}
            type="file"
            accept=".pdf,.docx,.html,.htm,.md,.markdown,.txt,application/pdf,text/plain,text/markdown,text/html"
            className="hidden"
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void run(async () => (await library.upload(file), `Added ${file.name}`));
            }}
          />
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => fileInput.current?.click()}
          >
            <Upload aria-hidden className="size-4" />
            {busy ? "Uploading…" : "Choose a file"}
          </Button>
        </div>
      )}
      {mode !== "file" && (
        <form
          className="flex flex-col gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            const v = value.trim();
            if (!v) return;
            if (mode === "url") {
              void run(async () => (await library.addUrl(name.trim() || v, v), "Added"));
            } else if (mode === "text") {
              void run(
                async () => (await library.addText(name.trim() || "Pasted text", v), "Added"),
              );
            } else {
              void run(async () => {
                const added = await library.addDrive(v);
                const n = added.items.length;
                return n ? `Added ${n} file${n === 1 ? "" : "s"}` : "Nothing new to add";
              });
            }
          }}
        >
          {mode !== "drive" && (
            <div className="flex flex-col gap-1.5">
              <Label htmlFor={`${id}-name`}>{mode === "url" ? "Name (optional)" : "Name"}</Label>
              <Input
                id={`${id}-name`}
                value={name}
                maxLength={200}
                placeholder={mode === "url" ? "Defaults to the URL" : "Holiday list 2027"}
                onChange={(e) => setName(e.target.value)}
              />
            </div>
          )}
          <div className="flex flex-col gap-1.5">
            <Label htmlFor={`${id}-value`}>
              {mode === "url"
                ? "URL"
                : mode === "text"
                  ? "Content"
                  : "Link to a Drive file or folder"}
            </Label>
            {mode === "drive" && (
              <p className="text-small text-muted-foreground max-w-[65ch]">
                Share it first with <span className="font-medium break-all">{drive?.account}</span>,
                as a Viewer. A folder adds each Doc, Sheet, Slides, PDF and Word file in it, and the
                ones put in it later.
              </p>
            )}
            {mode === "text" ? (
              <Textarea
                id={`${id}-value`}
                rows={6}
                value={value}
                placeholder="Paste the content to keep"
                onChange={(e) => setValue(e.target.value)}
              />
            ) : (
              <Input
                id={`${id}-value`}
                inputMode="url"
                value={value}
                placeholder={
                  mode === "url"
                    ? "https://intranet.example.com/handbook"
                    : "https://drive.google.com/drive/folders/…"
                }
                onChange={(e) => setValue(e.target.value)}
              />
            )}
          </div>
          <div>
            <Button type="submit" disabled={busy || !value.trim()}>
              {busy ? "Adding…" : "Add to the library"}
            </Button>
          </div>
        </form>
      )}
      {error && <Alert>{error}</Alert>}
    </section>
  );
}
