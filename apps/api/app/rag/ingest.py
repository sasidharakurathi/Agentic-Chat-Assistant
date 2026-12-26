"""The orchestration task 2.1-2.4 were built for: fetch a pending
``DataSource`` -> parse -> chunk -> contextualize -> embed -> write ``Chunk``
rows -> update status. This is a plain async function, not an Arq job itself —
``app/worker.py`` wraps it in one so it's independently testable without a
running worker.

Re-running this for a source that already has a ``Document`` (a "reindex")
deletes that document first — its chunks cascade-delete via the FK, so a
transaction never has both old and new chunks for the same source at once.
Unless a version still uses it (Phase 7b.1): then the old document is kept,
marked superseded, and Chat goes on answering from it until a version with
the new one is approved. Previews search only current documents.

Plan §5.1, points this module is responsible for:

- **Stable ids.** The document id derives from the source, its content and
  the settings it was cut with (``index_settings``), and a chunk id from
  ``(document_id, ordinal, content)``. A reindex of unchanged content with
  unchanged settings writes the same ids back, so a citation saved in an old
  answer still resolves to its chunk. Other settings make another document,
  so the one a version was approved with is never re-cut under it.
- **Nothing paid for twice.** Before the old chunks are dropped, their context
  lines and vectors are kept by ``(ordinal, content)``. A context line is
  reused when the document's checksum is unchanged (it describes the chunk's
  place in *that* document); a vector when the model and the exact text
  embedded are unchanged. Reindexing an unchanged source costs nothing.
- **A budget for context.** Contextual retrieval is estimated before it runs;
  over ``INGEST_CONTEXT_BUDGET_USD`` the source is indexed without context
  lines rather than not at all, and the report says why.
- **Progress.** Each stage and batch is reported to ``app.rag.progress``.
- **A report.** ``data_sources.ingest_report`` records what the run did.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.assistant import Assistant
from app.models.rag import Chunk, DataSource, DataSourceStatus, DataSourceType, Document
from app.models.usage import UsageEvent, UsageKind
from app.rag import progress, sensitivity, usage
from app.rag.chunking import ChunkSpan, chunk_document
from app.rag.contextualize import ContextResult, apply_prefix, get_contextualizer
from app.rag.embedders import Embedder, get_embedder, model_name
from app.rag.embedders.voyage import batches
from app.rag.fetch import UrlFetchError, fetch_url_text
from app.rag.parsers import ParsedDocument, parse_by_mime, parse_text
from app.rag.usage import Meter
from app.rag.vectorstore import ChunkRecord, PgVectorStore
from app.schemas.assistant_config import AssistantConfig, RagConfig
from app.services import budgets, manifest
from app.storage import get_object

#: Texts per embedding step (and progress report).
PROGRESS_STEP = 32

#: Namespace for the derived document and chunk ids (uuid5).
_ID_NAMESPACE = uuid.UUID("7d0f3c52-5a0e-4c7e-9f3b-2f6b1a9c4e11")


class IngestError(RuntimeError):
    pass


@dataclass
class Fetched:
    parsed: ParsedDocument
    mime: str
    #: sha256 of what was fetched: the file's bytes, the page's or the pasted text.
    checksum: str


@dataclass
class IngestReport:
    """What one ingestion did. Stored on the source for the sources page."""

    chunks: int = 0
    embedding_model: str = ""
    embedded: int = 0
    reused_embeddings: int = 0
    contextualized: int = 0
    reused_context: int = 0
    context_failed: int = 0
    #: Why contextual retrieval did not run although the assistant asked for it.
    context_skipped: str | None = None
    cost_usd: float = 0.0
    #: What the scan found (Phase 9.4, `rag.sensitivity`).
    sensitive: dict[str, Any] | None = None


@dataclass
class _Cached:
    prefix: str | None
    embedding: list[float]
    model: str | None
    doc_checksum: str | None


def _sha(text: str | bytes) -> str:
    return hashlib.sha256(text.encode("utf-8") if isinstance(text, str) else text).hexdigest()


def document_id_for(
    data_source_id: uuid.UUID, checksum: str | None = None, settings: str | None = None
) -> uuid.UUID:
    """One source produces one current document. Its id follows the content
    (Phase 7b.1) and the settings it was cut with, so a new copy kept beside
    an approved one has its own. The shorter forms are older documents' ids."""
    if checksum is None:
        return uuid.uuid5(_ID_NAMESPACE, f"document:{data_source_id}")
    if settings is None:
        return uuid.uuid5(_ID_NAMESPACE, f"document:{data_source_id}:{checksum}")
    return uuid.uuid5(_ID_NAMESPACE, f"document:{data_source_id}:{checksum}:{settings}")


