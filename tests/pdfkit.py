"""Small PDFs for tests, written with PDFium (dethrottled.pdf.write).

The calls mirror the few PyMuPDF calls the tests used before PDF handling moved
to PDFium in 1.12.0: new_page, insert_text at a baseline point with a top-left
origin, insert_textbox, insert_image and tobytes. Points are PDF points; the
default page is A4.
"""
from __future__ import annotations

# The writer is PDFium: importing this module fails without it, so that
# pytest.importorskip("tests.pdfkit") skips on an install without the
# documents extra instead of failing later inside the test.
import pypdfium2  # noqa: F401

A4 = (595, 842)


class Page:
    def __init__(self, width: float, height: float):
        self.width, self.height = width, height
        self.rect = (0, 0, width, height)
        self.text: list = []
        self.image: bytes | None = None

    def insert_text(self, point, text: str, fontsize: float = 11):
        self.text.append((point[0], point[1], fontsize, text))

    def insert_textbox(self, rect, text: str, fontsize: float = 11):
        """Word-wrapped at Helvetica's average advance (about half an em)."""
        x0, y0, x1, _ = rect
        per_line = max(1, int((x1 - x0) / (fontsize * 0.5)))
        y = y0 + fontsize
        for paragraph in text.split("\n"):
            line = ""
            for word in paragraph.split():
                if line and len(line) + 1 + len(word) > per_line:
                    self.text.append((x0, y, fontsize, line))
                    y += fontsize * 1.25
                    line = word
                else:
                    line = f"{line} {word}".strip()
            self.text.append((x0, y, fontsize, line))
            y += fontsize * 1.25

    def insert_image(self, rect=None, *, stream: bytes):
        self.image = stream


class Document:
    def __init__(self):
        self.pages: list[Page] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __len__(self):
        return len(self.pages)

    def close(self):
        pass

    def new_page(self, width: float = A4[0], height: float = A4[1]) -> Page:
        page = Page(width, height)
        self.pages.append(page)
        return page

    def tobytes(self) -> bytes:
        from dethrottled import pdf

        return pdf.write([{"size": (p.width, p.height), "text": p.text, "image": p.image}
                          for p in self.pages or [Page(*A4)]])


def open() -> Document:
    return Document()


def page_texts(data: bytes) -> list[str]:
    """Each page's text as PDFium reads it, for tests that inspect a PDF."""
    from dethrottled import pdf

    return [page["text"] for page in pdf.read_pages(data)["pages"]]
