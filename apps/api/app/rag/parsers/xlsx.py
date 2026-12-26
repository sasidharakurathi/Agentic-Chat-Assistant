"""Excel workbooks (.xlsx) as text: each sheet as CSV-like lines.

Read with the standard library (the file is a ZIP of XML parts), so no
spreadsheet package joins the image for one format. Values are what Excel
last saved: a formula's cached result, a date as Excel's serial number.

Untrusted input, so: the parts read are named, never globbed; their
unpacked size is checked against `MAX_UNPACKED` before anything is read
(a ZIP bomb stops there); and reading stops at `MAX_CELLS`.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from xml.etree import ElementTree as ET

from app.rag.parsers.base import ParsedDocument, UnsupportedFormat

_NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}
#: The most a workbook may unpack to.
MAX_UNPACKED = 100 * 1024 * 1024
#: Cells read across all sheets; past that, the rest is left out.
MAX_CELLS = 200_000


def _col(ref: str) -> int:
    """A cell reference's column, from 0: "C7" -> 2."""
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return max(n - 1, 0)


def _text(node: ET.Element | None) -> str:
    """Every <t> under a node: a shared string can be split into runs."""
    if node is None:
        return ""
    return "".join(t.text or "" for t in node.iter(f"{{{_NS['m']}}}t"))


def _quote(value: str) -> str:
    if any(c in value for c in ',"\n'):
        return '"' + value.replace('"', '""') + '"'
    return value


def _sheets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """(sheet name, part path) in the workbook's own order."""
    book = ET.fromstring(zf.read("xl/workbook.xml"))
    rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target", "") for r in rels.findall("rel:Relationship", _NS)}
    out = []
    for sheet in book.iterfind("m:sheets/m:sheet", _NS):
        target = targets.get(sheet.get(f"{{{_NS['r']}}}id"), "")
        if not target:
            continue
        path = target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target)
        out.append((sheet.get("name", "Sheet"), posixpath.normpath(path)))
    return out


def _value(c: ET.Element, shared: list[str]) -> str:
    """One cell as text: a shared or inline string, a boolean, or the value
    as saved (a number, a formula's cached result)."""
    kind = c.get("t", "n")
    if kind == "inlineStr":
        return _text(c.find("m:is", _NS))
    v = c.find("m:v", _NS)
    raw = (v.text or "") if v is not None else ""
    if kind == "s":
        index = int(raw) if raw.isdigit() else -1
        return shared[index] if 0 <= index < len(shared) else ""
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    return raw


def _sheet_lines(root: ET.Element, shared: list[str], room: int) -> tuple[list[str], int]:
    """A sheet's rows as CSV-like lines, and how many cells were read (at
    most about `room`)."""
    lines: list[str] = []
    cells = 0
    for row in root.iterfind("m:sheetData/m:row", _NS):
        values: dict[int, str] = {}
        for c in row.iterfind("m:c", _NS):
            if value := _value(c, shared):
                values[_col(c.get("r", ""))] = value
            cells += 1
        if values:
            width = max(values) + 1
            lines.append(",".join(_quote(values.get(i, "")) for i in range(width)))
        if cells >= room:
            break
    return lines, cells


def parse_xlsx(content: bytes) -> ParsedDocument:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise UnsupportedFormat("not an Excel workbook") from exc
    with zf:
        if sum(i.file_size for i in zf.infolist()) > MAX_UNPACKED:
            raise UnsupportedFormat("the workbook unpacks to more than 100 MB")
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
            raise UnsupportedFormat("not an Excel workbook")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            shared = [_text(si) for si in root.iterfind("m:si", _NS)]
        parts: list[str] = []
        cells = 0
        for name, path in _sheets(zf):
            if path not in names:
                continue
            lines, read = _sheet_lines(ET.fromstring(zf.read(path)), shared, MAX_CELLS - cells)
            cells += read
            if lines:
                parts.append(f"## {name}\n" + "\n".join(lines))
            if cells >= MAX_CELLS:
                parts.append(f"(Only the first {MAX_CELLS:,} cells were read.)")
                break
    return ParsedDocument(text="\n\n".join(parts), title=None, headings=[])


__all__ = ["MAX_CELLS", "MAX_UNPACKED", "parse_xlsx"]