def index_settings(rag: RagConfig) -> str:
    """A digest of the draft settings that shape a document's chunks: how it
    is cut, and whether each chunk gets a context note. Retrieval settings
    don't change what is stored, and the embedding model is the platform's
    (a reindex re-embeds every copy it rewrites when that changes)."""
    shape = {
        "chunking": rag.chunking.model_dump(mode="json"),
        "contextual_retrieval": rag.contextual_retrieval,
    }
    return _sha(json.dumps(shape, sort_keys=True))


def chunk_id_for(document_id: uuid.UUID, ordinal: int, content: str) -> uuid.UUID:
    """Plan §5.1: chunk id = hash(document_id, ordinal, content)."""
    return uuid.uuid5(_ID_NAMESPACE, f"chunk:{document_id}:{ordinal}:{_sha(content)}")


async def _fetch(source: DataSource) -> Fetched:
    config = source.config or {}
    if source.type == DataSourceType.file:
        if not source.object_key:
            raise IngestError("file data source has no object_key")
        content = await get_object(source.object_key)
        mime = str(config.get("content_type", "application/octet-stream"))
        return Fetched(parse_by_mime(content, mime=mime, filename=source.name), mime, _sha(content))

    if source.type == DataSourceType.google_drive:
        return await _fetch_drive(source)

    if source.type == DataSourceType.url:
        if not source.uri:
            raise IngestError("url data source has no uri")
        try:
            from app.services import destinations

            text = await fetch_url_text(
                source.uri, internal=await destinations.for_org(source.org_id)
            )
        except UrlFetchError as exc:
            raise IngestError(str(exc)) from exc
        if not text.strip():
            raise IngestError(f"no extractable content at {source.uri}")
        return Fetched(ParsedDocument(text=text, title=source.name), "text/html", _sha(text))

    # text
    text = str(config.get("text", ""))
    if not text.strip():
        raise IngestError("text data source has no content")
    return Fetched(parse_text(text.encode("utf-8")), "text/plain", _sha(text))


async def _fetch_drive(source: DataSource) -> Fetched:
    """The file as Drive has it now (`rag/gdrive.py`), and the version read,
    so the sync knows when there is a newer one."""
    from app.rag import gdrive

    config = dict(source.config or {})
    drive_id = str(config.get("drive_id") or "")
    if not drive_id:
        raise IngestError("Google Drive source has no file id")
    drive = gdrive.client()
    try:
        found = await drive.file(drive_id)
        content = await drive.content(found)
    except gdrive.DriveError as exc:
        raise IngestError(str(exc)) from exc
    # A sheet comes as CSV: read as plain text, a row a line.
    mime = "text/plain" if found.read_as == "text/csv" else found.read_as
    parsed = parse_by_mime(content, mime=mime, filename=found.name)
    source.config = {
        **config,
        "drive_version": found.version,
        "drive_mime": found.mime,
        "drive_modified": found.modified,
        "drive_missing": False,
    }
    source.uri = found.link
    return Fetched(parsed, mime, _sha(content))


def _record_context_cost(
    session: AsyncSession, source: DataSource, model: str, result: ContextResult
) -> None:
    """Contextualisation spends money during *ingestion*, not during a chat
    turn, so it never passes through ``chat.run_message``'s accounting. It
    lands on the same ``usage_events`` ledger anyway, or the org's usage
    endpoint would under-report what the assistant actually cost."""
    session.add(
        UsageEvent(
            org_id=source.org_id,
            assistant_id=source.assistant_id,
            conversation_id=None,
            kind=UsageKind.llm,
            model=model,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            cost_usd=result.cost_usd,
        )
    )


