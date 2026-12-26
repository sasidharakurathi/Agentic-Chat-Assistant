"""Ingestion's ids, reuse, context wiring, budget and progress (tasks 2.5, 2.6).

Real Postgres (like test_rag_ingest.py, whose fixtures these share), with a
counting embedder in place of the local model: what matters here is *which*
texts get embedded, not the vectors.
"""

from __future__ import annotations

import hashlib
import uuid

import pytest
from app.models.assistant import Assistant, AssistantVersion, VersionStatus
from app.models.rag import Chunk, DataSource, DataSourceStatus, DataSourceType, Document
from app.models.usage import UsageEvent as UsageRow
from app.models.usage import UsageKind
from app.rag.contextualize import ContextResult, NullContextualizer
from app.rag.ingest import document_id_for, index_settings, ingest_data_source
from app.schemas.assistant_config import AssistantConfig, RagConfig
from app.services import manifest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.test_rag_ingest import assistant, pg  # noqa: F401 - fixtures

pytestmark = pytest.mark.integration


class _CountingEmbedder:
    """Deterministic vectors, and a record of every text it was asked for."""

    name = "counting-embedder"
    model = "counting-embedder"

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.texts.extend(texts)
        return [[float(len(t) % 7) + 0.5] + [0.0] * 1023 for t in texts]

    async def embed_query(self, text: str) -> list[float]:  # pragma: no cover
        return [1.0] + [0.0] * 1023


class _FakeContextualizer:
    name = "fake-haiku"
    enabled = True

    def __init__(self, estimate: float = 0.01) -> None:
        self.calls: list[list[str]] = []
        self._estimate = estimate

    def estimate_cost(self, document_text: str, chunks: list[str]) -> float:
        return self._estimate

    async def contextualize(self, document_text: str, chunks: list[str]) -> ContextResult:
        self.calls.append(chunks)
        return ContextResult(
            prefixes=[f"ctx {c[:10]}" for c in chunks],
            tokens_in=100 * len(chunks),
            tokens_out=10 * len(chunks),
            cost_usd=0.001 * len(chunks),
        )


LONG_TEXT = "\n\n".join(
    f"Section {i}. The warranty covers part {i} for {i + 1} years after purchase. " * 6
    for i in range(40)
)


async def _text_source(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    text: str = LONG_TEXT,
) -> DataSource:
    source = DataSource(
        assistant_id=assistant.id,
        org_id=assistant.org_id,
        type=DataSourceType.text,
        name="warranty",
        status=DataSourceStatus.pending,
        config={"text": text},
    )
    pg.add(source)
    await pg.commit()
    return source


async def _chunks(pg: AsyncSession, source: DataSource) -> list[Chunk]:  # noqa: F811
    document = await pg.scalar(select(Document).where(Document.data_source_id == source.id))
    assert document is not None
    return list(
        await pg.scalars(
            select(Chunk).where(Chunk.document_id == document.id).order_by(Chunk.ordinal)
        )
    )


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> _CountingEmbedder:
    e = _CountingEmbedder()
    monkeypatch.setattr("app.rag.ingest.get_embedder", lambda: e)
    return e


async def test_the_document_records_its_type_and_checksum(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
) -> None:
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)
    document = await pg.scalar(select(Document).where(Document.data_source_id == source.id))
    assert document is not None
    assert document.mime == "text/plain"
    assert document.checksum == hashlib.sha256(LONG_TEXT.encode()).hexdigest()
    assert document.index_settings == index_settings(RagConfig())
    assert document.id == document_id_for(source.id, document.checksum, document.index_settings)


