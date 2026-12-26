"use client";

import { Upload } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useConfirm } from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Loading } from "@/components/ui/loading";
import { SectionHeading } from "@/components/ui/section-heading";
import { Segmented } from "@/components/ui/segmented";
import { Textarea } from "@/components/ui/textarea";
import {
  accessLabel,
  HeldNotice,
  scanSummary,
  SourceAccessEditor,
} from "@/components/sources/SourceAccess";
import {
  ApiError,
  collectAll,
  dataSources,
  library,
  orgs,
  type DataSource,
  type LibraryItem,
  type Group,
  type Member,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { formatBytes, formatRelative, failureMessage } from "@/lib/format";
import { progressLabel, reportLabel } from "@/lib/ingest-status";
import { StewardshipEditor, StewardshipLine } from "@/components/sources/SourceOwner";
import { cn } from "@/lib/utils";

/** How often to re-poll while anything is still indexing. Ingestion is an Arq
 *  job; it reports each stage to Redis and the list endpoint attaches that to
 *  a processing source, so polling it shows "Embedding passages: 3 of 12" as
 *  it goes. */
const POLL_MS = 2000;

const TYPE_LABEL: Record<DataSource["type"], string> = {
  file: "File",
  url: "Web page",
  text: "Pasted text",
  google_drive: "Google Drive",
};

function plural(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The server's own message, or null when it could not be reached. */
function reasonOf(err: unknown): string | null {
  return err instanceof ApiError ? err.message : null;
}

type Failure = { what: string; todo: string };
type AddMode = "file" | "url" | "text" | "drive" | "library";

export function SourcesManager({ assistantId }: { assistantId: string }) {
  const { activeOrgId } = useAuth();
  const [groups, setGroups] = useState<Group[] | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [rows, setRows] = useState<DataSource[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(0);
  const [mode, setMode] = useState<AddMode>("file");
  const confirm = useConfirm();
  const [dragging, setDragging] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const ids = useId();

  const [urlName, setUrlName] = useState("");
  const [urlValue, setUrlValue] = useState("");
  const [textName, setTextName] = useState("");
  const [textValue, setTextValue] = useState("");
  // Google Drive (rag/gdrive.py): offered only when the server has it set up.
  const [drive, setDrive] = useState<{ enabled: boolean; account?: string | null } | null>(null);
  const [driveLink, setDriveLink] = useState("");
  const [driveNote, setDriveNote] = useState<string | null>(null);
  // The organisation's library (services/library.py), read when it is opened.
  const [shelf, setShelf] = useState<LibraryItem[] | null>(null);

  useEffect(() => {
    if (mode !== "library") return;
    library
      .list()
      .then(setShelf)
      .catch(() => setShelf([]));
  }, [mode]);

  useEffect(() => {
    dataSources
      .driveStatus()
      .then(setDrive)
      .catch(() => setDrive(null));
  }, []);

  const load = useCallback(async () => {
    try {
      setRows(await dataSources.list(assistantId));
    } catch (err) {
      setError(
        failureMessage(
          "Couldn't load the sources.",
          reasonOf(err),
          "Reload the page to try again.",
        ),
      );
    }
  }, [assistantId]);

  useEffect(() => {
    void load();
  }, [load]);

  // Who may read each source names groups (Phase 9.4).
  useEffect(() => {
    if (!activeOrgId) return;
    orgs
      .groups(activeOrgId)
      .then(setGroups)
      .catch(() => setGroups([]));
    // Who can own a source: the org's members (a group, or a person).
    collectAll((c) => orgs.members(activeOrgId, c))
      .then(setMembers)
      .catch(() => setMembers([]));
  }, [activeOrgId]);

  // Poll only while something is actually in flight, and stop as soon as
  // everything has settled: an idle sources tab shouldn't hit the API twice
  // a second forever.
  const indexing = (rows ?? []).some((r) => r.status === "pending" || r.status === "processing");
  // Embedded by a model the server no longer uses (rag/embedders current_model).
  const stale = (rows ?? []).filter((r) => r.needs_reindex);
  useEffect(() => {
    if (!indexing) return;
    const t = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(t);
  }, [indexing, load]);

  const run = useCallback(
    async (fn: () => Promise<unknown>, failure: Failure): Promise<boolean> => {
      setBusy(true);
      setError(null);
      try {
        await fn();
        await load();
        return true;
      } catch (err) {
        setError(failureMessage(failure.what, reasonOf(err), failure.todo));
        return false;
      } finally {
        setBusy(false);
      }
    },
    [load],
  );

  const uploadFiles = useCallback(
    (files: FileList | null) => {
      if (!files?.length) return;
      const list = Array.from(files);
      let current = "";
      setUploading(list.length);
      void run(
        async () => {
          // Sequential, not Promise.all: each upload is a multi-MB body and the
          // failure of one shouldn't cancel the rest.
          for (const file of list) {
            current = file.name;
            await dataSources.upload(assistantId, file);
          }
        },
        {
          get what() {
            return `Couldn't upload ${current || "the file"}.`;
          },
          todo: "Check that it is a supported file under 50 MB, then upload it again.",
        },
      ).finally(() => setUploading(0));
    },
    [assistantId, run],
  );

  const attach = useCallback(
    (item: LibraryItem) =>
      void run(
        async () => {
          await library.attach(assistantId, item.id);
          setShelf(await library.list());
        },
        { what: `Couldn't add ${item.name}.`, todo: "Try again." },
      ),
    [assistantId, run],
  );

  const addUrl = useCallback(() => {
    const url = urlValue.trim();
    if (!url) return;
    void run(
      async () => {
        await dataSources.addUrl(assistantId, urlName.trim() || url, url);
        setUrlName("");
        setUrlValue("");
      },
      {
        what: "Couldn't add the web page.",
        todo: "Check the URL, then add it again.",
      },
    );
  }, [assistantId, run, urlName, urlValue]);

  const addDrive = useCallback(() => {
    const link = driveLink.trim();
    if (!link) return;
    setDriveNote(null);
    void run(
      async () => {
        const added = await dataSources.addDrive(assistantId, link);
        const n = added.sources.length;
        const notes = [n ? `Added ${plural(n, "file", "files")}.` : "Nothing new to add."];
        if (added.already)
          notes.push(`${plural(added.already, "file was", "files were")} added before.`);
        if (added.skipped)
          notes.push(
            `${plural(added.skipped, "file", "files")} can't be read, so ${added.skipped === 1 ? "it was" : "they were"} left out.`,
          );
        setDriveNote(notes.join(" "));
        setDriveLink("");
      },
      {
        what: "Couldn't add it from Google Drive.",
        todo: "Check the link and that it is shared with the service account, then add it again.",
      },
    );
  }, [assistantId, driveLink, run]);

  const addText = useCallback(() => {
    const text = textValue.trim();
    if (!text) return;
    void run(
      async () => {
        await dataSources.addText(assistantId, textName.trim() || "Pasted text", text);
        setTextName("");
        setTextValue("");
      },
      { what: "Couldn't add the text.", todo: "Try adding it again." },
    );
  }, [assistantId, run, textName, textValue]);

  const remove = useCallback(
    (row: DataSource) => {
      // Deleting a source drops its documents and chunks too (FK cascade), so
      // the assistant genuinely forgets it: worth confirming.
      void (async () => {
        const sure = await confirm({
          title: `Delete "${row.name}"?`,
          description:
            "Its indexed content is deleted too, so the assistant can no longer find anything from it.",
          confirmLabel: "Delete source",
          destructive: true,
        });
        if (sure)
          void run(() => dataSources.remove(assistantId, row.id), {
            what: `Couldn't delete ${row.name}.`,
            todo: "Try again.",
          });
      })();
    },
    [assistantId, run, confirm],
  );

  return (
    <div className="min-h-0 flex-1 overflow-auto px-4 py-6 md:px-6 lg:px-8">
      <div className="mx-auto flex w-full max-w-[40rem] flex-col gap-6">
        <SectionHeading
          level={2}
          title="Sources"
          description="Documents the assistant can search: files, web pages and pasted text. Each one is indexed automatically after you add it."
        />

        <section
          aria-labelledby={`${ids}-add`}
          className="border-border bg-card flex flex-col gap-4 rounded-lg border p-4 sm:p-6"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 id={`${ids}-add`} className="text-h3 font-semibold">
              Add a source
            </h3>
            <Segmented
              label="Kind of source"
              value={mode}
              onChange={setMode}
              options={[
                { value: "file", label: "File" },
                { value: "url", label: "Web page" },
                { value: "text", label: "Text" },
                ...(drive?.enabled ? [{ value: "drive" as const, label: "Google Drive" }] : []),
                { value: "library", label: "From the library" },
              ]}
            />
          </div>

          {mode === "file" && (
            <div
              role="group"
              aria-label="Upload files"
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={(e) => {
                e.preventDefault();
                setDragging(false);
                uploadFiles(e.dataTransfer.files);
              }}
              className={cn(
                "flex flex-col items-center gap-2 rounded-md border px-6 py-8 text-center transition-colors duration-120 ease-out",
                dragging ? "border-ring bg-muted ring-ring ring-1" : "border-field-border",
              )}
            >
              <Upload aria-hidden className="text-muted-foreground size-5" />
              <p className="font-medium">Drop files here</p>
              <p className="text-small text-muted-foreground">
                PDF, Word (DOCX), Markdown, HTML or plain text, up to 50 MB each.
              </p>
              <input
                ref={fileInput}
                type="file"
                multiple
                // The formats the server accepts (storage/file_types.py);
                // it decides from the file itself either way.
                accept=".pdf,.docx,.html,.htm,.md,.markdown,.txt,application/pdf,text/plain,text/markdown,text/html"
                className="hidden"
                onChange={(e) => {
                  uploadFiles(e.target.files);
                  e.target.value = "";
                }}
              />
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => fileInput.current?.click()}
              >
                Choose files
              </Button>
              <p className="text-small text-muted-foreground min-h-[17px]" aria-live="polite">
                {uploading > 0 ? `Uploading ${plural(uploading, "file", "files")}…` : ""}
              </p>
            </div>
          )}

          {mode === "url" && (
            <form
              className="flex flex-col gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                addUrl();
              }}
            >
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-url">URL</Label>
                <Input
                  id="src-url"
                  type="url"
                  inputMode="url"
                  placeholder="https://example.com/handbook"
                  value={urlValue}
                  onChange={(e) => setUrlValue(e.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-url-name">Name (optional)</Label>
                <Input
                  id="src-url-name"
                  placeholder="Defaults to the URL"
                  value={urlName}
                  onChange={(e) => setUrlName(e.target.value)}
                />
              </div>
              <div>
                <Button type="submit" disabled={busy || !urlValue.trim()}>
                  Add web page
                </Button>
              </div>
            </form>
          )}

          {mode === "library" && (
            <div className="flex flex-col gap-3">
              <p className="text-small text-muted-foreground max-w-[65ch]">
                Documents kept once for the whole organisation. Adding one makes a linked copy here:
                its access, owner and content follow the library, and it reaches Chat with this
                assistant&apos;s next approved version.{" "}
                <Link href="/library" className="text-foreground underline underline-offset-2">
                  Open the library
                </Link>
              </p>
              {shelf === null ? (
                <Loading what="the library" rows={2} />
              ) : shelf.filter((i) => !i.used_by.some((u) => u.assistant_id === assistantId))
                  .length === 0 ? (
                <p className="text-muted-foreground">
                  {shelf.length === 0
                    ? "The library is empty."
                    : "This assistant uses everything in the library already."}
                </p>
              ) : (
                <ul className="border-border border-t">
                  {shelf
                    .filter((i) => !i.used_by.some((u) => u.assistant_id === assistantId))
                    .map((item) => (
                      <li
                        key={item.id}
                        className="border-border flex items-center justify-between gap-3 border-b py-2"
                      >
                        <span className="min-w-0">
                          <span className="block truncate">{item.name}</span>
                          <span className="text-small text-muted-foreground">
                            {TYPE_LABEL[item.type]}
                            {item.everyone ? "" : ", for some groups only"}
                          </span>
                        </span>
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busy}
                          onClick={() => attach(item)}
                        >
                          Add
                        </Button>
                      </li>
                    ))}
                </ul>
              )}
            </div>
          )}

          {mode === "drive" && drive?.enabled && (
            <form
              className="flex flex-col gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                addDrive();
              }}
            >
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-drive">Link to a Drive file or folder</Label>
                <p id="src-drive-hint" className="text-small text-muted-foreground max-w-[65ch]">
                  Share it first with <span className="font-medium break-all">{drive.account}</span>
                  , as a Viewer. A folder adds each Doc, Sheet, Slides, PDF and Word file in it, and
                  the ones put in it later. Drive is checked for changes every hour; what changes
                  reaches Chat with the next approved version.
                </p>
                <Input
                  id="src-drive"
                  inputMode="url"
                  aria-describedby="src-drive-hint"
                  placeholder="https://drive.google.com/drive/folders/…"
                  value={driveLink}
                  onChange={(e) => setDriveLink(e.target.value)}
                />
              </div>
              <div className="flex flex-wrap items-center gap-3">
                <Button type="submit" disabled={busy || !driveLink.trim()}>
                  Add from Drive
                </Button>
                <p className="text-small text-muted-foreground" aria-live="polite">
                  {driveNote ?? ""}
                </p>
              </div>
            </form>
          )}

          {mode === "text" && (
            <form
              className="flex flex-col gap-4"
              onSubmit={(e) => {
                e.preventDefault();
                addText();
              }}
            >
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-text-name">Name</Label>
                <Input
                  id="src-text-name"
                  placeholder="Pasted text"
                  value={textName}
                  onChange={(e) => setTextName(e.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <Label htmlFor="src-text">Content</Label>
                <Textarea
                  id="src-text"
                  rows={6}
                  placeholder="Paste the content to index"
                  value={textValue}
                  onChange={(e) => setTextValue(e.target.value)}
                />
              </div>
              <div>
                <Button type="submit" disabled={busy || !textValue.trim()}>
                  Add text
                </Button>
              </div>
            </form>
          )}
        </section>

        {error && <Alert>{error}</Alert>}

        <section aria-labelledby={`${ids}-list`} className="flex flex-col gap-3">
          <h3 id={`${ids}-list`} className="text-h3 font-semibold">
            Added sources
          </h3>

          {stale.length > 0 && (
            <Alert
              tone="warning"
              title={`${plural(stale.length, "source was", "sources were")} indexed with another embedding model`}
            >
              <p>
                This server now embeds with a different model, so{" "}
                {stale.length === 1 ? "it is" : "they are"} found only by{" "}
                {stale.length === 1 ? "its" : "their"} words until reindexed.
              </p>
              <Button
                variant="outline"
                size="sm"
                className="mt-2"
                disabled={busy}
                onClick={() =>
                  void run(
                    async () => {
                      for (const row of stale) await dataSources.reindex(assistantId, row.id);
                    },
                    { what: "Couldn't reindex every source.", todo: "Try again in a moment." },
                  )
                }
              >
                Reindex {stale.length === 1 ? "it" : `all ${stale.length}`}
              </Button>
            </Alert>
          )}

          {rows === null && !error && <Loading what="sources" rows={3} rowHeight={72} />}
          {rows?.length === 0 && (
            <EmptyState
              title="Add your first source"
              description="Upload a file, add a web page or paste text above. Once it is indexed, the knowledge base on the canvas can search it."
            />
          )}

          {rows && rows.length > 0 && (
            <ul className="border-border flex flex-col border-t">
              {rows.map((row) => (
                <SourceRow
                  key={row.id}
                  row={row}
                  contradictions={contradictions(row, rows)}
                  groups={groups}
                  members={members}
                  busy={busy}
                  onStewardship={(body) =>
                    run(() => dataSources.setStewardship(assistantId, row.id, body), {
                      what: `Couldn't change who owns ${row.name}.`,
                      todo: "Try again in a moment.",
                    })
                  }
                  onReviewed={() =>
                    void run(() => dataSources.markReviewed(assistantId, row.id), {
                      what: `Couldn't mark ${row.name} reviewed.`,
                      todo: "Try again in a moment.",
                    })
                  }
                  onAccess={(access) =>
                    run(() => dataSources.setAccess(assistantId, row.id, access), {
                      what: `Couldn't change who can read ${row.name}.`,
                      todo: "Try again in a moment.",
                    })
                  }
                  onConfirm={() =>
                    void run(() => dataSources.confirmEveryone(assistantId, row.id), {
                      what: `Couldn't index ${row.name}.`,
                      todo: "Try again in a moment.",
                    })
                  }
                  onReindex={() =>
                    void run(() => dataSources.reindex(assistantId, row.id), {
                      what: `Couldn't reindex ${row.name}.`,
                      todo: "Try again in a moment.",
                    })
                  }
                  onDelete={() => remove(row)}
                />
              ))}
            </ul>
          )}
        </section>
      </div>
    </div>
  );
}

function SourceStatus({ row }: { row: DataSource }) {
  switch (row.status) {
    case "pending":
      return (
        <Badge variant="muted" live>
          Queued
        </Badge>
      );
    case "processing":
      return (
        <Badge variant="muted" live>
          Indexing
        </Badge>
      );
    case "ready":
      // A "ready" source with no passages is searchable in name only.
      return row.chunk_count === 0 ? (
        <Badge variant="warning">Nothing to search</Badge>
      ) : (
        <Badge variant="success">Ready</Badge>
      );
    case "error":
      return <Badge variant="destructive">Failed</Badge>;
    case "held":
      return <Badge variant="warning">Waiting for you</Badge>;
  }
}

/** "File, 1.2 MB, 3 documents" in plain words; for a web page, its address
 *  follows on its own line. */
function describeSource(row: DataSource): string {
  const parts = [TYPE_LABEL[row.type]];
  const size = formatBytes(row.bytes);
  if (size) parts.push(size);
  if (row.status === "ready" && row.document_count > 1) {
    parts.push(plural(row.document_count, "document", "documents"));
  }
  return parts.join(", ");
}

type Contradiction = { other: string; mine: string; theirs: string; why: string };

/** What this source says that another contradicts: found when it was
 *  indexed, or when the other one was (rag/conflicts.py). Either way it is
 *  this source's problem too. */
function contradictions(row: DataSource, rows: DataSource[]): Contradiction[] {
  const out: Contradiction[] = (row.ingest_report?.conflicts?.found ?? []).map((f) => ({
    other: f.other_name,
    mine: f.this_says,
    theirs: f.other_says,
    why: f.why,
  }));
  for (const other of rows) {
    if (other.id === row.id) continue;
    for (const f of other.ingest_report?.conflicts?.found ?? []) {
      if (f.other_source_id !== row.id || out.some((c) => c.other === other.name)) continue;
      out.push({ other: other.name, mine: f.other_says, theirs: f.this_says, why: f.why });
    }
  }
  return out;
}

function SourceRow({
  row,
  contradictions: conflicting,
  groups,
  members,
  busy,
  onStewardship,
  onReviewed,
  onAccess,
  onConfirm,
  onReindex,
  onDelete,
}: {
  row: DataSource;
  contradictions: Contradiction[];
  groups: Group[] | null;
  members: Member[];
  busy: boolean;
  onStewardship: (body: {
    owner_user_id: string | null;
    owner_group_id: string | null;
    review_every_days: number | null;
  }) => Promise<boolean>;
  onReviewed: () => void;
  onAccess: (access: {
    everyone: boolean;
    group_ids: string[];
    confirm_sensitive: boolean;
  }) => Promise<boolean>;
  onConfirm: () => void;
  onReindex: () => void;
  onDelete: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [owning, setOwning] = useState(false);
  const progress = progressLabel(row);
  const report = reportLabel(row);
  const found = row.status === "ready" ? scanSummary(row.ingest_report?.sensitive) : "";
  // Waiting out the embedding provider's rate limit (rag/ingest.py).
  const retry = row.ingest_report?.rate_limited;
  // A linked copy of a library item (services/library.py): read-only here.
  const copy = Boolean(row.library_source_id);
  return (
    <li className="border-border flex flex-wrap items-start justify-between gap-x-4 gap-y-2 border-b py-4">
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="min-w-0 truncate font-medium">{row.name}</span>
          {copy && <Badge variant="muted">From the library</Badge>}
          <SourceStatus row={row} />
        </div>
        <p className="text-small text-muted-foreground num">
          {describeSource(row)}
          {row.status === "ready" && row.indexed_at && (
            <>. Indexed {formatRelative(row.indexed_at)}</>
          )}
          .
        </p>
        {row.type === "google_drive" && (
          <p className="text-small text-muted-foreground">
            {row.drive_synced_at
              ? `Kept in step with Drive, last checked ${formatRelative(row.drive_synced_at)}.`
              : "Kept in step with Drive, checked every hour."}{" "}
            {row.uri?.startsWith("https://") && (
              <a
                href={row.uri}
                target="_blank"
                rel="noreferrer"
                className="text-foreground underline underline-offset-2"
              >
                Open in Drive
              </a>
            )}
          </p>
        )}
        {row.type === "url" && row.uri && row.uri !== row.name && (
          <p className="text-small text-muted-foreground break-all">{row.uri}</p>
        )}
        <p className="text-small text-muted-foreground">
          Who can read it: {accessLabel(row, groups)}.{" "}
          {copy ? (
            <>
              Its access and owner are set in the{" "}
              <Link href="/library" className="text-foreground underline underline-offset-2">
                Library
              </Link>
              .
            </>
          ) : (
            !editing && (
              <button
                type="button"
                className="text-foreground underline underline-offset-2"
                onClick={() => setEditing(true)}
              >
                Change
              </button>
            )
          )}
        </p>
        {!owning ? (
          <StewardshipLine
            row={row}
            canEdit={!copy}
            busy={busy}
            onChange={() => setOwning(true)}
            onReviewed={onReviewed}
          />
        ) : (
          <StewardshipEditor
            row={row}
            members={members}
            groups={groups ?? []}
            busy={busy}
            onCancel={() => setOwning(false)}
            onSave={(body) =>
              void onStewardship(body).then((ok) => {
                if (ok) setOwning(false);
              })
            }
          />
        )}
        {editing && groups && (
          <SourceAccessEditor
            row={row}
            groups={groups}
            busy={busy}
            onCancel={() => setEditing(false)}
            onSave={(access) =>
              void onAccess(access).then((ok) => {
                if (ok) setEditing(false);
              })
            }
          />
        )}
        {row.status === "held" && !editing && (
          <HeldNotice
            row={row}
            busy={busy}
            onConfirm={onConfirm}
            onChooseGroups={() => setEditing(true)}
          />
        )}
        {found && (
          <p className="text-small text-muted-foreground">
            Personal or secret data found: {found}.
          </p>
        )}
        {row.error && (
          <p className="text-small text-destructive break-words">
            Indexing failed: {row.error.trim().replace(/[.!?]+$/, "")}. Fix the source, then reindex
            it.
          </p>
        )}
        {conflicting.map((c) => (
          <p key={c.other} className="text-small text-warning break-words">
            Contradicts {c.other}: this says &ldquo;{c.mine}&rdquo;, it says &ldquo;{c.theirs}
            &rdquo;. {c.why}
          </p>
        ))}
        {row.needs_reindex && (
          <p className="text-small text-warning">
            Indexed with {row.ingest_report?.embedding_model}, which this server no longer uses, so
            it is found only by its words. Reindex it to search it by meaning again.
          </p>
        )}
        {row.status === "pending" && retry && (
          <p className="text-small text-muted-foreground num">
            The embedding service is limiting requests, so indexing tries again at{" "}
            {new Date(retry.retry_at).toLocaleTimeString([], {
              hour: "2-digit",
              minute: "2-digit",
            })}{" "}
            (attempt {retry.attempts + 1}). Nothing needs doing.
          </p>
        )}
        <p className="text-small text-muted-foreground num empty:hidden" aria-live="polite">
          {progress}
        </p>
        {report && <p className="text-small text-muted-foreground num">Last index: {report}</p>}
        {row.status === "ready" && row.ingest_report?.context_skipped && (
          <p className="text-small text-warning">
            Indexed without context lines: {row.ingest_report.context_skipped}.
          </p>
        )}
        {row.status === "ready" && row.chunk_count === 0 && (
          <p className="text-small text-warning">
            Indexing found no text, so nothing here can be searched. Check the file has selectable
            text, then reindex it.
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-1">
        <Button size="sm" variant="ghost" onClick={onReindex} disabled={busy}>
          Reindex
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={onDelete}
          disabled={busy}
          className="hover:text-destructive focus-visible:text-destructive"
        >
          Delete
        </Button>
      </div>
    </li>
  );
}
