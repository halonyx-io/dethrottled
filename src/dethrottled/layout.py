"""PDF tables, read natively with PDFium after the page text.

Until 1.12.0 an optional docling worker could replace this with model-inferred
layout. It was removed: on text PDFs the native reader matched its tables cell
for cell at a hundredth of the time (evaluations/speed-2026-12), and it was the
heaviest image in the stack.
"""


def read_pdf(data, text, metadata, limit, options):
    if options.get("document_mode", "auto") == "native":
        return text, metadata
    from . import pdf

    native_tables, table_text = [], []
    start = options.get("page_start", 1)
    end = metadata["pages"][-1]["page"]
    # Expanding native text must not multiply the table-analysis budget.
    # Explicit ranges can target any later pages (API maximum: 100).
    scan_end = min(end, start + 99)
    metadata["native_table_scan"] = {"page_start": start, "page_end": scan_end,
                                     "partial": scan_end < end}
    if scan_end < end:
        metadata["warnings"].append(
            "native_table_scan_partial; select a later page range for table analysis")
    # Ruled tables (pdf.py): horizontal rules bound a table, words become cells
    # by gaps, columns by alignment. Measured on the arXiv papers against
    # docling's tables, 2026-12-20: every number in a cell and every row whole,
    # where PyMuPDF's detector kept about a third of the numbers and an eighth
    # of the rows, at forty times the cost. Tables drawn without any ruling
    # lines are not detected; their text is still in the page text.
    try:
        scanned = pdf.read_pages(data, start - 1, scan_end, tables=True)["pages"]
    except ValueError:
        scanned = []
        metadata["warnings"].append("native_table_detection_failed")
    for page in scanned:
        for table in page["tables"]:
            if len(native_tables) >= 20:
                break
            rows = table["rows"]
            cells, table_chars = [], 0
            for source_row in rows[:100]:
                values = [str(value or "")[:1000] for value in source_row[:30]]
                if table_chars + sum(map(len, values)) > 20000:
                    break
                cells.append(values)
                table_chars += sum(map(len, values))
            columns = max((len(row) for row in rows), default=0)
            native_tables.append({"page": page["number"], "bbox": table["bbox"],
                "coordinate_space": "PDF points, origin top-left", "cells": cells,
                "rows_total": len(rows), "columns_total": columns,
                "partial": len(rows) > len(cells) or columns > 30})
            table_text.append(f"## Page {page['number']} — detected table\n" + "\n".join(
                "| " + " | ".join(value.replace("|", "\\|").replace("\n", " ")
                                  for value in row) + " |" for row in cells))
    if native_tables:
        metadata["native_pdf_tables"] = native_tables
        combined = text + "\n\n" + "\n\n".join(table_text)
        if len(combined) > limit or any(t["partial"] for t in native_tables):
            metadata["partial"] = True
            metadata["warnings"].append("native_table_output_partial; select_fewer_pages")
        text = combined[:limit]
        metadata["warnings"].append(
            "table_structure_is_inferred; verify_critical_cells_against_source")
    return text, metadata
