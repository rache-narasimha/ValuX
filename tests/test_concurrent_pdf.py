"""Verify concurrent LibreOffice PDF conversions succeed without UserInstallation lock collisions."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import tempfile
import uuid

from docx import Document
from openpyxl import Workbook

from backend.app.web.handler import convert_document_bytes_to_pdf


def _sample_docx_bytes(label: str) -> bytes:
    doc = Document()
    doc.add_paragraph(f"ValuX Concurrent PDF Verification {label}")
    buffer = BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _sample_xlsx_bytes(label: str) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet["A1"] = f"ValuX Concurrent XLSX {label}"
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _convert_payload(index: int, root: Path) -> bytes:
    if index % 2 == 0:
        path = root / f"sample-{index}.docx"
        path.write_bytes(_sample_docx_bytes(str(index)))
    else:
        path = root / f"sample-{index}.xlsx"
        path.write_bytes(_sample_xlsx_bytes(str(index)))
    return convert_document_bytes_to_pdf(path, timeout=90)


with tempfile.TemporaryDirectory(prefix=f"valux-concurrent-pdf-{uuid.uuid4().hex[:6]}-") as tmpdir:
    root = Path(tmpdir)
    workers = 4
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pdfs = list(pool.map(lambda idx: _convert_payload(idx, root), range(workers)))
    for idx, pdf_bytes in enumerate(pdfs):
        assert pdf_bytes.startswith(b"%PDF-"), f"Conversion {idx} did not return valid PDF bytes"
        assert len(pdf_bytes) > 500, f"Conversion {idx} returned suspiciously small PDF ({len(pdf_bytes)} bytes)"

print("PASS: 4 parallel LibreOffice DOCX/XLSX -> PDF conversions succeeded with isolated profiles")
