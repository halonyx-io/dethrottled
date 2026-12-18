"""One conversion per child process: enforce wall time in the parent service.

Two ways in, one conversion each:

    convert.py SOURCE OPTIONS_JSON   start, convert, exit (a cold child)
    convert.py --serve               load first, write READY, then read one job
                                     {"source": ..., "options": ...} from stdin

In serve mode the converter for the usual request (OCR on, English) is built
before READY, so a job that asks for it starts converting at once. A job with
other OCR settings still skips the imports but builds its own converter.
Measured 18 Dec 2026 (evaluations/layout-prewarm): of a 1-2 page conversion's
8.6 s, about 6 s was imports and model loading.
"""
import io
import json
import os
import sys

from docling.datamodel.base_models import DocumentStream, InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, TesseractCliOcrOptions
from docling.document_converter import DocumentConverter, PdfFormatOption

DEFAULT_OCR = (True, "eng")


def ocr_key(options):
    return bool(options.get("ocr", True)), options.get("ocr_language", "eng")


def build(key):
    pipeline = PdfPipelineOptions()
    pipeline.do_ocr = key[0]
    pipeline.ocr_options = TesseractCliOcrOptions(lang=[key[1]])
    pipeline.do_table_structure = True
    pipeline.document_timeout = 150
    converter = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(
        pipeline_options=pipeline)})
    converter.initialize_pipeline(InputFormat.PDF)  # load the models now
    return converter


def convert(converter, path, options):
    with open(path, "rb") as source:
        result = converter.convert(
            DocumentStream(name="source.pdf", stream=io.BytesIO(source.read())),
            max_num_pages=100, max_file_size=50 * 1024 * 1024,
            page_range=(options["page_start"], options["page_end"]))
    doc = result.document
    text = "\n\n".join(f"## Page {number}\n{doc.export_to_markdown(page_no=number)}"
                          for number in sorted(doc.pages))
    tables = []
    for table in doc.tables[:30]:
        tables.append({"provenance": [p.model_dump(mode="json") for p in table.prov],
                       "data": table.data.model_dump(mode="json")})
    return {"text": text, "tables": tables, "status": result.status.value,
            "pages": sorted(doc.pages), "tables_total": len(doc.tables)}


def main(argv):
    # The parent reads READY and the result from stdout. Keep a private handle
    # on it and send everything else written to fd 1 (library prints, progress
    # bars) to stderr, which the parent discards, so nothing can corrupt either.
    protocol = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    if argv[1:] == ["--serve"]:
        ready = build(DEFAULT_OCR)
        protocol.write("READY\n")
        protocol.flush()
        job = json.loads(sys.stdin.readline())
        path, options = job["source"], job["options"]
        converter = ready if ocr_key(options) == DEFAULT_OCR else build(ocr_key(options))
    else:
        path, options = argv[1], json.loads(argv[2])
        converter = build(ocr_key(options))
    json.dump(convert(converter, path, options), protocol)
    protocol.flush()


if __name__ == "__main__":
    main(sys.argv)
