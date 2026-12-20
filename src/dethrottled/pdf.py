"""PDF reading on PDFium (pypdfium2: Apache-2.0 or BSD-3-Clause).

Text, reading order, text blocks, ruled tables and page images, without the
AGPL. Measured against PyMuPDF on 2026-12-20 (evaluations/speed-2026-12): text
5-10x faster, two-column papers read column by column instead of line-
interleaved, and ruled tables with their numbers and rows intact.

Reading order
  PDFium returns characters in content (drawing) order. For typeset documents
  that is the reading order, columns included, so a page set in columns keeps
  it. Two things are repaired:
  - text drawn later on the same visual row (link and keyword text) is folded
    back into its line by position;
  - on a single-column page, paragraph blocks are put in visual order, so a
    footer or running header drawn before the body still lands in its place.

Threads
  PDFium must not be called from two threads at once, and the API reads
  concurrently. Every call into it holds one lock, and nothing here hands a
  PDFium object to a caller: callers get plain Python values.

Coordinates
  Boxes handed to callers are PDF points with the origin top-left, as before.
"""
from __future__ import annotations

import ctypes
import io
import re
import threading

import pypdfium2 as pdfium
import pypdfium2.raw as raw

_LOCK = threading.RLock()


class PasswordRequired(ValueError):
    pass


def _open(data: bytes):
    try:
        return pdfium.PdfDocument(data)
    except pdfium.PdfiumError as exc:
        if "password" in str(exc).lower():
            raise PasswordRequired("pdf_password_required") from exc
        raise ValueError(f"pdf_unreadable: {exc}") from exc


def page_count(data: bytes) -> int:
    with _LOCK:
        doc = _open(data)
        try:
            return len(doc)
        finally:
            doc.close()


# ── characters and lines ─────────────────────────────────────────────────────

def _box(tp, i):
    left, right, bottom, top = (ctypes.c_double() for _ in range(4))
    if raw.FPDFText_GetCharBox(tp, i, ctypes.byref(left), ctypes.byref(right),
                               ctypes.byref(bottom), ctypes.byref(top)):
        return left.value, right.value, bottom.value, top.value
    return None


def _origin(tp, i):
    x, y = ctypes.c_double(), ctypes.c_double()
    if raw.FPDFText_GetCharOrigin(tp, i, ctypes.byref(x), ctypes.byref(y)):
        return x.value, y.value
    return None


def clean(text: str) -> str:
    # PDFium marks a hyphen at a line break with U+FFFE (or 0x02) and joins the
    # two halves. Whether it was a soft hyphen cannot be known, so it is kept,
    # as a hyphen: "comma-separated" stays right, and nothing is guessed away.
    return text.replace("\ufffe", "-").replace("\x02", "-")


