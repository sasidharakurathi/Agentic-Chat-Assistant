"""A library item's copies share what indexing paid for (`services.library`,
`rag.ingest`), on Postgres.

The second assistant's copy of the same document embeds nothing and writes
no context notes: it reuses the first copy's, under the same checks a
source's own earlier copy is reused with. A copy of a different document
reuses nothing.
"""

from __future__ import annotations

import uuid

import pytest
from app.models.assistant import Assistant, AssistantStatus
from app.models.library import LibrarySource
from app.models.rag import DataSource, DataSourceStatus, DataSourceType
from app.rag.ingest import ingest_data_source
from sqlalchemy.ext.asyncio import AsyncSession
from tests.test_rag_ingest import assistant, pg  # noqa: F401 - fixtures
from tests.test_rag_ingest_reuse import (
    LONG_TEXT,
    _CountingEmbedder,
    _FakeContextualizer,
    embedder,  # noqa: F401 - fixture
)

pytestmark = pytest.mark.integration


async def _copy(
    pg: AsyncSession,  # noqa: F811
    owner: Assistant,
    item: LibrarySource,
) -> DataSource:
    source = DataSource(
        assistant_id=owner.id,
        org_id=owner.org_id,
        type=item.type,
        name=item.name,
        status=DataSourceStatus.pending,
        config=dict(item.config),
        library_source_id=item.id,
    )
    pg.add(source)
    await pg.commit()
    return source


async def test_a_second_copy_reuses_its_siblings_embeddings_and_notes(
    pg: AsyncSession,  # noqa: F811
    assistant: Assistant,  # noqa: F811
    embedder: _CountingEmbedder,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _FakeContextualizer()
    monkeypatch.setattr("app.rag.ingest.get_contextualizer", lambda _on: ctx)
    second = Assistant(
        org_id=assistant.org_id,
        name="Second",
        slug=f"second-{uuid.uuid4().hex[:8]}",
        status=AssistantStatus.draft,
    )
    item = LibrarySource(
        org_id=assistant.org_id,
        type=DataSourceType.text,
        name="Warranty",
        config={"text": LONG_TEXT},
        everyone=True,
        group_ids=[],
    )
    pg.add_all([second, item])
    await pg.commit()

    first = await _copy(pg, assistant, item)
    await ingest_data_source(pg, first.id)
    paid = len(embedder.texts)
    notes = sum(len(c) for c in ctx.calls)
    assert paid > 1 and notes == paid

    other = await _copy(pg, second, item)
    await ingest_data_source(pg, other.id)
    await pg.refresh(other)
    report = other.ingest_report or {}
    assert other.status is DataSourceStatus.ready
    assert len(embedder.texts) == paid, "nothing embedded again"
    assert sum(len(c) for c in ctx.calls) == notes, "no note written again"
    assert report["reused_embeddings"] == report["chunks"] == paid
    assert report["reused_context"] == paid

    # A different document, also in the library: nothing to reuse.
    unrelated = LibrarySource(
        org_id=assistant.org_id,
        type=DataSourceType.text,
        name="Returns",
        config={"text": LONG_TEXT.replace("warranty", "returns policy")},
        everyone=True,
        group_ids=[],
    )
    pg.add(unrelated)
    await pg.commit()
    fresh = await _copy(pg, second, unrelated)
    await ingest_data_source(pg, fresh.id)
    assert len(embedder.texts) > paid
