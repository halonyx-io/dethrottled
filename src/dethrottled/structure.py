"""Exact extracted-text selectors. Never infer source geometry from plain text."""

from __future__ import annotations

import hashlib
import re

# A block is something to quote. Caption text and some extractions arrive as one
# line: 1.13.0 returned a YouTube transcript as a single 64,352-character block,
# twice over with its citation, for limit=8 (129 KB).
MAX_BLOCK = 2000


def _pieces(text, start, end):
    """Split one long line at sentence ends, else at spaces, into <= MAX_BLOCK
    characters, keeping exact offsets into the retained text."""
    while end - start > MAX_BLOCK:
        window = text[start:start + MAX_BLOCK]
        cut = -1
        for separator in (". ", "? ", "! ", "; ", ", ", " "):
            index = window.rfind(separator, MAX_BLOCK // 2)
            if index > 0:
                cut = index + len(separator)
                break
        cut = cut if cut > 0 else MAX_BLOCK
        yield start, start + cut
        start += cut
    yield start, end


def _lines(text):
    for match in re.finditer(r"[^\n]+", text):
        if match.end() - match.start() <= MAX_BLOCK or match.group().startswith("| "):
            yield match.start(), match.end()
        else:
            yield from _pieces(text, match.start(), match.end())


def blocks(text, metadata=None):
    """Stable selectors into a retained version, with explicit coordinate space."""
    metadata = metadata or {}
    page, sheet, row = None, None, None
    table_metadata = metadata.get("extraction", {}).get("tables", [])
    known_sheets = {table.get("sheet") for table in table_metadata if table.get("sheet")}
    tables = iter(table_metadata)
    current_table = None
    for begin, finish in _lines(text):
        value = text[begin:finish]
        if value.startswith("## Page ") and value[8:].strip().isdigit():
            page = int(value[8:])
        elif value.startswith("## ") and value[3:].strip() in known_sheets:
            sheet, row = value[3:].strip(), None
        kind = "heading" if value.startswith("#") else "paragraph"
        if value.startswith("| "):
            kind = "table_row"
            if current_table is None or (sheet and current_table.get("sheet") != sheet):
                current_table = next(tables, {})
                row = 0
            row = (row or 0) + 1
        digest = hashlib.sha256(value.encode()).hexdigest()
        yield {
            "block_id": f"b{begin}-{digest[:12]}", "kind": kind,
            "start": begin, "end": finish, "text": value,
            "text_sha256": digest, "page": page,
            "sheet": sheet if kind == "table_row" else None,
            # Empty physical spreadsheet rows may be omitted by the text parser.
            # Do not mislabel a returned-row ordinal as a source row number.
            "returned_row": row if kind == "table_row" else None,
            "coordinate_space": "retained_text_unicode_codepoints",
        }


def select(record, *, offset=0, limit=50, focus=""):
    terms = set(re.findall(r"\w+", focus.casefold()))
    selected, total = [], 0
    for block in blocks(record["text"], record.get("metadata")):
        if terms and not terms.intersection(re.findall(r"\w+", block["text"].casefold())):
            continue
        if total >= offset and len(selected) < limit:
            selected.append(block)
        total += 1
    for block in selected:
        block["citation"] = {
            "url": record["url"], "document_id": record["document_id"],
            "document_sha256": record["document_sha256"],
            "selector": {"type": "TextPositionSelector", "start": block["start"],
                         "end": block["end"], "exact": block["text"]},
        }
        timed = re.match(r"\[([\d.]+)-([\d.]+)\]", block["text"])
        if timed:
            block["kind"] = "timed_segment"
            block["citation"]["time_selector"] = {
                "start_seconds": float(timed[1]), "end_seconds": float(timed[2])}
    extraction = record.get("metadata", {}).get("extraction", {})
    result = {"document_id": record["document_id"],
              "document_sha256": record["document_sha256"],
              "blocks": selected, "matched_blocks": total,
              "next_offset": offset + len(selected) if offset + len(selected) < total else None,
              "layout": "Text blocks use retained-text offsets; PDF text-layer boxes "
                        "use source page points and are not an OCR alignment.",
              "page_layout": extraction.get("pages", [])[:5],
              "native_pdf_tables": extraction.get("native_pdf_tables", []),
              "answer_verified": False}
    return result