async def _rag_settings(session: AsyncSession, assistant_id: uuid.UUID) -> RagConfig:
    assistant = await session.get(Assistant, assistant_id)
    if assistant is None:
        return RagConfig()
    return AssistantConfig.model_validate(assistant.draft_config).rag


def _usage_rows(source: DataSource, used: Meter) -> list[UsageEvent]:
    return [
        UsageEvent(
            org_id=source.org_id,
            assistant_id=source.assistant_id,
            conversation_id=None,
            kind=UsageKind(line.kind),
            model=line.model,
            tokens_in=line.tokens,
            tokens_out=0,
            cost_usd=line.cost_usd,
        )
        for line in used.rows()
    ]


async def _load_cache(
    session: AsyncSession, documents: list[Document]
) -> dict[tuple[int, str], _Cached]:
    """What the previous index of this source already paid for."""
    if not documents:
        return {}
    checksums = {d.id: d.checksum for d in documents}
    rows = await session.execute(
        select(
            Chunk.document_id,
            Chunk.ordinal,
            Chunk.content,
            Chunk.context_prefix,
            Chunk.embedding,
            Chunk.chunk_metadata,
        ).where(Chunk.document_id.in_(list(checksums)))
    )
    cache: dict[tuple[int, str], _Cached] = {}
    for doc_id, ordinal, content, prefix, embedding, meta in rows.all():
        if embedding is None:
            continue
        cache[(ordinal, _sha(content))] = _Cached(
            prefix=prefix,
            # pgvector returns a numpy array; it goes back in as a list.
            embedding=[float(x) for x in embedding],
            model=(meta or {}).get("embedding_model"),
            doc_checksum=checksums[doc_id],
        )
    return cache


@dataclass
class _Previous:
    """What the previous index of a source leaves the new one."""

    #: The id the document takes.
    document_id: uuid.UUID
    #: What its chunks cost to make, to reuse.
    cache: dict[tuple[int, str], _Cached]
    #: A copy a version uses is exactly this one: it stays as it is, and
    #: nothing is written.
    kept_as_is: bool = False


async def _adoptable(
    session: AsyncSession,
    current: list[Document],
    checksum: str,
    contextual: bool,
    spans: list[ChunkSpan],
) -> Document | None:
    """A document indexed before settings were recorded that is exactly
    what this run would write: the same chunks, with context notes if this
    run writes them and without if not. It is this index, so it keeps its
    id and its chunks' ids instead of turning into a copy of itself."""
    planned = sorted((s.ordinal, _sha(s.text)) for s in spans)
    for doc in current:
        if doc.index_settings is not None or doc.checksum != checksum:
            continue
        rows = (
            await session.execute(
                select(Chunk.ordinal, Chunk.content, Chunk.context_prefix).where(
                    Chunk.document_id == doc.id
                )
            )
        ).all()
        stored = sorted((ordinal, _sha(content)) for ordinal, content, _ in rows)
        noted = any(prefix for _, _, prefix in rows)
        if stored == planned and noted == contextual:
            return doc
    return None


async def _report_kept(session: AsyncSession, document_id: uuid.UUID, report: IngestReport) -> None:
    """The report for an index left as it was: everything in it reused."""
    prefixes = list(
        await session.scalars(select(Chunk.context_prefix).where(Chunk.document_id == document_id))
    )
    report.chunks = report.reused_embeddings = len(prefixes)
    report.reused_context = sum(1 for p in prefixes if p)


