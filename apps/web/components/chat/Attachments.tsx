"use client";

import { FileText, Paperclip, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type ClipboardEvent } from "react";

import { Button } from "@/components/ui/button";
import { ApiError, attachments as attachmentsApi } from "@/lib/api";
import { formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";

/** Screenshots and files in chat (Phase 9.6; files since).
 *
 *  A screenshot is picked or pasted into the composer, a file picked,
 *  uploaded into the conversation straight away, and shown (a thumbnail, or
 *  the file's name) until it is sent with the next message. A file is read
 *  for this conversation only, never added to the knowledge base. The
 *  server decides what each is from its bytes; the checks here only save a
 *  pointless upload. */

const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp", "image/gif"];
const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_IMAGES = 4;
/** Files the assistant reads as text (services/attachments.py). */
const FILE_EXTENSIONS = [".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md", ".markdown"];
const MAX_FILE_BYTES = 10 * 1024 * 1024;
export const MAX_FILES = 3;

export type PendingShot = {
  /** This page's own key for it. */
  key: string;
  /** A screenshot (shown as a thumbnail) or a file (shown by name). */
  kind: "image" | "file";
  /** The picked or pasted image, shown before (and while) it uploads;
   *  empty for a file. */
  preview: string;
  /** A file's name and size. */
  name?: string;
  size?: number;
  status: "uploading" | "ready" | "failed";
  /** The attachment's id, once uploaded. */
  id?: string;
  error?: string;
  /** What the server said about a file's text. */
  cut?: boolean;
  secretHidden?: boolean;
};

/** Whether a picked file is one the assistant can read as a document. */
export function isReadableFile(name: string): boolean {
  const lower = name.toLowerCase();
  return FILE_EXTENSIONS.some((ext) => lower.endsWith(ext));
}

/** The composer's screenshots: add (pick or paste), remove, and take the
 *  uploaded ones when the message is sent. Switching conversation drops
 *  them: they were uploaded into the one being left. */
export function useScreenshots(conversationId: string, onProblem: (message: string) => void) {
  const [shots, setShots] = useState<PendingShot[]>([]);
  const previews = useRef<string[]>([]);
  const counts = useRef({ image: 0, file: 0 });
  counts.current = {
    image: shots.filter((s) => s.kind === "image").length,
    file: shots.filter((s) => s.kind === "file").length,
  };

  useEffect(() => {
    setShots([]);
    return () => {
      for (const url of previews.current) URL.revokeObjectURL(url);
      previews.current = [];
    };
  }, [conversationId]);

  const upload = useCallback(
    (key: string, file: File, name: string) => {
      attachmentsApi
        .upload(conversationId, file, name)
        .then((row) =>
          setShots((s) =>
            s.map((x) =>
              x.key === key
                ? {
                    ...x,
                    status: "ready",
                    id: row.id,
                    cut: row.text_cut ?? false,
                    secretHidden: row.secret_hidden ?? false,
                  }
                : x,
            ),
          ),
        )
        .catch((err: unknown) => {
          const error = err instanceof ApiError ? err.message : "Couldn't upload this.";
          setShots((s) => s.map((x) => (x.key === key ? { ...x, status: "failed", error } : x)));
        });
    },
    [conversationId],
  );

  const add = useCallback(
    (files: File[]) => {
      let images = counts.current.image;
      let docs = counts.current.file;
      for (const file of files) {
        const key = crypto.randomUUID();
        if (IMAGE_TYPES.includes(file.type)) {
          if (images >= MAX_IMAGES) {
            onProblem(`A message can carry up to ${MAX_IMAGES} screenshots.`);
            continue;
          }
          if (file.size > MAX_IMAGE_BYTES) {
            onProblem(
              "This image is larger than 5 MB. Crop it, or save it as a JPEG, and attach it again.",
            );
            continue;
          }
          images += 1;
          const preview = URL.createObjectURL(file);
          previews.current.push(preview);
          setShots((s) => [...s, { key, kind: "image", preview, status: "uploading" }]);
          upload(key, file, file.name || "screenshot.png");
        } else if (isReadableFile(file.name)) {
          if (docs >= MAX_FILES) {
            onProblem(`A message can carry up to ${MAX_FILES} files.`);
            continue;
          }
          if (file.size > MAX_FILE_BYTES) {
            onProblem(`${file.name} is larger than 10 MB. Attach the part that matters.`);
            continue;
          }
          docs += 1;
          setShots((s) => [
            ...s,
            {
              key,
              kind: "file",
              preview: "",
              name: file.name,
              size: file.size,
              status: "uploading",
            },
          ]);
          upload(key, file, file.name);
        } else {
          onProblem(
            "Attach a screenshot (PNG, JPEG, WebP or GIF) or a file: PDF, Word, Excel, CSV, text or Markdown.",
          );
        }
      }
    },
    [onProblem, upload],
  );

  const remove = useCallback((key: string) => {
    setShots((s) => s.filter((x) => x.key !== key));
  }, []);

  /** The uploaded ones, for the message being sent; the tray empties. */
  const take = useCallback((): PendingShot[] => {
    const ready = shots.filter((s) => s.status === "ready" && s.id);
    setShots([]);
    return ready;
  }, [shots]);

  /** Put them back: the message was never kept, so they weren't sent. */
  const restore = useCallback((back: PendingShot[]) => {
    setShots((s) => [...back, ...s].slice(0, MAX_IMAGES + MAX_FILES));
  }, []);

  /** Pasting an image (a screenshot copied to the clipboard) attaches it.
   *  Anything with text in it pastes as text, as before. */
  const onPaste = useCallback(
    (e: ClipboardEvent<HTMLTextAreaElement>) => {
      const data = e.clipboardData;
      if (!data || data.types.includes("text/plain")) return;
      const files = Array.from(data.items)
        .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
        .map((item) => item.getAsFile())
        .filter((f): f is File => f !== null);
      if (files.length === 0) return;
      e.preventDefault();
      add(files);
    },
    [add],
  );

  return {
    shots,
    add,
    remove,
    take,
    restore,
    onPaste,
    uploading: shots.some((s) => s.status === "uploading"),
    ready: shots.filter((s) => s.status === "ready").length,
  };
}

/** The composer's "Attach" button, with its hidden file picker: a
 *  screenshot, or a file the assistant reads for this conversation. */
export function AttachButton({
  onFiles,
  disabled,
}: {
  onFiles: (files: File[]) => void;
  disabled?: boolean;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={input}
        type="file"
        accept={[...IMAGE_TYPES, ...FILE_EXTENSIONS].join(",")}
        multiple
        hidden
        onChange={(e) => {
          const files = Array.from(e.target.files ?? []);
          e.target.value = "";
          if (files.length) onFiles(files);
        }}
      />
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="text-muted-foreground hover:text-foreground size-11 shrink-0"
        aria-label="Attach a screenshot or a file"
        title="Attach a screenshot (or paste one), or a PDF, Word, Excel, CSV or text file"
        disabled={disabled}
        onClick={() => input.current?.click()}
      >
        <Paperclip className="size-5" />
      </Button>
    </>
  );
}

/** What is waiting to be sent: screenshots as thumbnails, files by name,
 *  each with Remove. */
export function ScreenshotTray({
  shots,
  onRemove,
}: {
  shots: PendingShot[];
  onRemove: (key: string) => void;
}) {
  if (shots.length === 0) return null;
  const images = shots.filter((s) => s.kind === "image");
  return (
    <ul aria-label="Attachments to send" className="mb-2 flex flex-wrap items-start gap-2">
      {shots.map((s) =>
        s.kind === "file" ? (
          <li key={s.key} className="flex max-w-64 flex-col gap-1">
            <FileChip
              name={s.name ?? "File"}
              size={s.size}
              failed={s.status === "failed"}
              uploading={s.status === "uploading"}
              onRemove={() => onRemove(s.key)}
            />
            {s.status === "uploading" && (
              <span className="text-small text-muted-foreground">Reading…</span>
            )}
            {s.status === "failed" && (
              <span className="text-small text-destructive" title={s.error}>
                {s.error ?? "Not uploaded"}
              </span>
            )}
            {s.status === "ready" && s.cut && (
              <span className="text-small text-muted-foreground">
                Long: only the start will be read.
              </span>
            )}
            {s.status === "ready" && s.secretHidden && (
              <span className="text-small text-muted-foreground">
                A password or key in it will be hidden.
              </span>
            )}
          </li>
        ) : (
          <ShotItem key={s.key} shot={s} n={images.indexOf(s) + 1} onRemove={onRemove} />
        ),
      )}
    </ul>
  );
}

/** A file waiting or sent: its icon, name and size. */
function FileChip({
  name,
  size,
  failed = false,
  uploading = false,
  onRemove,
  onOpen,
}: {
  name: string;
  size?: number | null;
  failed?: boolean;
  uploading?: boolean;
  onRemove?: () => void;
  onOpen?: () => void;
}) {
  const bytes = formatBytes(size);
  const body = (
    <>
      <FileText aria-hidden className="text-muted-foreground size-5 shrink-0" />
      <span className="min-w-0 flex-1 text-left">
        <span className="block truncate text-sm" title={name}>
          {name}
        </span>
        {bytes && <span className="text-small text-muted-foreground num block">{bytes}</span>}
      </span>
    </>
  );
  return (
    <div
      className={cn(
        "border-border bg-card flex max-w-64 items-center gap-2 rounded-md border px-2.5 py-1.5",
        failed && "border-destructive",
        uploading && "opacity-60",
      )}
    >
      {onOpen ? (
        <button
          type="button"
          onClick={onOpen}
          title={`Download ${name}`}
          className="focus-visible:ring-ring flex min-w-0 flex-1 items-center gap-2 rounded-sm focus-visible:ring-2 focus-visible:outline-none"
        >
          {body}
        </button>
      ) : (
        body
      )}
      {onRemove && (
        <button
          type="button"
          aria-label={`Remove ${name}`}
          onClick={onRemove}
          className="text-muted-foreground hover:text-foreground focus-visible:ring-ring shrink-0 rounded-sm p-0.5 focus-visible:ring-2 focus-visible:outline-none"
        >
          <X className="size-3.5" />
        </button>
      )}
    </div>
  );
}

/** A sent file's block (services/attachments.py `_block`). */
export type SentFile = {
  attachment_id: string;
  name: string;
  bytes?: number;
  cut?: boolean;
  secret_hidden?: boolean;
};

/** Files in your message bubble: just sent (by name), or saved (with a
 *  download, read through the API with your token). */
export function MessageFiles({
  conversationId,
  files,
  pending,
}: {
  conversationId: string;
  files?: SentFile[];
  pending?: { name: string; size?: number }[];
}) {
  const [failed, setFailed] = useState<string | null>(null);
  if (!files?.length && !pending?.length) return null;
  const download = async (f: SentFile) => {
    setFailed(null);
    try {
      const blob = await attachmentsApi.content(conversationId, f.attachment_id);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = f.name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setFailed(f.name);
    }
  };
  return (
    <div className="flex max-w-[85%] flex-col items-end gap-1">
      <div className="flex flex-wrap justify-end gap-2">
        {pending?.map((p) => (
          <FileChip key={`pending-${p.name}`} name={p.name} size={p.size} />
        ))}
        {files?.map((f) => (
          <FileChip
            key={f.attachment_id}
            name={f.name}
            size={f.bytes}
            onOpen={() => void download(f)}
          />
        ))}
      </div>
      {files?.some((f) => f.cut) && (
        <p className="text-small text-muted-foreground">A long file: only its start was read.</p>
      )}
      {files?.some((f) => f.secret_hidden) && (
        <p className="text-small text-muted-foreground">
          A password or key in a file was hidden before it was sent.
        </p>
      )}
      {failed && (
        <p role="alert" className="text-small text-destructive">
          Couldn&apos;t download {failed}. Try again.
        </p>
      )}
    </div>
  );
}

/** A screenshot waiting to be sent: its thumbnail, with Remove. `n`
 *  counts screenshots only, from 1. */
function ShotItem({
  shot: s,
  n,
  onRemove,
}: {
  shot: PendingShot;
  n: number;
  onRemove: (key: string) => void;
}) {
  return (
    <li className="flex flex-col gap-1">
      <div
        className={cn(
          "border-border bg-muted relative size-16 overflow-hidden rounded-md border",
          s.status === "failed" && "border-destructive",
        )}
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- a local blob: preview */}
        <img
          src={s.preview}
          alt={`Screenshot ${n}`}
          className={cn("size-full object-cover", s.status === "uploading" && "opacity-50")}
        />
        <button
          type="button"
          aria-label={`Remove screenshot ${n}`}
          onClick={() => onRemove(s.key)}
          className="bg-background/90 text-foreground hover:bg-background focus-visible:ring-ring absolute top-0.5 right-0.5 rounded-sm p-0.5 focus-visible:ring-2 focus-visible:outline-none"
        >
          <X className="size-3.5" />
        </button>
      </div>
      {s.status === "uploading" && (
        <span className="text-small text-muted-foreground">Uploading…</span>
      )}
      {s.status === "failed" && (
        <span className="text-small text-destructive max-w-40" title={s.error}>
          Not uploaded
        </span>
      )}
    </li>
  );
}

