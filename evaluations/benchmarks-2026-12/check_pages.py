#!/usr/bin/env python3
"""Check the page set's expected facts against the source, without dethrottled.

Run before the page set is frozen, and kept so anyone can repeat it. Per page,
by its `verify` method:

  raw     plain HTTP GET with a browser User-Agent, HTML tags stripped
  render  a stock Playwright Chromium (mcr.microsoft.com/playwright/python)
          loads the page and returns document.body.innerText
  pdf     the file is downloaded and read with poppler's pdftotext
  file    the file is downloaded; Office Open XML and ODF are unzipped and
          their XML text searched; legacy .xls is read with xlrd
  none    not checkable from this network (the site refuses it); the facts are
          the page's own title or name and are recorded as unverified

For 'gone' pages it records the HTTP status. For 'wall' pages it records the
status and whether a login or subscription marker appears.

  python3 evaluations/benchmarks-2026-12/check_pages.py --out DIR
"""
from __future__ import annotations

import argparse
import html
import io
import json
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
WIKIMEDIA_UA = "dethrottled-benchmark-check/1.0 (page-set verification)"
PLAYWRIGHT_IMAGE = "mcr.microsoft.com/playwright/python:v1.55.0-noble"
WALL_MARKERS = ["subscribe", "sign in", "log in", "login", "subscription"]


def get(url: str, timeout: int = 60) -> tuple[int, bytes]:
    # Wikimedia rate-limits clients posing as browsers; its policy asks for a
    # descriptive User-Agent.
    agent = WIKIMEDIA_UA if "wikipedia.org" in url else UA
    req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Language": "en"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def strip_html(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text))


def rendered(url: str) -> str:
    script = (
        "import sys\nfrom playwright.sync_api import sync_playwright\n"
        "with sync_playwright() as p:\n"
        "    b = p.chromium.launch()\n"
        "    pg = b.new_page()\n"
        "    pg.goto(sys.argv[1], wait_until='networkidle', timeout=60000)\n"
        "    print(pg.evaluate('document.body.innerText'))\n"
        "    b.close()\n")
    proc = subprocess.run(
        ["docker", "run", "--rm", "--ipc=host", PLAYWRIGHT_IMAGE, "sh", "-c",
         "pip install -q playwright==1.55.0 >/dev/null 2>&1; python -c \"$0\" \"$1\"",
         script, url],
        capture_output=True, text=True, timeout=240)
    return re.sub(r"\s+", " ", proc.stdout)


def pdf_text(raw: bytes) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as handle:
        handle.write(raw)
        handle.flush()
        out = subprocess.run(["pdftotext", "-layout", handle.name, "-"],
                             capture_output=True, text=True, timeout=120).stdout
    return re.sub(r"\s+", " ", out)


def file_text(url: str, raw: bytes) -> str:
    if url.lower().endswith(".xls"):
        import xlrd
        book = xlrd.open_workbook(file_contents=raw)
        cells = [str(sheet.cell_value(r, c)) for sheet in book.sheets()
                 for r in range(sheet.nrows) for c in range(sheet.ncols)]
        return " ".join(cells)
    parts = []
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for name in archive.namelist():
            if name.endswith(".xml"):
                parts.append(re.sub(r"<[^>]+>", " ", archive.read(name).decode("utf-8", "replace")))
    return re.sub(r"\s+", " ", html.unescape(" ".join(parts)))


def check(page: dict) -> dict:
    method = page["verify"]
    row = {"id": page["id"], "url": page["url"], "kind": page["kind"], "verify": method}
    status, raw = (None, b"")
    if method != "render":
        status, raw = get(page["url"])
        row["status"] = status
    if page["kind"] == "gone":
        row["ok"] = status == 404 or status == 410
        return row
    if page["kind"] == "wall":
        text = strip_html(raw).lower()
        row["markers"] = [m for m in WALL_MARKERS if m in text]
        row["ok"] = status is not None and status < 500 and status != 404
        return row
    if method == "none":
        row["ok"] = None
        return row
    if method == "raw":
        text = strip_html(raw)
    elif method == "render":
        text = rendered(page["url"])
    elif method == "pdf":
        text = pdf_text(raw)
    else:
        text = file_text(page["url"], raw)
    row["chars"] = len(text)
    row["found"] = {fact: fact.lower() in text.lower() for fact in page["expect"]}
    row["ok"] = all(row["found"].values())
    return row


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    pages = json.loads((HERE / "pages.json").read_text())["pages"]
    if args.only:
        wanted = set(args.only.split(","))
        pages = [p for p in pages if p["id"] in wanted]
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []
    for page in pages:
        try:
            row = check(page)
        except Exception as error:  # recorded, not hidden
            row = {"id": page["id"], "url": page["url"], "ok": False, "error": repr(error)[:300]}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    (args.out / "page-check.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