async def _drop_previous_index(
    session: AsyncSession,
    source: DataSource,
    checksum: str,
    settings: str,
    *,
    contextual: bool = False,
    spans: list[ChunkSpan] | None = None,
) -> _Previous:
    """Reindex safety: drop the document this source produced before, so its
    chunks are gone before the fresh ones are written (in the same
    transaction). What they cost to make is kept first, and returned, with
    the id the new document takes.

    A document a submitted or approved version names is kept instead,
    marked superseded (Phase 7b.1): Chat answers from the copy an admin
    approved until a version with the new one is approved.

    Only a copy of this content cut with these settings (its "twin") keeps
    its id. When a version uses the twin, it is used as it is, never
    rebuilt: a rebuild could re-note or re-embed it (the environment or the
    budget decide whether notes are written). Unchanged content under
    other settings used to be rewritten in place, so a version's approved
    chunks were re-cut with draft settings and nothing noticed.

    Takes the source's lock first, held until the ingestion commits: what is
    current is read after any other job for this source has finished."""
    await _one_writer_per_source(session, source.id)
    existing = list(
        await session.scalars(select(Document).where(Document.data_source_id == source.id))
    )
    current = [d for d in existing if d.superseded_at is None]
    twin = next(
        (d for d in existing if d.checksum == checksum and d.index_settings == settings), None
    ) or await _adoptable(session, current, checksum, contextual, spans or [])
    kept = await manifest.kept_documents(session, source.assistant_id)

    if twin is not None and twin.id in kept:
        twin.index_settings = settings
        twin.superseded_at = None
        for doc in current:
            if doc is twin:
                continue
            if doc.id in kept:
                doc.superseded_at = datetime.now(UTC)
            else:
                await session.delete(doc)
        await session.flush()
        await manifest.sweep_superseded(session, source.assistant_id)
        return _Previous(twin.id, {}, kept_as_is=True)

    new_id = twin.id if twin is not None else document_id_for(source.id, checksum, settings)
    # A twin's chunks are exactly the ones about to be written: reuse only
    # its own notes and vectors, not another copy's for the same text.
    cache = await _load_cache(session, [twin] if twin is not None else current)
    if twin is None and source.library_source_id is not None:
        # A library copy (`services.library`): what its siblings paid for,
        # for the same content. The same checks decide what is reused.
        from app.services import library

        siblings = await _load_cache(
            session, await library.sibling_documents(session, source, checksum)
        )
        cache = {**siblings, **cache}
    gone: set[uuid.UUID] = set()
    for doc in existing:
        if doc.id == new_id or (doc.id not in kept and doc.superseded_at is None):
            # Rewritten below with the same ids, or nobody needs it.
            await session.delete(doc)
            gone.add(doc.id)
        elif doc.superseded_at is None:
            doc.superseded_at = datetime.now(UTC)
    await session.flush()
    # The database cascades the old chunks away; any this session had loaded
    # would still sit in its identity map under the ids the new chunks are
    # about to reuse.
    for obj in list(session.identity_map.values()):
        if isinstance(obj, Chunk) and obj.document_id in gone:
            session.expunge(obj)
    # Superseded copies of this source that no version needs any more.
    await manifest.sweep_superseded(session, source.assistant_id)
    return _Previous(new_id, cache)


