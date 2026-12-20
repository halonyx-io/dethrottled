#!/usr/bin/env python3
"""PDF reading: dethrottled.pdf (PDFium) against PyMuPDF, on reading order, tables and time.

  python3 pdf_bench.py PDF_DIR TRUTH_DIR --out results/DATE-pdf.json [NAME ...]

PDF_DIR holds NAME.pdf (the URLs and SHA-256 of the files measured are in the
README), TRUTH_DIR holds NAME.truth: reference text in reading order. For the
RFC that is the IETF's own plain-text RFC; for the others it is the docling
conversion made by the 1.11.4 layout worker (markdown, with "## Page N" lines
and tables as | rows), which is not redistributed here.

Reading order: the share of the reference's 6-word shingles (every third
word) found contiguous in the candidate text, lower-cased words only. A
reader that interleaves two columns line by line breaks most shingles.

Tables: for each table row in the reference, the numbers in it. Cell recall is
the share of those numbers found anywhere in the candidate's tables on that
page; row integrity the share of rows whose numbers all sit in one candidate
row. Only references with tables are scored.

PyMuPDF is measured only if it is installed (it is not, from 1.12.0 on; the
recorded run used the 1.11.4 environment with pypdfium2 added).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from dethrottled import pdf

WORDS = re.compile(r"[a-z0-9]+")
NUMBER = re.compile(r"\d+(?:[.,/]\d+)*")


def order_score(candidate: str, truth: str) -> float:
    text = " ".join(WORDS.findall(candidate.lower()))
    words = WORDS.findall(truth.lower())
    shingles = [" ".join(words[i:i + 6]) for i in range(0, max(1, len(words) - 6), 3)]
    return round(sum(1 for s in shingles if s in text) / max(1, len(shingles)), 3)


def truth_tables(truth: str) -> dict[int, list[list[str]]]:
    parts = re.split(r"^## Page (\d+)\s*$", truth, flags=re.M)
    out = {}
    for i in range(1, len(parts) - 1, 2):
        rows = []
        for line in parts[i + 1].splitlines():
            if line.startswith("|") and not re.match(r"^\|[-| :]+\|$", line):
                numbers = [n for cell in line.strip("|").split("|") for n in NUMBER.findall(cell)]
                if numbers:
                    rows.append(numbers)
        if rows:
            out[int(parts[i])] = rows
    return out


def table_score(reference: dict, candidate: dict) -> dict:
    found = total = whole = rows = 0
    for page, reference_rows in reference.items():
        candidate_rows = [set(NUMBER.findall(" ".join(r))) for r in candidate.get(page, [])]
        every = set().union(*candidate_rows) if candidate_rows else set()
        for row in reference_rows:
            total += len(row)
            found += sum(1 for n in row if n in every)
            rows += 1
            whole += any(set(row) <= c for c in candidate_rows)
    return {"cell_recall": round(found / max(1, total), 3),
            "row_integrity": round(whole / max(1, rows), 3),
            "reference_rows": rows}


def ours(data: bytes) -> dict:
    started = time.perf_counter()
    text = "\n".join(p["text"] for p in pdf.read_pages(data)["pages"])
    text_seconds = time.perf_counter() - started
    started = time.perf_counter()
    pages = pdf.read_pages(data, tables=True)["pages"]
    tables = {p["number"]: [[c or "" for c in row] for t in p["tables"] for row in t["rows"]]
              for p in pages if p["tables"]}
    return {"text": text, "text_seconds": text_seconds, "tables": tables,
            "tables_seconds": time.perf_counter() - started}


def mupdf(data: bytes) -> dict | None:
    try:
        import pymupdf
    except ImportError:
        return None
    started = time.perf_counter()
    with pymupdf.open(stream=data, filetype="pdf") as document:
        text = "\n".join(page.get_text(sort=True) for page in document)
    text_seconds = time.perf_counter() - started
    started = time.perf_counter()
    tables = {}
    with pymupdf.open(stream=data, filetype="pdf") as document:
        for number, page in enumerate(document, 1):
            rows = [[c or "" for c in row] for t in page.find_tables().tables
                    for row in t.extract()]
            if rows:
                tables[number] = rows
    return {"text": text, "text_seconds": text_seconds, "tables": tables,
            "tables_seconds": time.perf_counter() - started}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("pdfs", type=Path)
    parser.add_argument("truth", type=Path)
    parser.add_argument("names", nargs="*")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    names = args.names or sorted(p.stem for p in args.truth.glob("*.truth"))
    import hashlib
    rows = []
    for name in names:
        data = (args.pdfs / f"{name}.pdf").read_bytes()
        truth = (args.truth / f"{name}.truth").read_text()
        reference = truth_tables(truth)
        row = {"name": name, "pdf_sha256": hashlib.sha256(data).hexdigest(),
               "truth_sha256": hashlib.sha256(truth.encode()).hexdigest(),
               "pages": pdf.page_count(data)}
        for label, reader in (("pdfium", ours), ("pymupdf", mupdf)):
            result = reader(data)
            if result is None:
                continue
            row[label] = {"order": order_score(result["text"], truth),
                          "text_seconds": round(result["text_seconds"], 3),
                          "tables_seconds": round(result["tables_seconds"], 3),
                          **({"tables": table_score(reference, result["tables"])}
                             if reference else {})}
        rows.append(row)
        print(json.dumps(row), flush=True)
    import pypdfium2
    versions = {"pypdfium2": str(pypdfium2.version.PYPDFIUM_INFO),
                "pdfium": str(pypdfium2.version.PDFIUM_INFO)}
    try:
        import pymupdf
        versions["pymupdf"] = pymupdf.__version__
    except ImportError:
        pass
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"versions": versions, "documents": rows}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
