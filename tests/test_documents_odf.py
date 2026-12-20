"""OpenDocument, EPUB and RTF, against files this test builds.

These three fill a real gap. OpenDocument is what most European public bodies
publish in, an EPUB is a zip of XHTML, and RTF still turns up from older
systems. All three were previously unreadable and reported as an unsupported
document.

The detection tests matter as much as the parsing ones: ODF, EPUB and OOXML are
all zips sharing the same four magic bytes, so telling them apart means reading
what is inside rather than trusting the extension or the server's header.
"""
import io
import zipfile

import pytest


def missing(module):
    import importlib.util
    return importlib.util.find_spec(module) is None


from dethrottled import documents as docs  # noqa: E402

needs_odf = pytest.mark.skipif(missing("odf"), reason="odfpy not installed")
needs_rtf = pytest.mark.skipif(missing("striprtf"), reason="striprtf not installed")


# ── telling zips apart ───────────────────────────────────────────────────────

def zip_with(mimetype):
    """A minimal zip declaring itself through its `mimetype` member, the way
    the ODF and EPUB specifications require."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", mimetype)
        z.writestr("content.xml", "<root/>")
    return buf.getvalue()


@pytest.mark.parametrize("mimetype,expected", [
    ("application/vnd.oasis.opendocument.text", "odt"),
    ("application/vnd.oasis.opendocument.spreadsheet", "ods"),
    ("application/vnd.oasis.opendocument.presentation", "odp"),
    ("application/epub+zip", "epub"),
])
def test_zip_formats_identified_from_their_mimetype_member(mimetype, expected):
    assert docs.kind_of(zip_with(mimetype)) == expected


def test_ooxml_still_wins_over_the_mimetype_member():
    """An OOXML file is identified by a member path. Adding the ODF branch must
    not have changed that."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/workbook.xml", "<root/>")
    assert docs.kind_of(buf.getvalue()) == "xlsx"


def test_an_unknown_zip_is_not_a_document():
    """A plain archive is not something we read, and guessing would be worse
    than saying so."""
    assert docs.kind_of(zip_with("application/x-something-else")) == ""


def test_a_bare_zip_with_no_mimetype_is_not_a_document():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("notes.txt", "hello")
    assert docs.kind_of(buf.getvalue()) == ""


def test_rtf_is_identified_by_its_opening_token():
    assert docs.kind_of(b"{\\rtf1\\ansi hello\\par}") == "rtf"


def test_something_merely_mentioning_rtf_is_not_rtf():
    assert docs.kind_of(b"<html><body>about rtf files</body></html>") != "rtf"


# ── parsing ──────────────────────────────────────────────────────────────────

@needs_odf
def test_odt_text_is_extracted():
    from odf.opendocument import OpenDocumentText
    from odf.text import H, P
    doc = OpenDocumentText()
    doc.text.addElement(H(outlinelevel=1, text="Tender notice"))
    doc.text.addElement(P(text="Sealed bids are invited for photovoltaic modules."))
    buf = io.BytesIO()
    doc.write(buf)

    kind = docs.kind_of(buf.getvalue())
    text, reason = docs.to_text(buf.getvalue(), kind, 4000)
    assert kind == "odt", reason
    assert "Tender notice" in text
    assert "photovoltaic" in text


@needs_odf
def test_ods_rows_keep_their_boundaries():
    """Run two rows together and the table stops saying which number belongs to
    which year -- the same reason XLSX rows keep their line breaks."""
    from odf.opendocument import OpenDocumentSpreadsheet
    from odf.table import Table, TableCell, TableRow
    from odf.text import P
    sheet = OpenDocumentSpreadsheet()
    table = Table(name="Capacity")
    for row in (["country", "year", "megawatts"],
                ["Denmark", "2024", "5120"],
                ["Denmark", "2023", "4560"]):
        tr = TableRow()
        for value in row:
            cell = TableCell(valuetype="string")
            cell.addElement(P(text=value))
            tr.addElement(cell)
        table.addElement(tr)
    sheet.spreadsheet.addElement(table)
    buf = io.BytesIO()
    sheet.write(buf)

    text, reason = docs.to_text(buf.getvalue(), "ods", 4000)
    assert "5120" in text, reason
    assert text.count("\n") >= 2, "each row needs its own line"
    assert "2024" in text.splitlines()[1]


@needs_odf
def test_odt_keeps_prose_when_it_contains_a_table():
    from odf.opendocument import OpenDocumentText
    from odf.table import Table, TableCell, TableRow
    from odf.text import P

    doc = OpenDocumentText()
    doc.text.addElement(P(text="Tender closes on Friday."))
    table = Table(name="Bids")
    row = TableRow()
    for value in ("supplier", "price"):
        cell = TableCell(valuetype="string")
        cell.addElement(P(text=value))
        row.addElement(cell)
    table.addElement(row)
    doc.text.addElement(table)
    doc.text.addElement(P(text="Award follows next week."))
    buf = io.BytesIO()
    doc.write(buf)

    text, reason = docs.to_text(buf.getvalue(), "odt", 4000)
    assert not reason
    assert "Tender closes" in text
    assert "supplier | price" in text
    assert "Award follows" in text