async def _context_prefixes(
    session: AsyncSession,
    source: DataSource,
    fetched: Fetched,
    spans: list[ChunkSpan],
    rag: RagConfig,
    cache: dict[tuple[int, str], _Cached],
    report: IngestReport,
) -> tuple[list[str | None], tuple[str, ContextResult] | None]:
    """A context line per span: reused, freshly written, or none."""
    prefixes: list[str | None] = [None] * len(spans)
    contextualizer = get_contextualizer(rag.contextual_retrieval)
    if not contextualizer.enabled:
        return prefixes, None

    missing: list[int] = []
    for i, span in enumerate(spans):
        hit = cache.get((span.ordinal, _sha(span.text)))
        if hit is not None and hit.prefix and hit.doc_checksum == fetched.checksum:
            prefixes[i] = hit.prefix
            report.reused_context += 1
        else:
            missing.append(i)
    if not missing:
        return prefixes, None

    texts = [spans[i].text for i in missing]
    estimate = contextualizer.estimate_cost(fetched.parsed.text, texts)
    budget = settings.ingest_context_budget_usd
    if estimate > budget:
        report.context_skipped = (
            f"estimated ${estimate:.2f} for {len(texts)} chunks is over the "
            f"${budget:.2f} per-source budget (INGEST_CONTEXT_BUDGET_USD)"
        )
        return prefixes, None
    # Nor past what's left of the org's or the assistant's budget (task 5.7).
    tight = (await budgets.gate(session, source.org_id, source.assistant_id)).tightest
    if tight is not None and estimate > tight.remaining_usd:
        report.context_skipped = (
            f"estimated {budgets.usd(estimate)} for {len(texts)} chunks is more than the "
            f"{budgets.usd(tight.remaining_usd)} left in the {tight.short}"
        )
        return prefixes, None

    await progress.report(source.id, "contextualizing", 0, len(texts))
    result = await contextualizer.contextualize(fetched.parsed.text, texts)
    for i, prefix in zip(missing, result.prefixes, strict=True):
        prefixes[i] = prefix
    report.contextualized += result.written
    report.context_failed += result.failed
    spent: tuple[str, ContextResult] | None = None
    if result.cost_usd or result.tokens_in:
        spent = (contextualizer.name, result)
        _record_context_cost(session, source, contextualizer.name, result)
    return prefixes, spent


async def _embeddings(
    source: DataSource,
    embedder: Embedder,
    spans: list[ChunkSpan],
    prefixes: list[str | None],
    cache: dict[tuple[int, str], _Cached],
    report: IngestReport,
) -> list[list[float]]:
    model = model_name(embedder)
    vectors: list[list[float] | None] = [None] * len(spans)
    todo: list[int] = []
    for i, (span, prefix) in enumerate(zip(spans, prefixes, strict=True)):
        hit = cache.get((span.ordinal, _sha(span.text)))
        # The vector is of prefix + content, so both must match, and the model.
        if hit is not None and hit.model == model and hit.prefix == prefix:
            vectors[i] = hit.embedding
            report.reused_embeddings += 1
        else:
            todo.append(i)

    # Embedded in steps of `PROGRESS_STEP` so progress moves visibly (the
    # local CPU model takes minutes per step); the Voyage embedder packs
    # each step into as few requests as its limits allow.
    texts = [apply_prefix(prefixes[i], spans[i].text) for i in todo]
    done = 0
    await progress.report(source.id, "embedding", 0, len(texts))
    for batch in batches(texts, max_texts=PROGRESS_STEP):
        fresh = await embedder.embed_documents(batch)
        for i, vector in zip(todo[done : done + len(batch)], fresh, strict=True):
            vectors[i] = vector
        done += len(batch)
        await progress.report(source.id, "embedding", done, len(texts))
    report.embedded = len(todo)
    return [v for v in vectors if v is not None]


async def _write_chunks(
    session: AsyncSession,
    source: DataSource,
    document_id: uuid.UUID,
    spans: list[ChunkSpan],
    prefixes: list[str | None],
    vectors: list[list[float]],
    report: IngestReport,
) -> None:
    await progress.report(source.id, "writing")
    records = [
        ChunkRecord(
            id=chunk_id_for(document_id, span.ordinal, span.text),
            document_id=document_id,
            assistant_id=source.assistant_id,
            org_id=source.org_id,
            ordinal=span.ordinal,
            # The prefix is embedded with the chunk but never replaces
            # its stored `content` — a citation has to quote the
            # document, not a model's description of it.
            content=span.text,
            context_prefix=prefix,
            embedding=vector,
            token_count=span.token_count,
            # `start`/`end` are char offsets into the document's
            # normalized text — what a citation needs to say "this
            # came from characters 4100-4900 of the source."
            metadata={
                "breadcrumb": span.breadcrumb,
                "page": span.page,
                "page_end": span.page_end,
                "start": span.start,
                "end": span.end,
                # Which model made the vector: a reindex reuses it
                # only while that is still the model in use.
                "embedding_model": report.embedding_model,
            },
        )
        for span, vector, prefix in zip(spans, vectors, prefixes, strict=True)
    ]
    await PgVectorStore().upsert(session, records)