async def test_reindexing_unchanged_content_keeps_ids_and_pays_nothing(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _FakeContextualizer()
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: ctx)
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)
    first = await _chunks(pg, source)
    embedded_first = len(embedder.texts)
    assert embedded_first == len(first) > 3
    assert all(c.context_prefix and c.context_prefix.startswith("ctx ") for c in first)

    await ingest_data_source(pg, source.id)
    second = await _chunks(pg, source)
    assert [c.id for c in second] == [c.id for c in first], "a citation still resolves"
    assert len(embedder.texts) == embedded_first, "nothing re-embedded"
    assert len(ctx.calls) == 1, "no context line re-written"
    assert [c.context_prefix for c in second] == [c.context_prefix for c in first]

    await pg.refresh(source)
    report = source.ingest_report or {}
    assert report["reused_embeddings"] == len(second)
    assert report["reused_context"] == len(second)
    assert report["embedded"] == 0
    assert report["cost_usd"] == 0


async def test_new_chunk_settings_leave_the_approved_copy_as_it_was(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
) -> None:
    """Regression: unchanged content, reindexed after the draft's chunk size
    changed, used to be re-cut in place under the live version (6 approved
    chunks became 36, the same document id, and no drift). Now the approved
    copy stays as it was and the draft gets a copy of its own."""
    aid, sid = assistant.id, (await _text_source(pg, assistant)).id
    await ingest_data_source(pg, sid)
    approved = await pg.scalar(select(Document.id).where(Document.data_source_id == sid))
    assert approved is not None
    approved_chunks = [c.id for c in await _chunks(pg, await pg.get(DataSource, sid))]

    cfg = AssistantConfig.model_validate({"rag": {"enabled": True}})
    owner = await pg.get(Assistant, aid)
    assert owner is not None
    v1 = AssistantVersion(
        assistant_id=aid,
        org_id=owner.org_id,
        version_number=1,
        graph={},
        config=cfg.model_dump(mode="json"),
        status=VersionStatus.approved,
    )
    pg.add(v1)
    await pg.flush()
    await manifest.record(pg, v1, cfg)
    owner.current_version_id = v1.id
    draft = cfg.model_copy(deep=True)
    draft.rag.chunking.max_tokens = 200
    owner.draft_config = draft.model_dump(mode="json")
    await pg.commit()
    v1_id = v1.id

    await ingest_data_source(pg, sid)
    pg.expire_all()
    kept = await pg.get(Document, approved)
    assert kept is not None and kept.superseded_at is not None, "kept beside the new copy"
    still = list(await pg.scalars(select(Chunk.id).where(Chunk.document_id == approved)))
    assert sorted(still) == sorted(approved_chunks), "the approved chunks, untouched"
    current = await pg.scalar(
        select(Document.id).where(Document.data_source_id == sid, Document.superseded_at.is_(None))
    )
    assert current is not None and current != approved
    recut = list(await pg.scalars(select(Chunk.id).where(Chunk.document_id == current)))
    assert len(recut) > len(approved_chunks), "the draft's copy is cut smaller"
    version = await pg.get(AssistantVersion, v1_id)
    assert version is not None and version.manifest is not None
    assert await manifest.check(pg, aid, version.manifest) == []


async def _approve_as_is(pg: AsyncSession, aid: uuid.UUID) -> uuid.UUID:  # noqa: F811
    """v1, approved on the knowledge as it is now, and live."""
    owner = await pg.get(Assistant, aid)
    assert owner is not None
    cfg = AssistantConfig.model_validate(owner.draft_config)
    version = AssistantVersion(
        assistant_id=aid,
        org_id=owner.org_id,
        version_number=1,
        graph={},
        config=cfg.model_dump(mode="json"),
        status=VersionStatus.approved,
    )
    pg.add(version)
    await pg.flush()
    await manifest.record(pg, version, cfg)
    owner.current_version_id = version.id
    await pg.commit()
    return version.id


async def _set_draft(pg: AsyncSession, aid: uuid.UUID, **rag: object) -> None:  # noqa: F811
    owner = await pg.get(Assistant, aid)
    assert owner is not None
    owner.draft_config = AssistantConfig.model_validate(
        {"rag": {"enabled": True, **rag}}
    ).model_dump(mode="json")
    await pg.commit()


async def _rows(pg: AsyncSession, document_id: uuid.UUID) -> list[tuple[uuid.UUID, str | None]]:  # noqa: F811
    pg.expire_all()
    rows = await pg.execute(
        select(Chunk.id, Chunk.context_prefix)
        .where(Chunk.document_id == document_id)
        .order_by(Chunk.ordinal)
    )
    return [(i, p) for i, p in rows.all()]


