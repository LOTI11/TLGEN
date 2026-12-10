"""Controllo dei PDF caricati come design UI: immagini, vettoriale o solo testo."""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from services.ui_pdf_check import check_ui_pdf


def _pdf(content: bytes) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(300, 300)
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject("/Contents")] = writer._add_object(stream)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_text_only_pdf_is_flagged():
    result = check_ui_pdf(_pdf(b"BT /F1 12 Tf 10 10 Td (Requisiti) Tj ET"))
    assert not result.ok
    assert "solo testo" in result.message


def test_vector_pdf_is_accepted():
    shapes = b"".join(b"%d 10 40 20 re\n" % (i * 5) for i in range(30)) + b"f\n"
    result = check_ui_pdf(_pdf(shapes))
    assert result.ok and result.vector_pages == 1


def test_few_lines_are_not_a_design():
    result = check_ui_pdf(_pdf(b"0 0 m 100 0 l S BT (testo) Tj ET"))
    assert not result.ok


def test_unreadable_pdf_is_reported():
    result = check_ui_pdf(b"non e' un pdf")
    assert not result.ok and "non leggibile" in result.message