async def ingest_data_source(session: AsyncSession, data_source_id: uuid.UUID) -> None:
    source = await session.get(DataSource, data_source_id)
    if source is None:
        return

    source.status = DataSourceStatus.processing
    source.error = None
    await session.commit()
    await progress.report(source.id, "fetching")
    # Every embed call below reports to this meter (the job runs in its own
    # task, so activating it there scopes it to this ingestion).
    used = Meter()
    spent_context: tuple[str, ContextResult] | None = None
    usage.activate(used)
    try:
        fetched = await _fetch(source)
        scanned = sensitivity.scan(fetched.parsed.text, fetched.checksum)
        # Who may read it as it is now, not when the job started: a source
        # made everyone's while it was fetched is held back like any other.
        await session.refresh(source, ["everyone", "sensitive_confirmed_checksum"])
        if (
            scanned.flagged
            and source.everyone
            and source.sensitive_confirmed_checksum != fetched.checksum
        ):
            # Held back (Phase 9.4): its builder gives it to groups or
            # confirms everyone may read it. Nothing is embedded meanwhile;
            # an earlier index of it stays as it was.
            source.status = DataSourceStatus.held
            source.ingest_report = _report_json(IngestReport(sensitive=scanned.as_json()))
            await session.commit()
            return
        rag = await _rag_settings(session, source.assistant_id)
        await progress.report(source.id, "chunking")
        spans = chunk_document(
            fetched.parsed, max_tokens=rag.chunking.max_tokens, overlap=rag.chunking.overlap
        )
        embedder = get_embedder()
        report = IngestReport(
            chunks=len(spans),
            embedding_model=model_name(embedder),
            sensitive=scanned.as_json() if scanned.counts else None,
        )

        shape = index_settings(rag)
        previous = await _drop_previous_index(
            session,
            source,
            fetched.checksum,
            shape,
            # Whether this run writes notes: the setting, and the environment.
            contextual=get_contextualizer(rag.contextual_retrieval).enabled,
            spans=spans,
        )
        if previous.kept_as_is:
            # A version uses exactly this index: it stays as it is.
            await _report_kept(session, previous.document_id, report)
        else:
            document = Document(
                id=previous.document_id,
                data_source_id=source.id,
                assistant_id=source.assistant_id,
                org_id=source.org_id,
                title=fetched.parsed.title or source.name,
                source_uri=source.uri,
                mime=fetched.mime,
                checksum=fetched.checksum,
                index_settings=shape,
                page_count=fetched.parsed.page_count,
                token_count=sum(s.token_count for s in spans),
            )
            session.add(document)
            await session.flush()

            if spans:
                prefixes, spent_context = await _context_prefixes(
                    session, source, fetched, spans, rag, previous.cache, report
                )
                vectors = await _embeddings(
                    source, embedder, spans, prefixes, previous.cache, report
                )
                await _write_chunks(session, source, document.id, spans, prefixes, vectors, report)

        session.add_all(_usage_rows(source, used))
        report.cost_usd = round(
            used.cost_usd + (spent_context[1].cost_usd if spent_context else 0.0), 6
        )
        source.status = DataSourceStatus.ready
        source.indexed_at = datetime.now(UTC)
        source.ingest_report = _report_json(report)
        await session.commit()
    except asyncio.CancelledError:
        # The worker's job timeout, or a shutdown. Not an `Exception`, so it
        # used to skip the handler below and leave the source "processing"
        # for good, with nothing working on it. (Observed: a 47-chunk source
        # on the local CPU model outran arq's default 300 s.)
        await _record_failure(session, data_source_id, STOPPED, spent_context, used)
        raise
    except Exception as exc:
        if await _failed(session, data_source_id, exc, spent_context, used):
            return  # queued to try again
        raise
    finally:
        await progress.clear(data_source_id)


