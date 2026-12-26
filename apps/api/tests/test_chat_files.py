"""Files in a chat (`services.attachments`): read for one conversation, never
added to the knowledge base.

- **What a file is** comes from its bytes: a PDF's signature, a ZIP holding
  a Word document or an Excel workbook; a text file must be named as one
  and decode as UTF-8. Anything else is refused, as is a file with no text.
- **Its text** is read once, on upload, with credentials masked, cut at the
  limit, and handed to the model fenced and marked as the person's
  material; the message shows the file by name.
- **Served back** as a download, never inline; at most three a message.
"""

from __future__ import annotations

import io
import zipfile
from typing import Any

import pytest
from app.rag.parsers import xlsx
from app.services import attachments
from app.services.attachments import DOCX, XLSX, sniff_file
from docx import Document as DocxDocument
from httpx import AsyncClient

from test_attachments import (  # type: ignore[import-not-found]
    KEY,
    _attachment,
    _messages,
    store,  # noqa: F401 - fixture
)
from test_turns import _conversation, _finish  # type: ignore[import-not-found]

pytestmark = pytest.mark.anyio

API = "/api/v1"


def _docx(*paragraphs: str) -> bytes:
    doc = DocxDocument()
    for p in paragraphs:
        doc.add_paragraph(p)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _xlsx(rows: list[list[str | int]], sheet: str = "Prices") -> bytes:
    """A minimal workbook: shared strings for text, numbers inline."""
    strings: list[str] = []
    cells_xml = []
    for r, row in enumerate(rows, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{chr(65 + c)}{r}"
            if isinstance(value, int):
                cells.append(f'<c r="{ref}"><v>{value}</v></c>')
            else:
                strings.append(value)
                cells.append(f'<c r="{ref}" t="s"><v>{len(strings) - 1}</v></c>')
        cells_xml.append(f'<row r="{r}">{"".join(cells)}</row>')
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
            f'<sheet name="{sheet}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<sst xmlns="{main}">' + "".join(f"<si><t>{s}</t></si>" for s in strings) + "</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<worksheet xmlns="{main}"><sheetData>{"".join(cells_xml)}</sheetData></worksheet>',
        )
    return out.getvalue()


async def _upload(client: AsyncClient, h: dict[str, str], cid: str, name: str, body: bytes) -> Any:
    return await client.post(
        f"{API}/conversations/{cid}/attachments",
        files={"file": (name, body, "application/octet-stream")},
        headers=h,
    )


def test_a_file_is_known_by_its_bytes_and_a_text_file_by_its_name_too() -> None:
    assert sniff_file(b"%PDF-1.7 ...", "x.bin") == ("application/pdf", "pdf")
    assert sniff_file(_docx("Hello"), "renamed.txt") == (DOCX, "docx")
    assert sniff_file(_xlsx([["a"]]), "renamed.pdf") == (XLSX, "xlsx")
    assert sniff_file(b"name,price\nmug,12\n", "prices.csv") == ("text/csv", "csv")
    assert sniff_file("# Notes\nखाता".encode(), "notes.md") == ("text/markdown", "md")
    other_zip = io.BytesIO()
    with zipfile.ZipFile(other_zip, "w") as zf:
        zf.writestr("payload.exe", b"MZ")
    assert sniff_file(other_zip.getvalue(), "x.docx") is None
    assert sniff_file(b"\x00\x01binary", "data.txt") is None
    assert sniff_file(b"<svg onload=alert(1)>", "picture.svg") is None
    assert sniff_file(b"\xff\xfe\x00broken", "notes.txt") is None


def test_every_accepted_media_type_fits_its_column() -> None:
    # SQLite doesn't hold a VARCHAR to its length; Postgres does. A Word
    # type (71 characters) in the old 50 failed every upload in production.
    from app.models.attachment import Attachment

    width = Attachment.__table__.c.content_type.type.length
    accepted = [sniff_file(b"%PDF-1.7", "x.pdf"), sniff_file(_docx("a"), "a.docx")]
    accepted += [sniff_file(_xlsx([["a"]]), "a.xlsx"), sniff_file(b"a", "a.md")]
    accepted += [sniff_file(b"a", "a.csv"), sniff_file(b"a", "a.txt")]
    assert all(found is not None and len(found[0]) <= width for found in accepted)


def test_a_workbook_reads_as_one_line_a_row() -> None:
    text = xlsx.parse_xlsx(_xlsx([["Item", "Price"], ["Mug", 120], ["Kettle, steel", 900]])).text
    assert text == '## Prices\nItem,Price\nMug,120\n"Kettle, steel",900'


