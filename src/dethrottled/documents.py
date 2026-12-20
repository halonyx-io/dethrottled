"""Spreadsheets, Word and PowerPoint, read as text.

Fetching HTML and text-layer PDFs and nothing else is a hole rather than a
limitation, because the citable numbers are so often the ones nobody published
as a web page. Statistical agencies, trade databases and procurement portals
put their actual figures in XLSX and their actual terms in DOCX, and a stack
that cannot read those cannot read its own primary sources.

Format is decided by SIGNATURE first when one exists. CSV has no reliable magic
and needs a Content-Type or URL hint; OLE2 needs a hint to distinguish XLS,
DOC and PPT. Servers mislabel these constantly -- an HTML error page served as
application/vnd.ms-excel is common, and handing that to a parser produces
either a crash or, worse, nonsense that looks like data. OOXML files are zips
and legacy Office files are OLE2 compound documents, so the bytes settle it.

Legacy .doc and .ppt use optional antiword/catppt converters when installed.
The container includes them; absent tools produce explicit unsupported reasons.
Binary Office stream names take precedence over misleading MIME/filename hints.
"""

import csv
import html
import io
import os
from contextvars import ContextVar

# OOXML (xlsx/docx/pptx) is a zip; legacy Office is an OLE2 compound file. Both
# are unambiguous, which is why they are checked before anything the server
# claims about the bytes.
ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# A national statistics export can run to six figures of rows. Nothing
# downstream reads that far and the extract cache would not hold it anyway.
MAX_ROWS = int(os.environ.get("DETHROTTLED_DOC_MAX_ROWS", "2000"))
MAX_CELL = int(os.environ.get("DETHROTTLED_DOC_MAX_CELL", "32767"))
csv.field_size_limit(32 * 1024 * 1024)
_DOC_CONTEXT = ContextVar("document_read_options", default=None)


def _options():
    return (_DOC_CONTEXT.get() or {}).get("options", {})


LEGACY = {"doc", "ppt"}

# The member whose presence identifies each OOXML format.
OOXML_MEMBERS = {
    "xl/workbook.xml": "xlsx",
    "word/document.xml": "docx",
    "ppt/presentation.xml": "pptx",
}

# What a zip's `mimetype` member declares. OpenDocument, EPUB and OOXML are all
# zips sharing the same four magic bytes, so the signature says "a zip" and
# nothing more -- but ODF and EPUB both put a `mimetype` member first and
# uncompressed, precisely so it can be read like this.
#
# ODF matters because it is what most European public bodies publish in, and
# an EPUB is a zip of XHTML. Both are ordinary things to be handed by a link.
MIMETYPE_MEMBERS = {
    "application/vnd.oasis.opendocument.text": "odt",
    "application/vnd.oasis.opendocument.spreadsheet": "ods",
    "application/vnd.oasis.opendocument.presentation": "odp",
    "application/epub+zip": "epub",
}

EXTENSIONS = {
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
    ".xls": "xls",
    ".csv": "csv",
    ".tsv": "csv",
    ".docx": "docx",
    ".pptx": "pptx",
    ".doc": "doc",
    ".ppt": "ppt",
    ".odt": "odt",
    ".ods": "ods",
    ".odp": "odp",
    ".epub": "epub",
    ".rtf": "rtf",
}

CONTENT_TYPES = {
    "spreadsheetml.sheet": "xlsx",
    "wordprocessingml.document": "docx",
    "presentationml.presentation": "pptx",
    "vnd.ms-excel": "xls",
    "msword": "doc",
    "vnd.ms-powerpoint": "ppt",
    "text/csv": "csv",
    "opendocument.text": "odt",
    "opendocument.spreadsheet": "ods",
    "opendocument.presentation": "odp",
    "epub+zip": "epub",
    "application/rtf": "rtf",
    "text/rtf": "rtf",
}