#: A source that runs into the embedding provider's rate limit, after the
#: calls themselves have waited it out (`http_retry`), goes back on the queue
#: instead of failing: up to this many times, this far apart. A dozen sources
#: uploaded together on a Voyage account without a payment method (3 requests
#: a minute) used to leave most of them in "error", each to be reindexed by hand.
RATE_LIMIT_RETRIES = 5
RATE_LIMIT_RETRY_S = 120


def _rate_limited(exc: BaseException) -> bool:
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code == httpx.codes.TOO_MANY_REQUESTS
    )


async def _failed(
    session: AsyncSession,
    data_source_id: uuid.UUID,
    exc: Exception,
    spent_context: tuple[str, ContextResult] | None,
    used: Meter,
) -> bool:
    """Record a failed ingestion, or queue it to try again when it was the
    provider's rate limit (True)."""
    if _rate_limited(exc) and await _retry_later(session, data_source_id, spent_context, used):
        return True
    await _record_failure(session, data_source_id, str(exc), spent_context, used)
    return False


async def _retry_later(
    session: AsyncSession,
    data_source_id: uuid.UUID,
    spent_context: tuple[str, ContextResult] | None,
    used: Meter,
) -> bool:
    """Put the source back on the queue to try again in RATE_LIMIT_RETRY_S,
    pending and saying so. False when it has tried enough, or the queue is
    down: then it fails like any other error."""
    from app import queue

    await session.rollback()
    source = await session.get(DataSource, data_source_id)
    if source is None:  # pragma: no cover - deleted mid-ingest
        return True
    report = dict(source.ingest_report or {})
    tries = int((report.get("rate_limited") or {}).get("attempts") or 0) + 1
    if tries > RATE_LIMIT_RETRIES:
        return False
    if not await queue.enqueue_ingest(data_source_id, defer_s=RATE_LIMIT_RETRY_S):
        return False
    retry_at = datetime.now(UTC) + timedelta(seconds=RATE_LIMIT_RETRY_S)
    # An earlier index's report stays (and its index, which nothing touched).
    report["rate_limited"] = {"attempts": tries, "retry_at": retry_at.isoformat()}
    source.status = DataSourceStatus.pending
    source.error = None
    source.ingest_report = report
    # What was spent before the limit was hit is recorded, as on a failure.
    if spent_context is not None:
        _record_context_cost(session, source, *spent_context)
    session.add_all(_usage_rows(source, used))
    await session.commit()
    return True


async def _one_writer_per_source(session: AsyncSession, source_id: uuid.UUID) -> None:
    """Hold the source's lock until this ingestion commits or rolls back.

    Two jobs for one source (a reindex clicked while one ran) each found the
    same current copy, superseded it, and wrote their own: two current copies,
    both searched. Now the second waits here until the first commits, then
    replaces what the first wrote. Postgres only: SQLite already lets one
    writer in at a time."""
    if session.get_bind().dialect.name != "postgresql":
        return
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"ingest:{source_id}"},
    )


#: What a source says when its ingestion was cancelled part-way.
STOPPED = (
    "Indexing was stopped before it finished (it ran past the worker's time limit, "
    "or the worker shut down). Use Reindex to try again."
)


async def _record_failure(
    session: AsyncSession,
    data_source_id: uuid.UUID,
    message: str,
    spent_context: tuple[str, ContextResult] | None,
    used: Meter,
) -> None:
    await session.rollback()
    source = await session.get(DataSource, data_source_id)
    if source is None:  # pragma: no cover - deleted mid-ingest
        return
    source.status = DataSourceStatus.error
    source.error = message[:2000]
    # Spend that already happened is recorded even though indexing failed.
    # It used to be added to the same transaction and rolled back with it,
    # so a failed ingest looked free although every call was billed.
    if spent_context is not None:
        _record_context_cost(session, source, *spent_context)
    session.add_all(_usage_rows(source, used))
    await session.commit()


def _report_json(report: IngestReport) -> dict[str, Any]:
    return asdict(report)


__all__ = [
    "IngestError",
    "IngestReport",
    "chunk_id_for",
    "document_id_for",
    "index_settings",
    "ingest_data_source",
]