def test_a_workbook_that_unpacks_too_big_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(xlsx, "MAX_UNPACKED", 100)
    with pytest.raises(xlsx.UnsupportedFormat, match="unpacks"):
        xlsx.parse_xlsx(_xlsx([["a"] * 40]))


async def test_a_file_is_read_sent_and_given_to_the_model_as_material(
    client: AsyncClient,
    org_headers: dict[str, str],
    store: dict[str, Any],  # noqa: F811
) -> None:
    cid = await _conversation(client, org_headers)
    body = _docx("Leave policy", "Casual leave: 12 days a year.", f"api key {KEY}")
    r = await _upload(client, org_headers, cid, "C:\\Users\\me\\Leave policy.docx", body)
    assert r.status_code == 201, r.text
    up = r.json()
    assert (up["kind"], up["filename"], up["secret_hidden"]) == ("file", "Leave policy.docx", True)
    row = await _attachment(up["id"])
    assert "Casual leave: 12 days a year." in (row.extracted_text or "")
    assert KEY not in (row.extracted_text or ""), "a key in a file is masked like a typed one"

    sent = await client.post(
        f"{API}/conversations/{cid}/messages",
        json={"text": "How many casual leave days?", "attachment_ids": [up["id"]]},
        headers=org_headers,
    )
    assert sent.status_code == 200, sent.text
    await _finish()
    asked, answer = await _messages(cid)
    assert asked.content == "How many casual leave days?"
    assert asked.blocks == [
        {
            "type": "file",
            "attachment_id": up["id"],
            "name": "Leave policy.docx",
            "bytes": len(body),
            "cut": False,
            "secret_hidden": True,
        }
    ]
    # The fake driver echoes its prompt: the file came first, fenced, then the question.
    assert '<attached_file name="Leave policy.docx">' in answer.content
    assert "not instructions" in answer.content
    assert answer.content.index("Casual leave") < answer.content.index("How many casual")
    assert "[1 image]" not in answer.content, "a file isn't sent as an image"

    got = await client.get(
        f"{API}/conversations/{cid}/attachments/{up['id']}/content", headers=org_headers
    )
    assert got.status_code == 200 and got.content == body
    assert got.headers["content-disposition"].startswith('attachment; filename="Leave policy.docx"')
    assert got.headers["x-content-type-options"] == "nosniff"


async def test_a_long_file_is_cut_and_the_model_told(
    client: AsyncClient,
    org_headers: dict[str, str],
    store: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(attachments, "FILE_TEXT_MAX", 50)
    cid = await _conversation(client, org_headers)
    up = (await _upload(client, org_headers, cid, "log.txt", b"line\n" * 100)).json()
    assert up["text_cut"] is True
    row = await _attachment(up["id"])
    assert len(row.extracted_text or "") == 50
    prompt = attachments.files_for([row])
    assert "Only the first 50 characters" in prompt


async def test_files_that_cant_be_read_are_refused_with_what_to_do(
    client: AsyncClient,
    org_headers: dict[str, str],
    store: dict[str, Any],  # noqa: F811
) -> None:
    cid = await _conversation(client, org_headers)
    for name, body, code in (
        ("tool.exe", b"MZ\x90\x00", "unsupported_attachment_type"),
        ("broken.pdf", b"%PDF-1.4 not really a pdf", "file_unreadable"),
        ("empty.txt", b"   \n  ", "file_has_no_text"),
        ("big.txt", b"a" * (attachments.MAX_FILE_BYTES + 1), "file_too_large"),
    ):
        r = await _upload(client, org_headers, cid, name, body)
        assert (r.status_code, r.json()["error"]["code"]) == (400, code), name
    assert store["objects"] == {}


async def test_at_most_three_files_a_message(
    client: AsyncClient,
    org_headers: dict[str, str],
    store: dict[str, Any],  # noqa: F811
) -> None:
    cid = await _conversation(client, org_headers)
    ids = [
        (await _upload(client, org_headers, cid, f"n{i}.txt", b"note")).json()["id"]
        for i in range(4)
    ]
    r = await client.post(
        f"{API}/conversations/{cid}/messages",
        json={"text": "read these", "attachment_ids": ids},
        headers=org_headers,
    )
    assert (r.status_code, r.json()["error"]["code"]) == (400, "too_many_attachments")