async def test_a_kept_copy_is_used_as_it_is_when_its_settings_come_back(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Notes on, approved; notes off, reindexed; notes on again. The copy v1
    uses is current again exactly as approved: not re-noted (a paid call
    whose text can differ), not re-embedded, the same ids. A rebuild used
    to take another copy's empty notes for the same chunk text."""
    ctx = _FakeContextualizer()
    monkeypatch.setattr(
        "app.rag.ingest.get_contextualizer",
        lambda on: ctx if on else NullContextualizer(),
    )
    aid, sid = assistant.id, (await _text_source(pg, assistant)).id
    await _set_draft(pg, aid, contextual_retrieval=True)
    await ingest_data_source(pg, sid)
    approved = await pg.scalar(select(Document.id).where(Document.data_source_id == sid))
    assert approved is not None
    as_approved = await _rows(pg, approved)
    assert all(p and p.startswith("ctx ") for _, p in as_approved)
    await _approve_as_is(pg, aid)

    # The server can't write notes for now (offline, or no key): a plain
    # reindex leaves the approved copy's notes alone rather than strip them.
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: NullContextualizer())
    await ingest_data_source(pg, sid)
    assert await _rows(pg, approved) == as_approved, "notes not stripped"
    monkeypatch.setattr(
        "app.rag.ingest.get_contextualizer",
        lambda on: ctx if on else NullContextualizer(),
    )

    await _set_draft(pg, aid, contextual_retrieval=False)
    await ingest_data_source(pg, sid)
    embedded_before = len(embedder.texts)
    await _set_draft(pg, aid, contextual_retrieval=True)
    await ingest_data_source(pg, sid)

    assert len(ctx.calls) == 1, "no note written again"
    assert len(embedder.texts) == embedded_before, "nothing embedded again"
    assert await _rows(pg, approved) == as_approved, "the approved copy, as it was"
    current = list(
        await pg.scalars(
            select(Document.id).where(
                Document.data_source_id == sid, Document.superseded_at.is_(None)
            )
        )
    )
    assert current == [approved], "current again; the copy nobody approved is gone"
    source = await pg.get(DataSource, sid)
    assert source is not None and source.status is DataSourceStatus.ready
    report = source.ingest_report or {}
    assert report["chunks"] == report["reused_embeddings"] == len(as_approved)
    assert report["reused_context"] == len(as_approved) and report["cost_usd"] == 0


