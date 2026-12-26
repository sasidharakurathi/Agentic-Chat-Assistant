"""The organisation's knowledge library (`services.library`).

- **Items and copies**: builders add to the library; attaching an item to an
  assistant makes a linked copy there, indexed like any source; once an
  assistant.
- **In step**: renaming, access, owner and review on the item change every
  copy; reindexing it reindexes them all.
- **Read-only copies**: a copy's access and owner are changed in the
  library; marking a copy reviewed reviews the item.
- **Deleting**: refused while an assistant uses the item; removing a copy
  never deletes the item's file.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from app.db.session import get_sessionmaker
from app.mail import backends
from app.models.library import LibrarySource
from app.models.rag import DataSource
from app.services import library, source_reviews
from httpx import AsyncClient
from sqlalchemy import select

from test_audiences import Org, _org  # type: ignore[import-not-found]
from test_knowledge_groups import queued  # type: ignore[import-not-found]  # noqa: F401

pytestmark = pytest.mark.anyio

API = "/api/v1"
TEXT = {"type": "text", "name": "Holiday list 2027", "text": "Diwali: 8 November. Holi: 4 March."}


@pytest.fixture
async def org(client: AsyncClient) -> Org:
    return await _org(client)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    objects: dict[str, bytes] = {}
    deleted: list[str] = []

    async def put(key: str, body: bytes, content_type: str) -> None:
        objects[key] = body

    async def delete(key: str) -> None:
        deleted.append(key)
        objects.pop(key, None)

    monkeypatch.setattr("app.services.library.put_object", put)
    monkeypatch.setattr("app.services.library.delete_object", delete)
    monkeypatch.setattr("app.services.data_sources.delete_object", delete)
    monkeypatch.setattr("app.services.assistants.delete_object", delete)
    return {"objects": objects, "deleted": deleted}


async def _assistant(client: AsyncClient, org: Org, name: str) -> str:
    r = await client.post(f"{API}/assistants", json={"name": name}, headers=org.h("builder"))
    return str(r.json()["id"])


async def _copies(item_id: str) -> list[DataSource]:
    async with get_sessionmaker()() as s:
        return list(
            await s.scalars(
                select(DataSource).where(DataSource.library_source_id == uuid.UUID(item_id))
            )
        )


async def test_an_item_is_kept_once_and_copied_to_each_assistant(
    client: AsyncClient,
    org: Org,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    r = await client.post(f"{API}/library", json=TEXT, headers=org.h("builder"))
    assert r.status_code == 201, r.text
    item = r.json()
    assert (item["name"], item["used_by"], item["can_edit"]) == ("Holiday list 2027", [], True)
    nope = await client.get(f"{API}/library", headers=org.h("emp1"))
    assert nope.status_code == 403, "the Studio's, not Chat's"

    desk, hr = await _assistant(client, org, "Desk"), await _assistant(client, org, "HR")
    for aid in (desk, hr):
        made = await client.post(
            f"{API}/assistants/{aid}/library/{item['id']}", headers=org.h("builder")
        )
        assert made.status_code == 201, made.text
        assert made.json()["library_source_id"] == item["id"]
        assert made.json()["name"] == "Holiday list 2027"
    twice = await client.post(
        f"{API}/assistants/{desk}/library/{item['id']}", headers=org.h("builder")
    )
    assert twice.status_code == 409
    copies = await _copies(item["id"])
    assert len(copies) == 2 and all(c.id in queued for c in copies)
    assert all((c.config or {}).get("text") == TEXT["text"] for c in copies)
    listed = (await client.get(f"{API}/library", headers=org.h("owner"))).json()
    assert sorted(u["assistant_name"] for u in listed[0]["used_by"]) == ["Desk", "HR"]

    # Only an assistant's editors attach to it.
    other = await client.post(
        f"{API}/assistants/{desk}/library/{item['id']}", headers=org.h("builder2")
    )
    assert other.status_code == 403


async def test_changes_on_the_item_reach_every_copy(
    client: AsyncClient,
    org: Org,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    item = (await client.post(f"{API}/library", json=TEXT, headers=org.h("builder"))).json()
    desk, hr = await _assistant(client, org, "Desk"), await _assistant(client, org, "HR")
    for aid in (desk, hr):
        await client.post(f"{API}/assistants/{aid}/library/{item['id']}", headers=org.h("builder"))
    h = org.h("builder")
    base = f"{API}/library/{item['id']}"
    assert (await client.patch(base, json={"name": "Holidays"}, headers=h)).status_code == 200
    access = await client.put(
        f"{base}/access", json={"everyone": False, "group_ids": [org.group_id]}, headers=h
    )
    assert access.status_code == 200, access.text
    owner = await client.put(
        f"{base}/stewardship",
        json={"owner_user_id": org.people["emp1"].user_id, "review_every_days": 90},
        headers=h,
    )
    assert owner.status_code == 200, owner.text
    for c in await _copies(item["id"]):
        assert (c.name, c.everyone, c.group_ids) == ("Holidays", False, [org.group_id])
        assert (str(c.owner_user_id), c.review_every_days) == (org.people["emp1"].user_id, 90)

    queued.clear()
    again = await client.post(f"{base}:reindex", headers=h)
    assert again.json() == {"queued": 2} and len(queued) == 2

    # A copy is read-only on its assistant: the item decides.
    (copy, *_) = await _copies(item["id"])
    aid = str(copy.assistant_id)
    for path, body in (
        ("access", {"everyone": True, "group_ids": []}),
        ("stewardship", {"owner_user_id": None, "review_every_days": None}),
    ):
        r = await client.put(
            f"{API}/assistants/{aid}/data-sources/{copy.id}/{path}", json=body, headers=h
        )
        assert (r.status_code, r.json()["error"]["code"]) == (409, "library_copy"), path
    # Marking the copy reviewed reviews the item, and every copy with it.
    reviewed = await client.post(f"{base}:reviewed", headers=org.h("emp1"))
    assert reviewed.status_code == 403, "emp1 owns it, but isn't a builder: the Studio's route"
    by_owner = await client.post(
        f"{API}/assistants/{aid}/data-sources/{copy.id}:reviewed", headers=org.h("builder")
    )
    assert by_owner.status_code == 200, by_owner.text
    async with get_sessionmaker()() as s:
        lib = await s.get(LibrarySource, uuid.UUID(item["id"]))
        assert lib is not None and lib.reviewed_at is not None
    assert all(c.reviewed_at is not None for c in await _copies(item["id"]))


async def test_an_item_in_use_isnt_deleted_and_a_copy_never_takes_its_file(
    client: AsyncClient,
    org: Org,
    queued: list[uuid.UUID],  # noqa: F811
    store: dict[str, Any],
) -> None:
    h = org.h("builder")
    up = await client.post(
        f"{API}/library/upload",
        files={"file": ("handbook.md", b"# Handbook\nLeave: 12 days.", "text/markdown")},
        headers=h,
    )
    assert up.status_code == 201, up.text
    item = up.json()
    desk = await _assistant(client, org, "Desk")
    copy = (await client.post(f"{API}/assistants/{desk}/library/{item['id']}", headers=h)).json()

    used = await client.delete(f"{API}/library/{item['id']}", headers=h)
    assert (used.status_code, used.json()["error"]["code"]) == (409, "library_item_in_use")
    assert "Desk" in used.json()["error"]["message"]
    gone = await client.delete(f"{API}/assistants/{desk}/data-sources/{copy['id']}", headers=h)
    assert gone.status_code == 200, gone.text
    assert store["deleted"] == [], "the file is the item's"
    done = await client.delete(f"{API}/library/{item['id']}", headers=h)
    assert done.status_code == 204
    assert len(store["deleted"]) == 1 and store["objects"] == {}

    # Someone who neither added nor owns it, and isn't an admin, can't change it.
    other = (await client.post(f"{API}/library", json=TEXT, headers=h)).json()
    r = await client.patch(
        f"{API}/library/{other['id']}", json={"name": "x"}, headers=org.h("builder2")
    )
    assert (r.status_code, r.json()["error"]["code"]) == (403, "not_library_manager")
    admin = await client.patch(
        f"{API}/library/{other['id']}", json={"name": "y"}, headers=org.h("owner")
    )
    assert admin.status_code == 200


async def test_deleting_an_assistant_leaves_the_items_file(
    client: AsyncClient,
    org: Org,
    queued: list[uuid.UUID],  # noqa: F811
    store: dict[str, Any],
) -> None:
    h = org.h("builder")
    item = (
        await client.post(
            f"{API}/library/upload",
            files={"file": ("handbook.md", b"# Handbook", "text/markdown")},
            headers=h,
        )
    ).json()
    desk = await _assistant(client, org, "Desk")
    await client.post(f"{API}/assistants/{desk}/library/{item['id']}", headers=h)
    gone = await client.delete(f"{API}/assistants/{desk}", headers=h)
    assert gone.status_code == 200, gone.text
    assert store["deleted"] == [] and len(store["objects"]) == 1


async def test_a_due_review_is_told_once_for_the_item_not_per_copy(
    client: AsyncClient,
    org: Org,
    queued: list[uuid.UUID],  # noqa: F811
) -> None:
    backends.outbox.clear()
    h = org.h("builder")
    item = (await client.post(f"{API}/library", json=TEXT, headers=h)).json()
    for name in ("Desk", "HR"):
        aid = await _assistant(client, org, name)
        await client.post(f"{API}/assistants/{aid}/library/{item['id']}", headers=h)
    await client.put(
        f"{API}/library/{item['id']}/stewardship",
        json={"owner_user_id": org.people["emp1"].user_id, "review_every_days": 1},
        headers=h,
    )
    later = datetime.now(UTC) + timedelta(days=3)
    async with get_sessionmaker()() as s:
        assert await source_reviews.notify_due(s, now=later) == 0, "copies are told nothing"
        assert await library.notify_due(s, now=later) == 1
    async with get_sessionmaker()() as s:
        assert await library.notify_due(s, now=later) == 0, "once a cycle"
    mails = [m for m in backends.outbox if m.kind == "library_review_due"]
    assert len(mails) == 1 and "/library" in mails[0].text