def _ooxml_kind(data: bytes) -> str:
    """Which zip-based document this is, from the members it contains.

    Reading the directory is cheap: it lives at the end of the file and needs
    no decompression.
    """
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            for member, kind in OOXML_MEMBERS.items():
                if member in names:
                    return kind
            if "mimetype" in names:
                declared = archive.read("mimetype").decode("ascii", "replace").strip()
                return MIMETYPE_MEMBERS.get(declared, "")
    except Exception:
        # A truncated or encrypted zip is not a document we can read, and
        # saying so beats raising out of a type probe.
        return ""
    return ""


def kind_of(data: bytes, url: str = "", content_type: str = "") -> str:
    """The format of these bytes, or "" if it is not a document we read.

    Signature first, deliberately. CSV needs a header or extension hint because
    it has no magic; OLE2 needs one to distinguish its legacy subtypes.
    """
    if not data:
        return ""

    claimed = (content_type or "").lower()
    suffix = os.path.splitext((url or "").split("?")[0].lower())[1]

    if data[:4] == ZIP_MAGIC:
        # A zip that is not OOXML is some other archive, which we do not read.
        return _ooxml_kind(data)

    if data[:8] == OLE2_MAGIC:
        try:
            import olefile

            with olefile.OleFileIO(io.BytesIO(data)) as compound:
                for stream, kind in (
                    ("WordDocument", "doc"),
                    ("PowerPoint Document", "ppt"),
                    ("Workbook", "xls"),
                    ("Book", "xls"),
                ):
                    if compound.exists(stream):
                        return kind
        except (ImportError, OSError):
            pass
        # Legacy Office. Telling xls from doc from ppt needs the OLE2 directory,
        # so the claimed type decides. Being wrong is cheap here: a wrong guess
        # fails to parse rather than inventing data.
        for marker, kind in CONTENT_TYPES.items():
            if marker in claimed and kind in ("xls", "doc", "ppt"):
                return kind
        return EXTENSIONS.get(suffix, "xls")

    # RTF is plain text with a fixed opening token.
    if data[:5] == b"{\\rtf":
        return "rtf"

    # No signature, so only CSV qualifies -- and only when something says so,
    # because otherwise every HTML page looks like a one-column CSV.
    if "text/csv" in claimed or suffix in (".csv", ".tsv"):
        head = data[:2048].lstrip().lower()
        if head.startswith((b"<!doctype", b"<html")):
            return ""  # mislabelled HTML
        return "csv"
    return ""


def tidy_structured(value, limit: int = 0) -> str:
    """Normalise whitespace WITHOUT losing line breaks.

    fetch._tidy_text collapses every run of whitespace to one space, which is
    right for prose and destructive here. In a table the row boundary carries
    meaning: run two rows together and "Denmark | 2024 | 5120 Denmark | 2023 |
    4560" no longer says which number belongs to which year. Spreadsheets, OCR
    pages and slide decks all come through this instead.
    """
    lines = []
    for line in str(value or "").splitlines():
        line = " ".join(line.split())
        if line or (lines and lines[-1]):
            lines.append(line)
    out = "\n".join(lines).strip()
    if limit and len(out) > limit:
        out = out[:limit].rsplit(" ", 1)[0].strip()
    return out


def _cell(value) -> str:
    if value is None:
        return ""
    raw = str(value).replace("\n", " ").strip()
    cap = _options().get("max_cell_chars") or MAX_CELL
    context = _DOC_CONTEXT.get()
    if len(raw) > cap and context is not None:
        metadata = context["metadata"]
        metadata["partial"] = True
        metadata["truncated_cells"] = metadata.get("truncated_cells", 0) + 1
    return raw[:cap].replace("&", "&amp;").replace("|", "&#124;")