async def test_a_document_indexed_before_settings_were_recorded_is_adopted(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Indexed before this change (no settings on it), approved, reindexed
    as it is: the same document and chunk ids, not a new copy. A new copy
    would show the admin "new content" and break chunk-id eval labels."""
    aid, sid = assistant.id, (await _text_source(pg, assistant)).id
    await _set_draft(pg, aid)
    # Indexed as before: the id of source and content only, no settings.
    monkeypatch.setattr(
        "app.rag.ingest.document_id_for",
        lambda source_id, checksum=None, settings=None: document_id_for(source_id, checksum),
    )
    await ingest_data_source(pg, sid)
    monkeypatch.setattr("app.rag.ingest.document_id_for", document_id_for)
    legacy = await pg.scalar(select(Document).where(Document.data_source_id == sid))
    assert legacy is not None and legacy.id == document_id_for(sid, legacy.checksum)
    legacy.index_settings = None
    await pg.commit()
    legacy_id = legacy.id
    chunk_ids = [i for i, _ in await _rows(pg, legacy_id)]
    await _approve_as_is(pg, aid)

    await ingest_data_source(pg, sid)
    documents = list(await pg.scalars(select(Document).where(Document.data_source_id == sid)))
    assert [d.id for d in documents] == [legacy_id], "one copy, the same one"
    assert documents[0].index_settings == index_settings(RagConfig(enabled=True)), "now recorded"
    assert [i for i, _ in await _rows(pg, legacy_id)] == chunk_ids

    # Cut differently, it isn't adopted: a copy of its own, the old one kept.
    await _set_draft(pg, aid, chunking={"max_tokens": 200})
    await ingest_data_source(pg, sid)
    current = await pg.scalar(
        select(Document.id).where(Document.data_source_id == sid, Document.superseded_at.is_(None))
    )
    assert current is not None and current != legacy_id
    assert [i for i, _ in await _rows(pg, legacy_id)] == chunk_ids, "kept as approved"


async def test_an_edit_re_embeds_only_what_changed(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
) -> None:
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)
    before = len(embedder.texts)
    total = len(await _chunks(pg, source))

    source.config = {"text": LONG_TEXT + "\n\nA new closing paragraph about returns."}
    await pg.commit()
    await ingest_data_source(pg, source.id)
    fresh = len(embedder.texts) - before
    assert 0 < fresh < total, f"re-embedded {fresh} of {total}"


async def test_an_edited_document_gets_fresh_context_even_for_unchanged_chunks(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A context line describes a chunk's place in *that* document; once the
    document changes, an identical chunk's old line may no longer be true."""
    ctx = _FakeContextualizer()
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: ctx)
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)
    total = len(await _chunks(pg, source))

    source.config = {"text": LONG_TEXT + "\n\nA new closing paragraph about returns."}
    await pg.commit()
    await ingest_data_source(pg, source.id)
    assert len(ctx.calls) == 2
    assert len(ctx.calls[1]) >= total


async def test_context_lines_are_written_stored_and_charged(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _FakeContextualizer()
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: ctx)
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)

    chunks = await _chunks(pg, source)
    assert chunks[0].context_prefix == f"ctx {chunks[0].content[:10]}"
    # The vector was made from prefix + content; the stored content is untouched.
    assert embedder.texts[0].startswith("ctx ")
    assert not chunks[0].content.startswith("ctx ")
    rows = list(
        await pg.scalars(
            select(UsageRow).where(
                UsageRow.assistant_id == assistant.id, UsageRow.model == "fake-haiku"
            )
        )
    )
    assert len(rows) == 1
    assert rows[0].kind == UsageKind.llm
    assert float(rows[0].cost_usd) == pytest.approx(0.001 * len(chunks))


async def test_over_budget_context_is_skipped_not_fatal(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _FakeContextualizer(estimate=5.0)
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: ctx)
    monkeypatch.setattr("app.rag.ingest.settings.ingest_context_budget_usd", 1.0)
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)

    await pg.refresh(source)
    assert source.status == DataSourceStatus.ready
    assert ctx.calls == []
    assert all(c.context_prefix is None for c in await _chunks(pg, source))
    skipped = (source.ingest_report or {})["context_skipped"]
    assert "over the $1.00 per-source budget" in skipped


async def test_progress_is_reported_stage_by_stage_and_cleared(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, int | None, int | None]] = []
    cleared: list[uuid.UUID] = []

    async def report(
        _id: uuid.UUID, stage: str, done: int | None = None, total: int | None = None
    ) -> None:
        seen.append((stage, done, total))

    async def clear(source_id: uuid.UUID) -> None:
        cleared.append(source_id)

    monkeypatch.setattr("app.rag.ingest.progress.report", report)
    monkeypatch.setattr("app.rag.ingest.progress.clear", clear)
    source = await _text_source(pg, assistant)
    await ingest_data_source(pg, source.id)

    stages = [s for s, _, _ in seen]
    assert stages[:2] == ["fetching", "chunking"]
    assert stages[-1] == "writing"
    embedding = [(d, t) for s, d, t in seen if s == "embedding"]
    assert embedding[0][0] == 0
    assert embedding[-1][0] == embedding[-1][1]
    assert embedding[-1][1] is not None and embedding[-1][1] > 0
    assert cleared == [source.id]


