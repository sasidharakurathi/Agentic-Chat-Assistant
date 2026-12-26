"""What changed in the knowledge, on the approval card
(`services.knowledge_diff`): an approver sees the sources added, removed and
edited since the live version, and an edited one's text as a diff, not just
"the knowledge drifted"."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.models.rag import Chunk, DataSource, Document
from app.services import knowledge_diff
from httpx import AsyncClient
from tests.versions import go_live, submit

from test_frozen_versions import _assistant, _index, _source  # type: ignore[import-not-found]

pytestmark = pytest.mark.anyio

API = "/api/v1"


async def test_a_documents_text_is_put_back_together_from_overlapping_passages(
    client: AsyncClient, org_headers: dict[str, str]
) -> None:
    aid = await _assistant(client, org_headers, rag={"enabled": True})
    sid = await _source(client, org_headers, aid)
    text = "Refunds take 30 days.\n\nThe returns form is checked within 2 days."
    async with get_sessionmaker()() as s:
        source = await s.get(DataSource, uuid.UUID(sid))
        assert source is not None
        doc = Document(
            data_source_id=source.id,
            assistant_id=source.assistant_id,
            org_id=source.org_id,
            title="Policy",
        )
        s.add(doc)
        await s.flush()
        # Two passages that overlap ("The returns"), as chunking leaves them.
        for n, (start, end) in enumerate([(0, 34), (23, len(text))]):
            s.add(
                Chunk(
                    document_id=doc.id,
                    assistant_id=source.assistant_id,
                    org_id=source.org_id,
                    ordinal=n,
                    content=text[start:end],
                    chunk_metadata={"start": start, "end": end},
                )
            )
        await s.commit()
        assert await knowledge_diff.document_text(s, doc.id) == text
        assert await knowledge_diff.document_text(s, uuid.uuid4()) is None


async def _evidence(client: AsyncClient, h: dict[str, str], aid: str, n: int) -> dict[str, Any]:
    r = await client.get(f"{API}/assistants/{aid}/versions/{n}/evidence", headers=h)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def test_the_approval_card_shows_what_changed_in_the_knowledge(
    client: AsyncClient, org_headers: dict[str, str]
) -> None:
    h = org_headers
    aid = await _assistant(client, h, rag={"enabled": True})
    policy = await _source(client, h, aid, "Refund policy")
    faq = await _source(client, h, aid, "Old FAQ")
    await _index(policy, "Refunds take 14 days to arrive.\nKeep the receipt.")
    await _index(faq, "Ask in store.")
    await go_live(client, aid, h)  # version 1, live

    first = await _evidence(client, h, aid, 1)
    assert {c["name"]: c["change"] for c in first["knowledge_changes"]} == {
        "Old FAQ": "added",
        "Refund policy": "added",
    }, "nothing was live before it"

    # Version 2: the policy edited, the FAQ removed, a returns form added.
    await _index(policy, "Refunds take 30 days to arrive.\nKeep the receipt.")
    form = await _source(client, h, aid, "Returns form")
    await _index(form, "Raise an RMA number first.")
    # The live version answers from the FAQ, so it can't be deleted yet:
    # the next version leaves it out.
    cfg = (await client.get(f"{API}/assistants/{aid}", headers=h)).json()["draft_config"]
    cfg["rag"]["source_ids"] = [policy, form]
    r = await client.put(f"{API}/assistants/{aid}/draft-config", json=cfg, headers=h)
    assert r.status_code == 200, r.text
    await submit(client, aid, h, "Version 2")

    second = await _evidence(client, h, aid, 2)
    assert second["compared_with"] == 1
    changes = {c["name"]: c for c in second["knowledge_changes"]}
    assert {n: c["change"] for n, c in changes.items()} == {
        "Old FAQ": "removed",
        "Refund policy": "edited",
        "Returns form": "added",
    }
    edited = changes["Refund policy"]
    assert "-Refunds take 14 days to arrive." in edited["diff"]
    assert "+Refunds take 30 days to arrive." in edited["diff"]
    assert " Keep the receipt." in edited["diff"], "context around the edit"
    assert (edited["lines_added"], edited["lines_removed"]) == (1, 1)


async def test_the_same_text_indexed_again_is_a_recut_not_an_edit(
    client: AsyncClient, org_headers: dict[str, str]
) -> None:
    h = org_headers
    aid = await _assistant(client, h, rag={"enabled": True})
    sid = await _source(client, h, aid, "Policy")
    await _index(sid, "Refunds take 14 days.")
    await go_live(client, aid, h)
    await _index(sid, "Refunds take 14 days.", settings="cut-2")
    await submit(client, aid, h, "New chunk size")
    (change,) = (await _evidence(client, h, aid, 2))["knowledge_changes"]
    assert (change["change"], change["diff"]) == ("recut", [])