/** Screenshots in your message bubble: just sent (local previews), or
 *  saved (read back from the server). */
export function MessageImages({
  conversationId,
  ids,
  previews,
}: {
  conversationId: string;
  ids?: string[];
  previews?: string[];
}) {
  if (!ids?.length && !previews?.length) return null;
  return (
    <div className="flex max-w-[85%] flex-wrap justify-end gap-2">
      {previews?.map((src, i) => (
        <Shot key={src} src={src} label={`Screenshot ${i + 1}`} />
      ))}
      {ids?.map((id, i) => (
        <SavedShot key={id} conversationId={conversationId} id={id} n={i + 1} />
      ))}
    </div>
  );
}

function Shot({ src, label }: { src: string; label: string }) {
  return (
    <a href={src} target="_blank" rel="noopener noreferrer" className="block">
      {/* eslint-disable-next-line @next/next/no-img-element -- a blob: address, nothing to optimise */}
      <img
        src={src}
        alt={label}
        className="border-border max-h-48 max-w-full rounded-lg border object-contain"
      />
    </a>
  );
}

/** A saved screenshot: read through the API with your token, into a blob:
 *  address. Pages load images from this site only (next.config.ts), and
 *  reading from the API means object storage needs no cross-origin rules. */
function SavedShot({ conversationId, id, n }: { conversationId: string; id: string; n: number }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let gone = false;
    let made: string | null = null;
    void (async () => {
      try {
        const blob = await attachmentsApi.content(conversationId, id);
        if (gone) return;
        made = URL.createObjectURL(blob);
        setSrc(made);
      } catch {
        if (!gone) setFailed(true);
      }
    })();
    return () => {
      gone = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [conversationId, id]);

  if (failed) {
    return (
      <p className="text-small text-muted-foreground border-border rounded-lg border px-3 py-2">
        Couldn&apos;t load screenshot {n}.
      </p>
    );
  }
  if (!src) {
    return (
      <div
        role="img"
        aria-label={`Screenshot ${n}, loading`}
        className="bg-muted border-border size-24 rounded-lg border"
      />
    );
  }
  return <Shot src={src} label={`Screenshot ${n}`} />;
}