async def test_a_timed_out_ingest_does_not_stay_processing(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Arq stops a job at its timeout by cancelling it. Cancellation is not an
    Exception, so the source used to stay "processing" forever."""
    import asyncio

    from app.rag.ingest import STOPPED

    class _Slow(_CountingEmbedder):
        async def embed_documents(self, texts: list[str]) -> list[list[float]]:
            await asyncio.sleep(30)
            return []  # pragma: no cover

    monkeypatch.setattr("app.rag.ingest.get_embedder", _Slow)
    source = await _text_source(pg, assistant)
    source_id = source.id
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ingest_data_source(pg, source_id), timeout=1.0)

    fresh = await pg.get(DataSource, source_id)
    assert fresh is not None
    await pg.refresh(fresh)
    assert fresh.status == DataSourceStatus.error
    assert fresh.error == STOPPED


async def test_two_ingests_of_one_source_leave_one_current_copy(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reindex clicked while one runs: both found the same current copy,
    superseded it, and wrote their own, so two copies were current and both
    were searched. Now the second waits for the first, then replaces it."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from tests.test_rag_ingest import POSTGRES_URL

    class _SlowFirst(_CountingEmbedder):
        async def embed_documents(self, texts: list[str]) -> list[list[float]]:
            if any("first edit" in t for t in texts):
                await asyncio.sleep(1.0)  # the first job is still writing
            return await super().embed_documents(texts)

    monkeypatch.setattr("app.rag.ingest.get_embedder", _SlowFirst)
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: NullContextualizer())
    source = await _text_source(pg, assistant, "Refunds take 30 days. The first edit.")
    source_id = source.id

    engine = create_async_engine(POSTGRES_URL)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:

        async def ingest_as(text: str, after: float) -> None:
            await asyncio.sleep(after)
            async with sessions() as s:
                row = await s.get(DataSource, source_id)
                assert row is not None
                row.config = {"text": text}
                await s.commit()
                await ingest_data_source(s, source_id)

        await asyncio.gather(
            ingest_as("Refunds take 30 days. The first edit.", 0),
            ingest_as("Refunds take 45 days. The second edit.", 0.3),
        )
    finally:
        await engine.dispose()

    current = list(
        await pg.scalars(
            select(Document).where(
                Document.data_source_id == source_id, Document.superseded_at.is_(None)
            )
        )
    )
    assert len(current) == 1, "one current copy"
    newest = hashlib.sha256(b"Refunds take 45 days. The second edit.").hexdigest()
    assert current[0].checksum == newest, "the later edit's"


async def test_the_contradiction_check_pairs_passages_with_other_sources_only(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
) -> None:
    """Close passages of the assistant's other sources, current copies only:
    never its own passages, and never a copy kept only for an old version."""
    from datetime import UTC, datetime

    from app.rag import conflicts

    def vec(lead: float) -> list[float]:
        return [lead] + [0.01] * 1023

    async def source_with(
        name: str, text: str, lead: float, superseded: bool = False
    ) -> DataSource:
        source = DataSource(
            assistant_id=assistant.id, org_id=assistant.org_id, type=DataSourceType.text, name=name
        )
        pg.add(source)
        await pg.flush()
        doc = Document(
            data_source_id=source.id,
            assistant_id=assistant.id,
            org_id=assistant.org_id,
            title=name,
            superseded_at=datetime.now(UTC) if superseded else None,
        )
        pg.add(doc)
        await pg.flush()
        pg.add(
            Chunk(
                document_id=doc.id,
                assistant_id=assistant.id,
                org_id=assistant.org_id,
                ordinal=0,
                content=text,
                chunk_metadata={},
                embedding=vec(lead),
            )
        )
        await pg.flush()
        return source

    policy = await source_with("Refund policy", "Refunds take 30 days.", 1.0)
    await source_with("FAQ", "Refunds take 45 days.", 0.99)
    await source_with("Old FAQ", "Refunds take 60 days.", 0.995, superseded=True)
    await pg.commit()

    pairs = await conflicts._pairs(pg, policy)
    assert [(c.content, h.content, o.name) for c, h, o in pairs] == [
        ("Refunds take 30 days.", "Refunds take 45 days.", "FAQ")
    ]
