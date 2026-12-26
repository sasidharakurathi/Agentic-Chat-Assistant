"""Score retrieval for one labelled question (task 6.1).

Runs the real `retrieve()` for the question, with the assistant's own
retrieval settings, and compares what came back with the case's labels.

Labels name **sources** (by title or id) or **chunks** (by id). Sources are
what a builder can actually write down: they know "the refund policy
answers this", not which chunk ids the last reindex happened to produce.
With source labels the ranked list is the sources in the order their first
chunk appeared, so rank 1 means "the right document came first".

Two views of the same labels (KG-0, docs/research/knowledge-graphs.md
§3.11):

- **one search** (`score_retrieval`): the question, searched once with the
  assistant's settings. Recall, MRR and nDCG at `rerank_top_n`.
- **the whole answer** (`score_turn_retrieval`): every search the agent
  actually ran for it, plus what it cited. The agent searches several times
  for a question that joins two documents, so one search can miss what the
  answer found. Recall over everything it saw, without a cutoff.

Both say whether every labelled source was found (`all_required`): a
question that needs two documents is answered from one only by luck.
Both search what the version under test may search: its frozen documents
and its sources, as its kb_search would.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.caps_rag import search_config, search_scope
from app.evals.checks import tool_called
from app.evals.metrics import score_case
from app.models.rag import DataSource
from app.rag.retrieve import RetrievedChunk, retrieve
from app.schemas.assistant_config import RagRetrieval
from app.schemas.evals import EvalLabels


async def resolve_sources(
    session: AsyncSession, assistant_id: uuid.UUID, wanted: list[str]
) -> tuple[set[str], list[str]]:
    """Source ids for the labels, and the labels that matched nothing (a
    renamed or deleted source would otherwise score 0 forever and look like
    a retrieval bug)."""
    rows = (
        await session.execute(
            select(DataSource.id, DataSource.name).where(DataSource.assistant_id == assistant_id)
        )
    ).all()
    by_key: dict[str, str] = {}
    for source_id, name in rows:
        by_key[str(source_id)] = str(source_id)
        by_key.setdefault(name.casefold(), str(source_id))
    found: set[str] = set()
    unknown: list[str] = []
    for label in wanted:
        hit = by_key.get(label) or by_key.get(label.casefold())
        if hit is None:
            unknown.append(label)
        else:
            found.add(hit)
    return found, unknown


def ranked_sources(hits: list[RetrievedChunk]) -> list[str]:
    """Each source once, where its best chunk ranked."""
    seen: dict[str, None] = {}
    for hit in hits:
        if hit.data_source_id is not None:
            seen.setdefault(str(hit.data_source_id), None)
    return list(seen)


async def _gold(
    session: AsyncSession, assistant_id: uuid.UUID, labels: EvalLabels
) -> tuple[str, set[str], list[str]]:
    """What the labels mean: ("chunk" or "source", the ids to find, labels
    that matched no source). Chunk ids win when a case has both."""
    if labels.relevant_chunk_ids:
        return "chunk", set(labels.relevant_chunk_ids), []
    gold, unknown = await resolve_sources(session, assistant_id, labels.relevant_sources)
    return "source", gold, unknown


def _ranked(level: str, hits: list[RetrievedChunk]) -> list[str]:
    return [str(h.chunk_id) for h in hits] if level == "chunk" else ranked_sources(hits)


async def score_retrieval(
    session: AsyncSession,
    *,
    assistant_id: uuid.UUID,
    question: str,
    labels: EvalLabels,
    config: RagRetrieval,
    source_ids: list[uuid.UUID] | None = None,
    documents: Collection[uuid.UUID] | None = None,
) -> dict[str, Any] | None:
    """The case's retrieval scores for one search of the question, or None
    when it has no labels. `source_ids` and `documents`: what the version
    under test may search (see `retrieve`)."""
    if not labels.any:
        return None
    hits = await retrieve(
        session,
        assistant_id=assistant_id,
        query=question,
        config=config,
        source_ids=source_ids,
        documents=documents,
    )
    level, gold, unknown = await _gold(session, assistant_id, labels)
    k = config.rerank_top_n
    ranked = _ranked(level, hits)
    scored = score_case("", ranked, gold, k)
    return {
        "level": level,
        "k": k,
        "recall": round(scored.recall_at_k, 4),
        "reciprocal_rank": round(scored.reciprocal_rank, 4),
        "ndcg": round(scored.ndcg_at_k, 4),
        "hit": scored.hit,
        "all_required": bool(gold) and gold <= set(ranked[:k]),
        "retrieved": scored.retrieved,
        "relevant": scored.relevant,
        "unknown_labels": unknown,
    }


def searches_of(calls: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The input of each kb_search that ran, in order: a refused or failed
    call returned nothing, so it found nothing."""
    return [
        dict(c.get("input") or {})
        for c in calls
        if tool_called("kb_search", [str(c.get("name", ""))]) and c.get("status") == "success"
    ]


async def score_turn_retrieval(
    session: AsyncSession,
    *,
    assistant_id: uuid.UUID,
    labels: EvalLabels,
    config: RagRetrieval,
    searches: list[dict[str, Any]],
    cited: Iterable[tuple[str, str | None]] = (),
    source_ids: list[uuid.UUID] | None = None,
    documents: Collection[uuid.UUID] | None = None,
) -> dict[str, Any] | None:
    """Retrieval over the whole answer: what every search the agent ran
    returned, and what it cited (`cited`: (chunk id, source id) pairs). None
    when the case has no labels.

    Each search is run again with the arguments the agent gave it, under the
    same rules its kb_search applied: what a stored tool result shows is cut
    at 8,000 characters, and would drop the later results of a long one."""
    if not labels.any:
        return None
    hits: list[RetrievedChunk] = []
    for args in searches:
        query = str(args.get("query", "")).strip()
        scope = search_scope(args.get("source_ids"), source_ids)
        if not query or isinstance(scope, str):
            continue  # kb_search refused it, so it returned nothing
        hits += await retrieve(
            session,
            assistant_id=assistant_id,
            query=query,
            config=search_config(config, args),
            source_ids=scope,
            documents=documents,
        )
    level, gold, unknown = await _gold(session, assistant_id, labels)
    seen = set(_ranked(level, hits))
    seen |= {key for chunk, source in cited if (key := chunk if level == "chunk" else source)}
    found = gold & seen
    return {
        "level": level,
        "searches": len(searches),
        "recall": round(len(found) / len(gold), 4) if gold else 0.0,
        "all_required": bool(gold) and found == gold,
        "hit": bool(found),
        "found": len(found),
        "relevant": len(gold),
        "unknown_labels": unknown,
    }


__all__ = [
    "ranked_sources",
    "resolve_sources",
    "score_retrieval",
    "score_turn_retrieval",
    "searches_of",
]