@needs_odf
def test_odp_slide_text_is_extracted():
    from odf import draw
    from odf.opendocument import OpenDocumentPresentation
    from odf.text import P

    doc = OpenDocumentPresentation()
    slide = draw.Page(name="Slide 1", masterpagename="Default")
    frame = draw.Frame()
    box = draw.TextBox()
    box.addElement(P(text="Solar tender briefing"))
    frame.addElement(box)
    slide.addElement(frame)
    doc.presentation.addElement(slide)
    buf = io.BytesIO()
    doc.write(buf)

    assert docs.kind_of(buf.getvalue()) == "odp"
    text, reason = docs.to_text(buf.getvalue(), "odp", 4000)
    assert reason == ""
    assert "Solar tender briefing" in text


def _epub(chapters, spine=None, package_dir="OEBPS", images=None, cover=None):
    """A minimal valid EPUB: mimetype first and stored, container, package, chapters.

    images maps a member name (beside the chapters) to its bytes; cover names
    the one marked cover-image in the manifest."""
    import zipfile
    buffer = io.BytesIO()
    names = [f"c{i}.xhtml" for i in range(len(chapters))]
    order = spine if spine is not None else [(i, "") for i in range(len(chapters))]
    items = "".join(f'<item id="c{i}" href="{name}" media-type="application/xhtml+xml"/>'
                    for i, name in enumerate(names))
    for i, image in enumerate(images or {}):
        flag = ' properties="cover-image"' if image == cover else ""
        items += f'<item id="i{i}" href="{image}" media-type="image/png"{flag}/>'
    refs = "".join(f'<itemref idref="c{i}"{extra}/>' for i, extra in order)
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "application/epub+zip")
        archive.writestr("META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" '
            'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
            f'<rootfile full-path="{package_dir}/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>')
        archive.writestr(f"{package_dir}/content.opf",
            '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            f'<manifest>{items}</manifest><spine>{refs}</spine></package>')
        for name, body in zip(names, chapters):
            archive.writestr(f"{package_dir}/{name}", f"<html><body>{body}</body></html>")
        for image, blob in (images or {}).items():
            archive.writestr(f"{package_dir}/{image}", blob)
    return buffer.getvalue()


def test_epub_chapters_are_extracted():
    data = _epub(["<h1>Chapter One</h1><p>"
                  + "Sparse retrieval scores documents by term frequency. " * 10 + "</p>"],
                 spine=[(0, "")])
    assert docs.kind_of(data) == "epub"
    text, reason = docs.to_text(data, "epub", 4000)
    assert "Sparse retrieval" in text, reason


def test_epub_follows_the_spine_and_skips_non_linear_items():
    filler = " It continues with enough ordinary words to count as a chapter." * 6
    data = _epub([f"<p>Second in the book.{filler}</p>",
                  f"<p>First in the book.{filler}</p>",
                  f"<p>An appendix kept out of the reading order.{filler}</p>"],
                 spine=[(1, ""), (0, ""), (2, ' linear="no"')])
    text, reason = docs.to_text(data, "epub", 40000)
    assert text.index("First in the book") < text.index("Second in the book"), reason
    assert "appendix" not in text


def test_epub_refuses_an_oversized_member(monkeypatch):
    monkeypatch.setattr(docs, "EPUB_MEMBER_LIMIT", 100)
    data = _epub(["<p>" + "word " * 200 + "</p>"], spine=[(0, "")])
    text, reason = docs.to_text(data, "epub", 4000)
    assert text == "" and reason


def _png(width, height):
    Image = pytest.importorskip("PIL.Image")
    buffer = io.BytesIO()
    Image.new("L", (width, height), 255).save(buffer, "PNG")
    return buffer.getvalue()


def _read_epub(data, monkeypatch, answers):
    """read_blob with Tesseract replaced: answers maps image size to (text, confidence)."""
    from PIL import Image

    from dethrottled import formats
    read = []

    def image_text(blob, limit, language="", **kwargs):
        size = Image.open(io.BytesIO(blob)).size
        read.append(size)
        text, confidence = answers.get(size, ("", None))
        return text, {"ocr_word_confidence": confidence, "warnings": []}
    monkeypatch.setattr(formats, "image_text", image_text)
    text, metadata = formats.read_blob(data, "epub", 100_000)
    return text, metadata, read


PROSE = "<p>" + "The rod moves along the embankment while the clock keeps time. " * 8 + "</p>"


def test_epub_images_skip_the_cover_and_glyphs_and_keep_figures_that_add_words(monkeypatch):
    """A text book: the cover (title and author) and an inline glyph are not
    read; a figure's OCR is kept only when it adds real words."""
    data = _epub(
        ['<img src="cover.png" alt="cover"/>',
         f'{PROSE}<img src="glyph.png" alt=""/><img src="table.png" alt="image001"/>'
         f'<img src="diagram.png" alt=""/><img src="noise.png" alt=""/>'],
        images={"cover.png": _png(600, 900), "glyph.png": _png(15, 24),
                "table.png": _png(500, 120), "diagram.png": _png(400, 300),
                "noise.png": _png(300, 200)},
        cover="cover.png")
    text, metadata, read = _read_epub(data, monkeypatch, {
        (600, 900): ("RELATIVITY ALBERT EINSTEIN", 95.0),
        (500, 120): ("Gravitational mass equals inertial mass times acceleration", 86.0),
        (400, 300): ("The rod moves along the embankment", 90.0),   # already in the text
        (300, 200): ("MM! Vv Train", 30.0),                          # low confidence noise
    })
    assert (600, 900) not in read and (15, 24) not in read
    assert "[Text in image table.png]\nGravitational mass equals inertial mass" in text
    assert "RELATIVITY" not in text and "MM!" not in text
    assert text.count("The rod moves along the embankment") == 8
    assert text.index("clock keeps time") < text.index("Gravitational")
    assert metadata["partial"] is False and "cover.png" in "".join(metadata["embedded_images"])


def test_epub_image_pages_are_always_read_in_order(monkeypatch):
    """A scanned or comic book: each chapter is only an image, so its OCR is the page."""
    data = _epub(['<img src="p1.png" alt=""/>', '<img src="p2.png" alt=""/>'],
                 images={"p1.png": _png(800, 1200), "p2.png": _png(801, 1200)})
    text, metadata, read = _read_epub(data, monkeypatch, {
        (800, 1200): ("Chapter one. It was a dark night", 55.0),
        (801, 1200): ("Chapter two", 70.0)})
    assert text.index("Chapter one") < text.index("Chapter two")


def test_epub_alt_text_replaces_ocr(monkeypatch):
    data = _epub([f'{PROSE}<img src="f1.png" alt="vol. of cone = one third of pi r squared h"/>'],
                 images={"f1.png": _png(400, 80)})
    text, metadata, read = _read_epub(data, monkeypatch, {})
    assert "[Image: vol. of cone = one third of pi r squared h]" in text and read == []


def test_epub_images_past_the_ocr_budget_make_the_read_partial(monkeypatch):
    import time

    from dethrottled import formats
    monkeypatch.setattr(docs, "EPUB_OCR_SECONDS", 0.05)
    data = _epub([f'{PROSE}<img src="f1.png" alt=""/>'], images={"f1.png": _png(400, 300)})

    def slow(*a, **k):
        time.sleep(0.5)
        return "", {"ocr_word_confidence": None, "warnings": []}
    monkeypatch.setattr(formats, "image_text", slow)
    text, metadata = formats.read_blob(data, "epub", 100_000)
    assert "clock keeps time" in text and metadata["partial"] is True
    assert any("not read by OCR within" in w for w in metadata["warnings"])


def test_epub_without_ocr_reads_text_and_alt_only(monkeypatch):
    from dethrottled import formats
    monkeypatch.setattr(formats, "image_text", lambda *a, **k: pytest.fail("no OCR allowed"))
    data = _epub([f'{PROSE}<img src="f1.png" alt="A labelled pendulum diagram"/>'],
                 images={"f1.png": _png(400, 300)})
    text, metadata = formats.read_blob(data, "epub", 100_000, allow_ocr=False)
    assert "[Image: A labelled pendulum diagram]" in text


@needs_rtf
def test_rtf_text_is_extracted():
    data = br"{\rtf1\ansi Sealed bids are invited for photovoltaic modules.\par}"
    text, reason = docs.to_text(data, "rtf", 4000)
    assert "photovoltaic" in text, reason
    assert "\\rtf" not in text, "control words must not survive"


# ── failure behaviour ────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind", ["odt", "ods", "odp", "epub", "rtf"])
def test_corrupt_input_gives_a_reason_not_an_exception(kind):
    text, reason = docs.to_text(b"PK\x03\x04 truncated nonsense", kind, 1000)
    assert text == ""
    assert reason


@needs_odf
def test_the_character_limit_is_respected():
    from odf.opendocument import OpenDocumentText
    from odf.text import P
    doc = OpenDocumentText()
    for _ in range(200):
        doc.text.addElement(P(text="a reasonably long paragraph of text here"))
    buf = io.BytesIO()
    doc.write(buf)
    text, _ = docs.to_text(buf.getvalue(), "odt", 200)
    assert len(text) <= 200


def test_every_new_format_has_a_reader():
    """A format that kind_of() names but READERS cannot open would be detected
    and then reported as unsupported, which is worse than not detecting it."""
    for kind in ("odt", "ods", "odp", "epub", "rtf"):
        assert kind in docs.READERS, kind
