"""What changed in an assistant's knowledge between two versions, for the
approval card: sources added and removed, and for an edited source a
readable diff of its text.

Both versions' documents are still stored: a submitted version and the live
one keep the copies they name (`manifest.kept_documents`). A document's text
isn't stored whole, so it is put back together from its passages, each at
the character offsets it was cut from; the overlap between passages lines
up, and only blank space between them can differ from the original.
"""

from __future__ import annotations

import difflib
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.rag import Chunk

#: Diff lines kept per source: enough to read an edit, not a whole manual.
MAX_DIFF_LINES = 200

Change = Literal["added", "removed", "edited", "recut"]


@dataclass
class SourceChange:
    source_id: str
    name: str
    #: "recut": same text, indexed again with other chunk settings.
    change: Change
    lines_added: int = 0
    lines_removed: int = 0
    #: Unified diff lines ("+", "-", " " and "@@" hunk headers).
    diff: list[str] = field(default_factory=list)
    truncated: bool = False
    #: An edited source whose old or new text is no longer stored.
    text_missing: bool = False


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


async def document_text(session: AsyncSession, document_id: uuid.UUID) -> str | None:
    """A document's text, rebuilt from its passages; None when it has none."""
    rows = list(
        await session.execute(
            select(Chunk.content, Chunk.chunk_metadata)
            .where(Chunk.document_id == document_id)
            .order_by(Chunk.ordinal)
        )
    )
    if not rows:
        return None
    out: list[str] = []
    end = 0
    for content, meta in rows:
        start = int((meta or {}).get("start", end))
        if start >= end:
            out.append("\n" if out and start > end else "")
            out.append(content)
        else:
            # Overlaps the text already placed: add only what is new.
            out.append(content[end - start :])
        end = max(end, start + len(content))
    return "".join(out)


def _by_source(knowledge: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for doc in knowledge.get("documents", []):
        out.setdefault(str(doc.get("source_id")), []).append(doc)
    return out


async def _texts(session: AsyncSession, docs: list[dict[str, Any]]) -> str | None:
    parts = []
    for doc in sorted(docs, key=lambda d: str(d.get("id"))):
        doc_id = _uuid(doc.get("id"))
        text = await document_text(session, doc_id) if doc_id else None
        if text is None:
            return None
        parts.append(text)
    return "\n\n".join(parts)


def _diff(before: str, after: str) -> tuple[list[str], int, int, bool]:
    lines = list(difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=2))[
        2:
    ]  # the "---"/"+++" file headers say nothing here
    added = sum(1 for line in lines if line.startswith("+"))
    removed = sum(1 for line in lines if line.startswith("-"))
    return lines[:MAX_DIFF_LINES], added, removed, len(lines) > MAX_DIFF_LINES


async def between(
    session: AsyncSession, before: dict[str, Any] | None, after: dict[str, Any]
) -> list[SourceChange]:
    """What changed from `before`'s knowledge (the live version's manifest,
    None when nothing is live) to `after`'s (the submitted version's).
    Unchanged sources are left out."""
    old = (before or {}).get("knowledge", {})
    new = after.get("knowledge", {})
    names = {s["id"]: s["name"] for s in old.get("sources", [])}
    names.update({s["id"]: s["name"] for s in new.get("sources", [])})
    old_docs, new_docs = _by_source(old), _by_source(new)
    old_ids = {s["id"] for s in old.get("sources", [])}
    new_ids = {s["id"] for s in new.get("sources", [])}
    changes: list[SourceChange] = []
    for sid in sorted(old_ids | new_ids, key=lambda i: names.get(i, "").lower()):
        name = names.get(sid, "Untitled source")
        if sid not in old_ids:
            changes.append(SourceChange(sid, name, "added"))
            continue
        if sid not in new_ids:
            changes.append(SourceChange(sid, name, "removed"))
            continue
        was, now = old_docs.get(sid, []), new_docs.get(sid, [])
        if {d["id"] for d in was} == {d["id"] for d in now}:
            continue  # the same copies
        if sorted(d.get("checksum") or "" for d in was) == sorted(
            d.get("checksum") or "" for d in now
        ):
            changes.append(SourceChange(sid, name, "recut"))
            continue
        before_text, after_text = await _texts(session, was), await _texts(session, now)
        if before_text is None or after_text is None:
            changes.append(SourceChange(sid, name, "edited", text_missing=True))
            continue
        lines, added, removed, cut = _diff(before_text, after_text)
        changes.append(SourceChange(sid, name, "edited", added, removed, lines, cut))
    return changes


__all__ = ["MAX_DIFF_LINES", "SourceChange", "between", "document_text"]