def _content_lines(textpage):
    """Content-ordered lines: (x0, y0, x1, y1, text, first_char_index)."""
    tp = textpage.raw
    count = raw.FPDFText_CountChars(tp)
    text = textpage.get_text_range(0, count) if count else ""
    lines, start = [], 0
    for match in re.finditer(r"\r\n|\n|\r", text + "\n"):
        segment = text[start:match.start()]
        if segment.strip():
            index = [start + k for k, c in enumerate(segment) if not c.isspace()]
            boxes = [b for b in (_box(tp, i) for i in (index[0], index[len(index) // 2],
                                                        index[-1])) if b]
            if boxes:
                lines.append((min(b[0] for b in boxes), min(b[2] for b in boxes),
                              max(b[1] for b in boxes), max(b[3] for b in boxes),
                              segment, start))
            else:
                lines.append((0.0, 0.0, 0.0, 0.0, segment, start))
        start = match.end()
    return lines


def _split_visual(tp, line, typical):
    """PDFium joins a hyphenated line break into one line: split it where the
    characters move to another baseline."""
    _, y0, _, y1, segment, start = line
    if y1 - y0 <= 1.6 * typical:
        return [line]
    parts, current, previous = [], None, None
    for k, c in enumerate(segment):
        box = None if c.isspace() else _box(tp, start + k)
        if box is None:
            if current is not None:
                current[4] += c
            continue
        origin = _origin(tp, start + k)
        baseline = origin[1] if origin else (box[2] + box[3]) / 2
        if current is None or (previous is not None and abs(baseline - previous) > 0.5 * typical):
            current = [box[0], box[2], box[1], box[3], c, start + k]
            parts.append(current)
        else:
            current[0] = min(current[0], box[0])
            current[1] = min(current[1], box[2])
            current[2] = max(current[2], box[1])
            current[3] = max(current[3], box[3])
            current[4] += c
        previous = baseline
    return [tuple(p) for p in parts] or [line]


def _lines(textpage):
    lines = _content_lines(textpage)
    heights = sorted(line[3] - line[1] for line in lines if line[3] > line[1])
    typical = heights[len(heights) // 2] if heights else 10.0
    split = [part for line in lines for part in _split_visual(textpage.raw, line, typical)]
    return split, typical


def _multi_column(lines, width) -> bool:
    """A vertical gutter in the middle of the page that only a few text lines
    cross (titles, full-width figures, margin stamps), with a column of real
    text lines on each side."""
    texty = [line for line in lines if (line[2] - line[0]) >= 0.15 * width]
    if len(texty) < 10:
        return False
    w = int(width) + 1
    cover = [0] * w
    for line in texty:
        for x in range(max(0, int(line[0])), min(w, int(line[2]) + 1)):
            cover[x] += 1
    allowed = max(2, int(0.1 * len(texty)))
    for x in range(int(0.3 * width), int(0.7 * width)):
        if cover[x] > allowed:
            continue
        left = [line for line in texty if line[2] <= x]
        right = [line for line in texty if line[0] >= x]
        if len(left) >= 5 and len(right) >= 5:
            left_width = sum(line[2] - line[0] for line in left) / len(left)
            right_width = sum(line[2] - line[0] for line in right) / len(right)
            if left_width > 0.25 * width and right_width > 0.25 * width:
                return True
    return False


def _merge_row(tp, row):
    """Segments on one visual row whose spans overlap or touch (link or keyword
    text drawn after its sentence): interleave their words by position. Spaces
    inside a segment are the PDF's own; between segments a gap decides."""
    words = []
    for n, segment in enumerate(row):
        text, start = segment[4], segment[5]
        for match in re.finditer(r"\S+", text):
            first = _box(tp, start + match.start())
            last = _box(tp, start + match.end() - 1)
            if first and last:
                words.append((first[0], last[1], max(first[3] - first[2], 4.0), n,
                              match.group()))
    words.sort(key=lambda word: word[0])
    out, previous = "", None
    for x0, x1, height, n, word in words:
        if previous is not None:
            joined = previous[3] != n and x0 - previous[1] < 0.15 * height
            out += "" if joined else " "
        out += word
        previous = (x0, x1, height, n)
    return clean(out).strip()


def _folded(tp, lines, typical):
    """Content-ordered lines with later same-row segments folded into the line
    they overlap or touch: [(box, text)]."""
    hosts = []
    for line in lines:
        centre = (line[1] + line[3]) / 2
        host = None
        if line[2] > line[0]:
            for candidate in reversed(hosts[-40:]):
                box = candidate[0]
                if abs((box[1] + box[3]) / 2 - centre) >= 0.4 * max(typical, 1):
                    continue
                overlap = line[0] < box[2] - 1 and line[2] > box[0] + 1
                touching = (-1 <= box[0] - line[2] < 0.6 * typical
                            or -1 <= line[0] - box[2] < 0.6 * typical)
                if overlap or touching:
                    host = candidate
                    break
        if host is None:
            hosts.append([line[:4], [line]])
        else:
            box = host[0]
            host[0] = (min(box[0], line[0]), min(box[1], line[1]),
                       max(box[2], line[2]), max(box[3], line[3]))
            host[1].append(line)
    out = []
    for box, parts in hosts:
        if len(parts) > 1:
            out.append((box, _merge_row(tp, sorted(parts, key=lambda p: p[0]))))
        else:
            out.append((box, clean(parts[0][4]).strip()))
    return out


def _blocks(items, typical, columns):
    """Paragraph blocks: consecutive lines that sit just below one another and
    share horizontal extent. In visual order unless the page is set in columns,
    where the content order already is the reading order."""
    blocks = []
    for box, text in items:
        if not text:
            continue
        last = blocks[-1] if blocks else None
        if last is not None:
            bx0, by0, bx1, by1 = last[0]
            below = 0 <= by0 - box[3] < 1.2 * typical
            if below and box[0] < bx1 and box[2] > bx0:
                last[0] = (min(bx0, box[0]), min(by0, box[1]), max(bx1, box[2]),
                           max(by1, box[3]))
                last[1].append(text)
                continue
        blocks.append([tuple(box), [text]])
    if not columns:
        unit = max(typical * 0.5, 1.0)
        blocks.sort(key=lambda block: (-round(block[0][3] / unit), block[0][0]))
    return blocks


# ── tables ──────────────────────────────────────────────────────────────────

def _rules(page):
    horizontal, vertical = [], []
    for obj in page.get_objects(filter=[raw.FPDF_PAGEOBJ_PATH], max_depth=3):
        left, bottom, right, top = obj.get_bounds()
        width, height = right - left, top - bottom
        if width >= 20 and height <= 2.5:
            horizontal.append((left, (bottom + top) / 2, right))
        elif height >= 8 and width <= 2.5:
            vertical.append(((left + right) / 2, bottom, top))
    return horizontal, vertical


def _table_regions(horizontal, typical):
    groups = []
    for rule in sorted(horizontal, key=lambda r: -r[1]):
        for group in groups:
            overlap = min(group["r"], rule[2]) - max(group["l"], rule[0])
            if (overlap > 0.7 * min(group["r"] - group["l"], rule[2] - rule[0])
                    and group["bottom"] - rule[1] < 25 * typical):
                group["rules"].append(rule)
                group["bottom"] = min(group["bottom"], rule[1])
                group["l"], group["r"] = min(group["l"], rule[0]), max(group["r"], rule[2])
                break
        else:
            groups.append({"l": rule[0], "r": rule[2], "top": rule[1], "bottom": rule[1],
                           "rules": [rule]})
    return [g for g in groups if len({round(r[1], 1) for r in g["rules"]}) >= 2
            and g["top"] - g["bottom"] > 1.5 * typical]


def _words(tp, lines):
    out = []
    for line in lines:
        text, start = line[4], line[5]
        for match in re.finditer(r"\S+", text):
            a, b = _box(tp, start + match.start()), _box(tp, start + match.end() - 1)
            if a and b:
                out.append([min(a[0], b[0]), min(a[2], b[2]), max(a[1], b[1]),
                            max(a[3], b[3]), clean(match.group())])
    return out


def _table(region, words, vertical, typical):
    left, right = region["l"] - 2, region["r"] + 2
    top, bottom = region["top"] + 1, region["bottom"] - 1
    inside = [w for w in words if w[0] >= left and w[2] <= right
              and bottom <= (w[1] + w[3]) / 2 <= top]
    if len(inside) < 4:
        return None
    rows = []
    for word in sorted(inside, key=lambda w: -(w[1] + w[3]) / 2):
        centre = (word[1] + word[3]) / 2
        if rows and abs(rows[-1]["c"] - centre) < 0.45 * typical:
            rows[-1]["w"].append(word)
        else:
            rows.append({"c": centre, "w": [word]})
    folded = []           # superscripts and subscripts sit closer than a line
    for row in rows:
        if folded and abs(folded[-1]["c"] - row["c"]) < 0.75 * typical:
            folded[-1]["w"].extend(row["w"])
        else:
            folded.append(row)
    rows = folded
    for row in rows:
        cells = []
        for word in sorted(row["w"], key=lambda w: w[0]):
            if cells and word[0] - cells[-1][2] < 0.9 * typical:
                cells[-1][2] = max(cells[-1][2], word[2])
                cells[-1][4] += " " + word[4]
            else:
                cells.append(list(word))
        row["cells"] = cells
    rules_x = sorted({round(v[0]) for v in vertical
                      if left <= v[0] <= right and v[2] >= bottom and v[1] <= top})
    # Columns come from the rows with the most cells, so a grouped header that
    # spans sub-columns does not merge them. A vertical rule always separates.
    most = max(len(row["cells"]) for row in rows)
    body = [row for row in rows if len(row["cells"]) >= max(2, most - 1)] or rows
    bands = []
    for a, b in sorted((c[0], c[2]) for row in body for c in row["cells"]):
        if bands and a <= bands[-1][1] + 1 and not any(
                bands[-1][1] - 1 <= x <= a + 1 for x in rules_x):
            bands[-1] = (bands[-1][0], max(bands[-1][1], b))
        else:
            bands.append((a, b))
    split = []
    for a, b in bands:
        edges = [a] + [x for x in rules_x if a + 2 < x < b - 2] + [b]
        split.extend((edges[i], edges[i + 1]) for i in range(len(edges) - 1))
    bands = split
    if len(bands) < 2:
        return None
    grid = []
    for row in rows:
        values = [""] * len(bands)
        for cell in row["cells"]:
            mid = (cell[0] + cell[2]) / 2
            k = min(range(len(bands)), key=lambda i: 0 if bands[i][0] <= mid <= bands[i][1]
                    else min(abs(mid - bands[i][0]), abs(mid - bands[i][1])))
            values[k] = (values[k] + " " + cell[4]).strip()
        grid.append(values)
    return {"bbox": (region["l"], region["bottom"], region["r"], region["top"]), "rows": grid}


# ── public reads ────────────────────────────────────────────────────────────

def _top_left(box, height):
    return [round(box[0], 2), round(height - box[3], 2), round(box[2], 2),
            round(height - box[1], 2)]


def read_pages(data: bytes, start: int = 0, stop: int | None = None, *,
               char_budget: int | None = None, tables: bool = False,
               blocks: bool = False) -> dict:
    """Pages [start, stop) as plain values, stopping early once char_budget
    characters of text are collected. Each page: number (1-based), text,
    columns, has_images, width, height, and on request blocks (top-left boxes)
    and tables (rows of cell strings). Raises PasswordRequired."""
    with _LOCK:
        doc = _open(data)
        try:
            total = len(doc)
            stop = total if stop is None else min(stop, total)
            pages, size = [], 0
            for index in range(start, stop):
                page = doc[index]
                try:
                    width, height = page.get_size()
                    textpage = page.get_textpage()
                    try:
                        lines, typical = _lines(textpage)
                        columns = _multi_column(lines, width)
                        items = _folded(textpage.raw, lines, typical)
                        ordered = _blocks(items, typical, columns)
                        text = "\n".join(t for block in ordered for t in block[1])
                        entry = {"number": index + 1, "text": text, "columns": columns,
                                 "width": width, "height": height,
                                 "has_images": any(True for _ in page.get_objects(
                                     filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=2))}
                        if blocks:
                            entry["blocks"] = [{"bbox": _top_left(block[0], height),
                                                "text": "\n".join(block[1])}
                                               for block in ordered]
                        if tables:
                            found = []
                            horizontal, vertical = _rules(page)
                            if len(horizontal) >= 2:
                                words = _words(textpage.raw, lines)
                                for region in _table_regions(horizontal, typical):
                                    table = _table(region, words, vertical, typical)
                                    if table:
                                        table["bbox"] = _top_left(table["bbox"], height)
                                        found.append(table)
                            entry["tables"] = found
                    finally:
                        textpage.close()
                finally:
                    page.close()
                pages.append(entry)
                size += len(text)
                if char_budget is not None and size >= char_budget:
                    break
            return {"total_pages": total, "pages": pages}
        finally:
            doc.close()


def render_png(data: bytes, page_number: int, dpi: int, *, max_pixels: int | None = None
               ) -> bytes:
    """One page (1-based) as PNG bytes at the given resolution."""
    with _LOCK:
        doc = _open(data)
        try:
            if not 1 <= page_number <= len(doc):
                raise ValueError("page_out_of_range")
            page = doc[page_number - 1]
            try:
                width, height = page.get_size()
                scale = dpi / 72
                if max_pixels is not None and width * height * scale * scale > max_pixels:
                    raise ValueError("image_pixel_limit")
                bitmap = page.render(scale=scale)
                try:
                    image = bitmap.to_pil()
                finally:
                    bitmap.close()
            finally:
                page.close()
        finally:
            doc.close()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def write(pages: list[dict]) -> bytes:
    """A simple PDF, for tests, image self-checks and benchmark fixtures.

    Each page: {"size": (w, h)} in points (A4 by default), "text": [(x, y,
    size, string)] with (x, y) the baseline start measured from the top-left,
    and optionally "image": PNG or JPEG bytes stretched over the whole page.
    Text is set in the standard Helvetica font, which every reader has.
    """
    from PIL import Image

    with _LOCK:
        doc = pdfium.PdfDocument.new()
        try:
            for spec in pages:
                width, height = spec.get("size", (595, 842))
                page = doc.new_page(width, height)
                try:
                    if spec.get("image"):
                        picture = Image.open(io.BytesIO(spec["image"])).convert("RGB")
                        image = pdfium.PdfImage.new(doc)
                        bitmap = pdfium.PdfBitmap.from_pil(picture)
                        image.set_bitmap(bitmap)
                        image.set_matrix(pdfium.PdfMatrix().scale(width, height))
                        page.insert_obj(image)
                    for x, y, size, string in spec.get("text", []):
                        obj = raw.FPDFPageObj_NewTextObj(doc.raw, b"Helvetica",
                                                         ctypes.c_float(size))
                        encoded = ctypes.create_string_buffer(
                            (string + "\0").encode("utf-16-le"))
                        raw.FPDFText_SetText(obj, ctypes.cast(encoded,
                                                              ctypes.POINTER(raw.FPDF_WCHAR)))
                        raw.FPDFPageObj_Transform(obj, 1, 0, 0, 1, x, height - y)
                        raw.FPDFPage_InsertObject(page.raw, obj)
                    page.gen_content()
                finally:
                    page.close()
            buffer = io.BytesIO()
            doc.save(buffer)
            return buffer.getvalue()
        finally:
            doc.close()