def _rows_to_text(title: str, rows, limit: int, total_rows=None) -> list:
    """Preserve empty cells, physical row positions and explicit row windows."""
    options = _options()
    start = options.get("row_start", 1)
    stop = min(options.get("row_end") or (start + MAX_ROWS - 1), start + MAX_ROWS - 1)
    out, size, returned, last, counted = [], 0, 0, start - 1, 0
    if title:
        out.append("## " + title)
        size += len(out[-1])
    for count, row in enumerate(rows, 1):
        counted = count
        if count == 1 and start > 1:
            context = "## Source row 1 (context): | " + " | ".join(_cell(v) for v in row) + " |"
            out.append(context)
            size += len(context)
        if count < start:
            continue
        if count > stop or size >= limit:
            if total_rows is not None:
                break
            continue
        cells = [_cell(value) for value in row]
        last = count
        if not any(cells):
            continue
        line = "| " + " | ".join(cells) + " |"
        out.append(line)
        size += len(line) + 1
        returned += 1
    total = counted if total_rows is None else total_rows
    context = _DOC_CONTEXT.get()
    if context is not None:
        metadata = context["metadata"]
        partial = start > 1 or last < total or size > limit
        metadata["partial"] = metadata.get("partial", False) or partial
        metadata.setdefault("tables", []).append(
            {
                "sheet": title,
                "total_rows": total,
                "row_start": start,
                "last_row": last,
                "returned_rows": returned,
                "next_row": last + 1 if last < total else None,
                "cell_encoding": "HTML entities for ampersands and pipe separators",
            }
        )
    return out if returned else []


def _from_xlsx(data: bytes, limit: int) -> str:
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    formula_book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        parts, size = [], 0
        context = _DOC_CONTEXT.get()
        if context is not None:
            context["metadata"]["available_sheets"] = book.sheetnames
        for sheet in book.worksheets:
            if _options().get("sheet") and sheet.title != _options()["sheet"]:
                if context is not None:
                    context["metadata"]["partial"] = True
                continue
            if size >= limit:
                break

            def resolved_rows(sheet=sheet):
                stop = min(
                    _options().get("row_end") or (_options().get("row_start", 1) + MAX_ROWS - 1),
                    1048576,
                )
                cached = sheet.iter_rows(values_only=True, max_row=min(stop, sheet.max_row or stop))
                formulas = formula_book[sheet.title].iter_rows(
                    values_only=True, max_row=min(stop, sheet.max_row or stop)
                )
                for values, originals in zip(cached, formulas):
                    yield [
                        original + " [formula; cached value unavailable]"
                        if value is None and isinstance(original, str) and original.startswith("=")
                        else value
                        for value, original in zip(values, originals)
                    ]

            lines = _rows_to_text(sheet.title, resolved_rows(), limit - size, sheet.max_row)
            if len(lines) > 1:
                parts.extend(lines)
                size += sum(len(x) + 1 for x in lines)
        return "\n".join(parts)
    finally:
        book.close()
        formula_book.close()


def _from_xls(data: bytes, limit: int) -> str:
    import xlrd

    book = xlrd.open_workbook(file_contents=data)
    parts, size = [], 0
    if _DOC_CONTEXT.get() is not None:
        _DOC_CONTEXT.get()["metadata"]["available_sheets"] = book.sheet_names()
    for sheet in book.sheets():
        if _options().get("sheet") and sheet.name != _options()["sheet"]:
            if _DOC_CONTEXT.get() is not None:
                _DOC_CONTEXT.get()["metadata"]["partial"] = True
            continue
        if size >= limit:
            break
        rows = (sheet.row_values(i) for i in range(sheet.nrows))
        lines = _rows_to_text(sheet.name, rows, limit - size, sheet.nrows)
        if len(lines) > 1:
            parts.extend(lines)
            size += sum(len(x) + 1 for x in lines)
    return "\n".join(parts)


def _from_csv(data: bytes, limit: int) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Older public datasets often export Windows-1252 CSV. Replacing
            # every accented letter with U+FFFD loses names and citations.
            text = data.decode("cp1252", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096])
    except csv.Error:
        dialect = csv.excel
    rows = csv.reader(io.StringIO(text), dialect)
    return "\n".join(_rows_to_text("", rows, limit))


def _from_docx(data: bytes, limit: int) -> str:
    import docx
    from docx.table import Table

    document = docx.Document(io.BytesIO(data))
    parts, size = [], 0
    # A report's prose often explains the table immediately before or after
    # it. Walking paragraphs and tables separately moves every table to the
    # end and can attach a number to the wrong explanation. python-docx 1.1+
    # exposes both kinds of block in their original document order.
    for block in document.iter_inner_content():
        if size >= limit:
            break
        if isinstance(block, Table):
            rows = ([c.text for c in r.cells] for r in block.rows)
            lines = _rows_to_text("", rows, limit - size)
            parts.extend(lines)
            size += sum(len(x) + 1 for x in lines)
        else:
            text = block.text.strip()
            if text:
                parts.append(text)
                size += len(text) + 1
    return "\n".join(parts)


def _from_pptx(data: bytes, limit: int) -> str:
    import pptx

    deck = pptx.Presentation(io.BytesIO(data))
    parts, size = [], 0
    for number, slide in enumerate(deck.slides, 1):
        if size >= limit:
            break
        said = []
        for shape in slide.shapes:
            if shape.has_text_frame and shape.text_frame.text.strip():
                said.append(shape.text_frame.text.strip())
            if shape.has_table:
                said.extend(
                    "| " + " | ".join(_cell(cell.text) for cell in row.cells) + " |"
                    for row in shape.table.rows
                )
        if said:
            block = "## Slide %d\n%s" % (number, "\n".join(said))
            parts.append(block)
            size += len(block) + 1
    return "\n".join(parts)


def _from_odf(data: bytes, limit: int) -> str:
    """OpenDocument text, spreadsheet or presentation.

    One reader for all three, because odfpy exposes them the same way: the
    document is XML and its text lives in <text:p> and <text:h> elements
    wherever they appear, table cells included.
    """
    from odf import teletype
    from odf import text as odftext
    from odf.opendocument import load
    from odf.table import TableRow

    document = load(io.BytesIO(data))
    lines, rows, size = [], 0, 0
    row_qname = TableRow().qname
    prose_qnames = {odftext.H(outlinelevel=1).qname, odftext.P().qname}

    def visit(element):
        nonlocal rows, size
        if size >= limit:
            return
        kind = getattr(element, "qname", None)
        if kind == row_qname:
            if rows >= MAX_ROWS:
                if _DOC_CONTEXT.get() is not None:
                    _DOC_CONTEXT.get()["metadata"]["partial"] = True
                return
            cells = []
            for cell in element.childNodes:
                if getattr(cell, "qname", (None, None))[1] not in {
                    "table-cell",
                    "covered-table-cell",
                }:
                    continue
                repeat = int(cell.getAttribute("numbercolumnsrepeated") or 1)
                value = _cell(teletype.extractText(cell))
                cap = min(4096, max(1, (limit - size) // max(1, len(value) + 3)))
                if repeat > cap:
                    if _DOC_CONTEXT.get() is not None:
                        _DOC_CONTEXT.get()["metadata"]["partial"] = True
                    repeat = cap
                cells.extend([value] * repeat)
            if any(cells):
                line = "| " + " | ".join(cells) + " |"
                repeat = int(element.getAttribute("numberrowsrepeated") or 1)
                cap = min(MAX_ROWS - rows, max(1, (limit - size) // max(1, len(line) + 1)))
                if repeat > cap:
                    if _DOC_CONTEXT.get() is not None:
                        _DOC_CONTEXT.get()["metadata"]["partial"] = True
                    repeat = cap
                lines.extend([line] * repeat)
                rows += repeat
                size += (len(line) + 1) * repeat
            return  # cell paragraphs are already in the row
        if kind in prose_qnames:
            line = teletype.extractText(element).strip()
            if line:
                lines.append(line)
                size += len(line) + 1
            return
        for child in getattr(element, "childNodes", ()):
            visit(child)

    # Traversal keeps headings, prose and tables in the order the document
    # author placed them. Collecting each kind separately had moved headings
    # ahead of paragraphs and every table behind the prose.
    visit(document.topnode)
    return "\n".join(lines)


EPUB_MEMBER_LIMIT = 32 * 1024 * 1024     # one chapter, uncompressed
EPUB_TOTAL_LIMIT = 256 * 1024 * 1024     # all chapters read, uncompressed


def _epub_open(archive):
    """(member, chapter names in reading order, cover image name or None).

    container.xml names the package file; its spine lists the chapters in
    reading order, skipping those marked linear="no". A book without a usable
    spine falls back to every XHTML item in the manifest. Standard library
    only: this replaced EbookLib (AGPL) in 1.12.0. Members are size-checked
    before they are read, so a compressed bomb is refused, not inflated.
    """
    import posixpath
    import urllib.parse
    from xml.etree import ElementTree

    container_ns = "{urn:oasis:names:tc:opendocument:xmlns:container}"
    opf_ns = "{http://www.idpf.org/2007/opf}"
    total = 0

    def member(name: str) -> bytes | None:
        nonlocal total
        try:
            info = archive.getinfo(name)
        except KeyError:
            return None
        if info.file_size > EPUB_MEMBER_LIMIT or total + info.file_size > EPUB_TOTAL_LIMIT:
            raise ValueError("epub_member_too_large")
        total += info.file_size
        return archive.read(info)

    container = ElementTree.fromstring(member("META-INF/container.xml") or b"")
    rootfile = container.find(f".//{container_ns}rootfile")
    if rootfile is None or not rootfile.get("full-path"):
        raise ValueError("epub_without_package")
    package_path = rootfile.get("full-path")
    package = ElementTree.fromstring(member(package_path) or b"")
    base = posixpath.dirname(package_path)

    def resolve(href):
        return posixpath.normpath(posixpath.join(base, urllib.parse.unquote(href)))

    manifest = {item.get("id"): item for item in package.iter(f"{opf_ns}item")}
    spine = [ref.get("idref") for ref in package.iter(f"{opf_ns}itemref")
             if (ref.get("linear") or "yes") != "no"]
    hrefs = [manifest[idref].get("href") for idref in spine if idref in manifest]
    if not hrefs:
        hrefs = [item.get("href") for item in manifest.values()
                 if item.get("media-type") in ("application/xhtml+xml", "text/html")]
    # The cover: EPUB 3 marks it cover-image, EPUB 2 names it in <meta name="cover">.
    cover = next((item.get("href") for item in manifest.values()
                  if "cover-image" in (item.get("properties") or "").split()), None)
    if cover is None:
        meta = next((m for m in package.iter(f"{opf_ns}meta") if m.get("name") == "cover"), None)
        item = manifest.get(meta.get("content")) if meta is not None else None
        cover = item.get("href") if item is not None else None
    return member, [resolve(href) for href in hrefs if href], resolve(cover) if cover else None


def _epub_chapters(data: bytes) -> list[bytes]:
    """An EPUB's readable chapters in spine order, straight from the zip."""
    import zipfile

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        member, names, _ = _epub_open(archive)
        return [content for content in map(member, names) if content is not None]


# Images in an EPUB (1.12.0). A text book's pictures are mostly covers,
# ornaments, diagrams and equations, where OCR reads nothing or noise, and
# sometimes a figure or table that is real text; a scanned or comic book is
# all images. So, in reading order, after the chapter's own text:
#   - the cover is skipped (its text is the title and author: the book has them);
#   - an image smaller than EPUB_GLYPH_PIXELS on a side is an inline glyph or
#     ornament, which Tesseract cannot read on its own;
#   - an image with real alt text is given by its alt text, not OCR;
#   - a chapter that is only an image (under EPUB_IMAGE_PAGE_CHARS of text) is
#     a page: its OCR is always kept;
#   - any other image's OCR is kept only if it adds real words the book does
#     not already have.
# Measured on Project Gutenberg's illustrated Alice, Einstein's Relativity (61
# images) and Euclid (639); see evaluations/speed-2026-12.
EPUB_IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".tif", ".tiff")
EPUB_GLYPH_PIXELS = 40
EPUB_IMAGE_PAGE_CHARS = 200
EPUB_OCR_SECONDS = 20.0
EPUB_OCR_WORKERS = max(2, min(8, (os.cpu_count() or 2) // 2))
_EPUB_IMG = None


def _epub_images(markup: str, chapter: str) -> list[tuple[str, str]]:
    """(member name, alt text) for each image the chapter shows, in order."""
    import posixpath
    import re
    import urllib.parse

    global _EPUB_IMG
    if _EPUB_IMG is None:
        _EPUB_IMG = re.compile(r"<(?:img|image)\b[^>]*>", re.I)
    found = []
    for tag in _EPUB_IMG.findall(markup):
        source = re.search(r"""(?:\bsrc|xlink:href|\bhref)\s*=\s*["']([^"']+)["']""", tag, re.I)
        if not source or source.group(1).startswith(("data:", "http:", "https:")):
            continue
        alt = re.search(r"""\balt\s*=\s*["']([^"']*)["']""", tag, re.I)
        name = posixpath.normpath(posixpath.join(posixpath.dirname(chapter),
                                                 urllib.parse.unquote(source.group(1))))
        if name.lower().endswith(EPUB_IMAGE_TYPES):
            found.append((name, html.unescape(alt.group(1)).strip() if alt else ""))
    return found


def _words(text: str) -> list[str]:
    import re

    return re.findall(r"[^\W\d_]{3,}", text.lower())


def _real_alt(alt: str, name: str) -> bool:
    """Alt text that describes the image, not a file name or placeholder."""
    import posixpath
    import re

    stem = posixpath.splitext(posixpath.basename(name))[0].lower()
    if not alt or alt.lower() in stem or re.fullmatch(r"(?i)(?:image|img|figure|fig|pict|"
                                                       r"picture|illustration|cover)?[\s_.-]*\d*",
                                                       alt):
        return False
    return len(_words(alt)) >= 2


def _adds_words(recovered: str, confidence, known: set) -> bool:
    words = _words(recovered)
    if len(words) < 3 or (confidence is not None and confidence < 60):
        return False
    return sum(word not in known for word in words) / len(words) > 0.2


def _from_epub(data: bytes, limit: int) -> str:
    """An EPUB is a zip of XHTML, so each chapter goes through the same
    extractor as a web page, which is what those documents are; its images
    follow the rules above, OCR'd EPUB_OCR_WORKERS at a time within
    EPUB_OCR_SECONDS and placed after their chapter's text."""
    import concurrent.futures
    import time
    import zipfile

    from . import extract as _fx
    from .content import short_text

    context = _DOC_CONTEXT.get() or {}
    allow_ocr = bool((context.get("options") or {}).get("allow_ocr"))
    metadata = context.get("metadata")
    chapters, shown, size = [], [], 0
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        member, names, cover = _epub_open(archive)
        for name in names:
            content = member(name)
            if content is None:
                continue
            markup = content.decode("utf-8", "replace")
            got = _fx.extract(markup, max_chars=limit)
            text = (got["text"] if got["ok"] else short_text(markup)).strip()
            page = len(text) < EPUB_IMAGE_PAGE_CHARS
            images = []
            for image, alt in _epub_images(markup, name):
                shown.append(image)
                if image == cover:
                    continue
                images.append(("alt", alt) if _real_alt(alt, image) else ("ocr", image))
            chapters.append({"text": text, "page": page, "images": images})
            size += len(text)
            if size > limit:
                break
        # Images are read from the zip here, while it is open; OCR runs after.
        jobs = []
        if allow_ocr:
            for number, chapter in enumerate(chapters):
                for kind, image in chapter["images"]:
                    if kind == "ocr":
                        blob = _epub_image_blob(member, image, chapter["page"])
                        if blob:
                            jobs.append((number, image, blob))
    known = set()
    for chapter in chapters:
        known.update(_words(chapter["text"]))
    found, unread = {}, 0
    if jobs:
        started = time.monotonic()
        pool = concurrent.futures.ThreadPoolExecutor(EPUB_OCR_WORKERS)
        futures = {pool.submit(_epub_ocr, blob, limit): (number, image)
                   for number, image, blob in jobs}
        try:
            for future in concurrent.futures.as_completed(
                    futures, timeout=max(0.0, EPUB_OCR_SECONDS - (time.monotonic() - started))):
                result = future.result()
                if result is not None:
                    found[futures[future]] = result
        except concurrent.futures.TimeoutError:
            pass
        unread = sum(not future.done() for future in futures)
        pool.shutdown(wait=False, cancel_futures=True)
    parts = []
    for number, chapter in enumerate(chapters):
        notes = []
        for kind, image in chapter["images"]:
            if kind == "alt":
                notes.append("[Image: %s]" % image)
                continue
            words, confidence = found.get((number, image), ("", None))
            if (chapter["page"] and _words(words)) or _adds_words(words, confidence, known):
                notes.append("[Text in image %s]\n%s" % (image.rsplit("/", 1)[-1], words))
                known.update(_words(words))
        block = "\n\n".join(filter(None, [chapter["text"], *notes]))
        if block:
            parts.append(block)
    if metadata is not None:
        metadata["embedded_images"] = list(dict.fromkeys(shown))
        if unread:
            metadata["partial"] = True
            metadata.setdefault("warnings", []).append(
                "%d of %d images were not read by OCR within the %d s image budget; the text "
                "is complete." % (unread, len(jobs), EPUB_OCR_SECONDS))
    return "\n\n".join(parts)


def _epub_image_blob(member, image, page):
    """The image's bytes, or None for a glyph-sized one outside an image page."""
    from PIL import Image

    try:
        blob = member(image)
        if not blob:
            return None
        with Image.open(io.BytesIO(blob)) as picture:
            if min(picture.size) < EPUB_GLYPH_PIXELS and not page:
                return None
    except (ValueError, OSError):
        return None
    return blob


def _epub_ocr(blob, limit):
    """(text, word confidence) from one image, or None when OCR fails."""
    import subprocess

    from . import formats, ocr

    ocr.THREAD_OVERRIDE.set(1)  # this worker thread's own context
    try:
        text, details = formats.image_text(blob, limit)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    return text.strip(), details.get("ocr_word_confidence")


def _from_rtf(data: bytes, limit: int) -> str:
    """RTF via a pure-Python stripper. Not a rich conversion and does not need
    to be: the job is the words, not the formatting."""
    # Checked here as well as in kind_of(), because to_text() is public and a
    # caller naming the wrong kind would otherwise get its own bytes back as
    # "text" -- the stripper passes non-RTF through untouched.
    if not data[:5].startswith(b"{"):
        raise ValueError("not rtf")
    from striprtf.striprtf import rtf_to_text

    return rtf_to_text(data.decode("utf-8", "replace"), errors="ignore")


READERS = {
    "xlsx": _from_xlsx,
    "xls": _from_xls,
    "csv": _from_csv,
    "docx": _from_docx,
    "pptx": _from_pptx,
    "odt": _from_odf,
    "ods": _from_odf,
    "odp": _from_odf,
    "epub": _from_epub,
    "rtf": _from_rtf,
}


def to_text(data: bytes, kind: str, limit: int, *, options=None, metadata=None) -> tuple:
    """(text, reason). Empty text always arrives with a reason why."""
    if kind in LEGACY:
        import shutil
        import subprocess
        import tempfile

        binary = "antiword" if kind == "doc" else "catppt"
        if not shutil.which(binary):
            return "", "legacy_binary_format:%s" % kind
        try:
            with tempfile.TemporaryDirectory(prefix="dethrottled-office-") as directory:
                from pathlib import Path

                path = Path(directory) / ("source." + kind)
                path.write_bytes(data)
                done = subprocess.run([binary, str(path)], capture_output=True, timeout=30)
            if done.returncode:
                return "", "legacy_conversion_failed:" + kind
            text = done.stdout.decode("utf-8", errors="replace")
            return (text[:limit], "") if text.strip() else ("", "document_empty:" + kind)
        except (OSError, subprocess.TimeoutExpired):
            return "", "legacy_conversion_failed:" + kind
    reader = READERS.get(kind)
    if reader is None:
        return "", "unsupported_document:%s" % (kind or "unknown")
    token = _DOC_CONTEXT.set(
        {"options": options or {}, "metadata": metadata if metadata is not None else {}}
    )
    try:
        text = reader(data, limit)
    except Exception as exc:
        return "", "document_parse_failed:%s" % type(exc).__name__
    finally:
        _DOC_CONTEXT.reset(token)
    if not text.strip():
        return "", "document_empty:%s" % kind
    return text[:limit], ""
