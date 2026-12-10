"""Word/Excel reading with images, document inspection, image descriptions, completeness."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime
from io import BytesIO

import pytest
from docx import Document
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XlImage
from PIL import Image

from services import doc_cache
from services.cancellation import PipelineCancelled
from services.completeness_check import check_completeness, extract_identifiers, split_documents
from services.document_inspection import inspect_document, looks_like_empty_template
from services.image_description import describe_images, make_office_reader
from services.input_preparation import (
    DocumentReadError,
    SourceDocument,
    extract_text,
    read_documents_tolerant,
)
from services.llm_types import LlmResult
from services.office_reading import (
    MAX_IMAGES_PER_DOCUMENT,
    read_docx_content,
    read_xlsx_content,
)

# The empty Confluence template that produced no requirements (as the user pasted it).
EMPTY_TEMPLATE = """# \\[Integrazione PIAF\\] \\- Adobe Analytics \\(fase 1\\)

**Analisi Funzionale della feature: \\[nome feature\\] es (pagamento Bonifico)**

**Link Figma**

# 1. Specifiche Funzionali

## 1.1 User Stories

- Epica / Codice Go To
- Link User Stories [ONP-37131](https://poste-digital.atlassian.net/browse/ONP-37131)

## 1.2 Comportamento Atteso

- Descrizione generale della feature (Use case principale)
- Flussi principali (Happy Path)
- Flussi alternativi (nice to have) - in alternativa al flusso, descrizione funzionale dello use case.
- Edge Case

Per ogni step del flusso, citare API o servizi principali in modo sintetico.
Esempio: *Verifica disponibilità fondi → API: /api/saldo*

## 2.1 Sequence Diagram

- Inserire diagramma di alto livello per il flusso principale.

(Nice to have: sequence diagram secondario per flussi alternativi / errori principali)

## 2.2 Data Mapping

- Tabella di api mapping + data mapping
Livello di dettaglio (APP - BE APP - Sistema invocato dal BE APP)

## 2.3 Gestione Errori

- Errori tecnici (timeout, server, rete)
"""

REAL_DOCUMENT = """# Pagamento

Il sistema deve permettere all'utente di annullare il pagamento prima della conferma definitiva.
In caso di pagamento rifiutato viene visualizzata una pagina di errore con il codice errore e la CTA Torna alla Home.
L'utente ha 3 tentativi per inserire l'OTP ricevuto via SMS, dopo i quali l'account viene bloccato per 24 ore.
Esempio: se la carta è scaduta viene mostrato il messaggio Carta scaduta. Il servizio risponde entro 5 secondi.

## Criteri
- Il codice errore è sempre visibile
- Il pulsante Torna alla Home porta alla Home
"""


def _png(width: int, height: int, color=(200, 30, 30)) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _docx(build) -> bytes:
    document = Document()
    build(document)
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx(build) -> bytes:
    workbook = Workbook()
    build(workbook)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


# ------------------------------------------------------------------------- Word


def test_word_tables_stay_in_their_position():
    def build(document):
        document.add_paragraph("Prima")
        table = document.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "Campo"
        table.cell(0, 1).text = "Valore"
        document.add_paragraph("Dopo")

    text = read_docx_content(_docx(build)).plain_text
    assert text.splitlines() == ["Prima", "Campo | Valore", "Dopo"]  # not paragraphs, then tables


def test_word_header_and_footer_are_read():
    def build(document):
        document.sections[0].header.paragraphs[0].text = "Specifica v2"
        document.sections[0].footer.paragraphs[0].text = "Riservato"
        document.add_paragraph("Corpo")

    text = read_docx_content(_docx(build)).plain_text
    assert "[Intestazione: Specifica v2]" in text and "[Piè di pagina: Riservato]" in text


def test_word_images_become_placeholders_in_their_position():
    def build(document):
        document.add_paragraph("Prima")
        document.add_picture(BytesIO(_png(300, 200)))
        document.add_paragraph("Dopo")

    content = read_docx_content(_docx(build))
    assert content.text.splitlines() == ["Prima", "[IMMAGINE 1]", "Dopo"]
    assert len(content.images) == 1 and content.images[0].mime == "image/png"
    assert content.render({1: "Schermata di login"}).splitlines() == [
        "Prima",
        "[Immagine: Schermata di login]",
        "Dopo",
    ]
    assert content.plain_text == "Prima\nDopo"  # without descriptions the placeholder goes away


def test_small_repeated_and_excess_images_are_filtered_and_reported():
    def build(document):
        document.add_picture(BytesIO(_png(50, 300)))  # too narrow: decorative
        document.add_picture(BytesIO(_png(300, 300)))
        document.add_picture(BytesIO(_png(300, 300)))  # identical: described once
        for i in range(MAX_IMAGES_PER_DOCUMENT + 2):
            document.add_picture(BytesIO(_png(120 + i, 120)))  # all different

    content = read_docx_content(_docx(build))
    assert len(content.images) == MAX_IMAGES_PER_DOCUMENT
    notes = " ".join(content.notes)
    assert "più piccole di 100 pixel" in notes and "oltre il limite" in notes
    # the repeated image shares the description of the first one
    ids = [v for v in content.placeholders.values() if v is not None]
    assert ids.count(1) == 2 and content.placeholders[1] is None


def test_unsupported_image_format_is_reported_not_described():
    def build(document):
        document.add_paragraph("Testo")

    content = read_docx_content(_docx(build))
    from services.office_reading import _RawImages, select_images

    raw = _RawImages()
    raw.add(b"\x01\x00\x00\x00 not an image (EMF)", "testo")
    notes: list[str] = []
    images, placeholders = select_images(raw, notes)
    assert images == [] and placeholders == {1: None}
    assert "formato non leggibile" in notes[0] and content.images == []


# ------------------------------------------------------------------------ Excel


def test_excel_dates_and_integers_are_readable_and_hidden_sheets_are_marked():
    def build(workbook):
        sheet = workbook.active
        sheet.title = "Regole"
        sheet.append(["Scadenza", "Tentativi", "Aliquota"])
        sheet.append([date(2026, 12, 31), 3.0, 0.22])
        sheet.append([datetime(2026, 1, 5, 14, 30), None, None])
        hidden = workbook.create_sheet("Appoggio")
        hidden.append(["x"])
        hidden.sheet_state = "hidden"

    text = read_xlsx_content(_xlsx(build)).plain_text
    assert "31/12/2026 | 3 | 0.22" in text
    assert "05/01/2026 14:30" in text
    assert "## Foglio: Appoggio (nascosto)" in text


def test_excel_images_and_charts_are_handled(tmp_path):
    def build(workbook):
        sheet = workbook.active
        sheet.append(["Titolo"])
        sheet.append(["Riga 2"])
        sheet.append(["Riga 3"])
        png = tmp_path / "shot.png"
        png.write_bytes(_png(300, 200))
        image = XlImage(str(png))
        image.anchor = "A2"
        sheet.add_image(image)

    content = read_xlsx_content(_xlsx(build))
    assert content.text.splitlines()[:4] == ["## Foglio: Sheet", "Titolo", "Riga 2", "[IMMAGINE 1]"]
    assert len(content.images) == 1


def test_excel_without_cached_formula_values_is_reported():
    def build(workbook):
        workbook.active.append([1, 2])
        workbook.active["C1"] = "=A1+B1"  # openpyxl writes no cached value

    content = read_xlsx_content(_xlsx(build))
    assert any("formula senza valore" in n for n in content.notes)


def test_excel_rows_over_the_limit_are_reported(monkeypatch):
    import services.office_reading as office_reading

    monkeypatch.setattr(office_reading, "MAX_EXCEL_ROWS_PER_SHEET", 3)

    def build(workbook):
        for i in range(6):
            workbook.active.append([f"riga {i}"])

    content = read_xlsx_content(_xlsx(build))
    assert content.text.count("riga") == 3
    assert any("3 righe oltre il limite" in n for n in content.notes)


# ------------------------------------------------------------------- inspection


def test_the_empty_template_is_recognized_and_a_real_document_is_not():
    assert looks_like_empty_template(EMPTY_TEMPLATE)
    assert not looks_like_empty_template(REAL_DOCUMENT)
    inspection = inspect_document("modello.md", EMPTY_TEMPLATE.encode())
    assert any("template vuoto" in w for w in inspection.warnings)
    assert inspect_document("vero.md", REAL_DOCUMENT.encode()).warnings == ()


def test_inspection_reports_size_images_and_problems():
    def build(document):
        document.add_paragraph("Requisito di prova " * 5)
        document.add_picture(BytesIO(_png(300, 200)))

    info = inspect_document("a.docx", _docx(build))
    assert info.images == 1 and info.characters > 50
    assert "1 immagine" in info.summary and any("descritta da Gemini" in w for w in info.warnings)

    assert inspect_document("vuoto.xlsx", _xlsx(lambda wb: None)).error
    assert inspect_document("rotto.pdf", b"not a pdf").error
    assert inspect_document("vuoto.md", b"  \n").error


def test_scanned_pdf_is_flagged_and_will_be_read_by_gemini():
    from pypdf import PdfWriter

    buffer = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    writer.write(buffer)
    info = inspect_document("scan.pdf", buffer.getvalue())
    assert info.pages == 1 and any("scansionato" in w for w in info.warnings)


# ------------------------------------------------------------ image descriptions


class _ImageLlm:
    """Describes every attached image as 'descrizione <id>' and counts the requests."""

    def __init__(self):
        self.requests = []

    def generate_json(self, prompt, *, files=(), **kwargs):
        ids = [int(name.split()[-1]) for name, _, _ in files]
        self.requests.append(ids)
        return LlmResult(
            json.dumps({"images": [{"id": i, "description": f"descrizione {i}"} for i in ids]})
        )


def test_descriptions_are_cached_so_the_same_image_is_not_paid_twice():
    content = read_docx_content(
        _docx(lambda d: (d.add_picture(BytesIO(_png(300, 200))), d.add_picture(BytesIO(_png(310, 200)))))
    )
    llm = _ImageLlm()
    first = describe_images(content.images, llm)
    assert first == {1: "descrizione 1", 2: "descrizione 2"} and len(llm.requests) == 1
    again = describe_images(content.images, llm)
    assert again == first and len(llm.requests) == 1  # all from the cache


def test_images_are_sent_in_groups():
    def build(document):
        for i in range(10):
            document.add_picture(BytesIO(_png(150 + i, 150)))

    content = read_docx_content(_docx(build))
    llm = _ImageLlm()
    describe_images(content.images, llm)
    assert [len(r) for r in llm.requests] == [8, 2]


def test_office_reader_puts_the_descriptions_in_place_and_reports_what_was_ignored():
    def build(document):
        document.add_paragraph("Flusso di login")
        document.add_picture(BytesIO(_png(300, 200)))
        document.add_picture(BytesIO(_png(40, 40)))  # icon: ignored

    issues = []
    reader = make_office_reader(_ImageLlm, on_issue=issues.append)
    text = reader(SourceDocument("a.docx", _docx(build)))
    assert text.splitlines() == ["Flusso di login", "[Immagine: descrizione 1]"]
    assert issues[0]["category"] == "non_utilizzato" and "più piccole" in issues[0]["other_value"]


def test_office_reader_without_images_never_calls_gemini():
    def factory():
        raise AssertionError("no Gemini without images")

    reader = make_office_reader(factory)
    assert reader(SourceDocument("a.docx", _docx(lambda d: d.add_paragraph("Solo testo")))) == "Solo testo"


def test_office_reader_falls_back_to_the_text_if_gemini_fails():
    class Broken:
        def generate_json(self, *a, **k):
            raise RuntimeError("boom")

    issues = []
    reader = make_office_reader(Broken, on_issue=issues.append)
    text = reader(
        SourceDocument(
            "a.docx", _docx(lambda d: (d.add_paragraph("Testo"), d.add_picture(BytesIO(_png(300, 200)))))
        )
    )
    assert text == "Testo"
    assert issues[-1]["category"] == "errore_elaborazione" and "boom" in issues[-1]["reason"]


def test_office_reader_does_not_swallow_a_stop():
    class Stopped:
        def generate_json(self, *a, **k):
            raise PipelineCancelled("stop")

    reader = make_office_reader(Stopped)
    with pytest.raises(PipelineCancelled):
        reader(
            SourceDocument("a.docx", _docx(lambda d: d.add_picture(BytesIO(_png(300, 200)))))
        )


def test_image_only_document_is_not_empty_when_images_are_described():
    reader = make_office_reader(_ImageLlm)
    text = reader(SourceDocument("a.docx", _docx(lambda d: d.add_picture(BytesIO(_png(300, 200))))))
    assert text == "[Immagine: descrizione 1]"


def test_plain_extract_text_ignores_images_without_failing():
    docx = _docx(lambda d: (d.add_paragraph("Testo"), d.add_picture(BytesIO(_png(300, 200)))))
    assert extract_text(SourceDocument("a.docx", docx)) == "Testo"
    assert doc_cache.enabled()


# ---------------------------------------------------------- parallel reading


def test_documents_are_read_in_parallel_but_returned_in_order():
    started = threading.Barrier(3, timeout=5)  # the three readers must overlap to pass

    def slow_reader(document):
        started.wait()
        return document.name

    documents = [SourceDocument(f"{n}.pdf", b"x") for n in "abc"]
    texts, skipped = read_documents_tolerant(documents, readers={".pdf": slow_reader}, max_workers=3)
    assert not skipped
    assert [t.splitlines()[1] for t in texts] == ["# FILE: a.pdf", "# FILE: b.pdf", "# FILE: c.pdf"]


def test_a_stop_in_one_parallel_reader_stops_the_reading():
    def reader(document):
        if document.name == "b.pdf":
            raise PipelineCancelled("stop")
        return "ok"

    documents = [SourceDocument(f"{n}.pdf", b"x") for n in "abc"]
    with pytest.raises(PipelineCancelled):
        read_documents_tolerant(documents, readers={".pdf": reader}, max_workers=2)


def test_unreadable_documents_are_skipped_in_parallel_too():
    def reader(document):
        raise DocumentReadError(f"{document.name}: rotto")

    documents = [SourceDocument("a.md", b"# A"), SourceDocument("b.pdf", b"x"), SourceDocument("c.pdf", b"x")]
    texts, skipped = read_documents_tolerant(documents, readers={".pdf": reader}, max_workers=3)
    assert len(texts) == 1 and [n for n, _ in skipped] == ["b.pdf", "c.pdf"]


# ------------------------------------------------------------------ completeness


def _formatted(name: str, text: str) -> str:
    return f"\n# FILE: {name}\n\n{text}\n\n# FINE FILE: {name}\n"


def test_identifiers_are_jira_keys_api_paths_and_constants_without_urls():
    text = (
        "Vedi ONP-35194 e https://wiki.example.com/spaces/ABC/page. "
        "POST /oneapp/pagauto/api/v1/recurrences/actions con action CHANGE_PLAN, stato IN_PROGRESS. "
        "Codifica UTF-8, ISO-8601 e ONP-35194 ripetuto."
    )
    assert extract_identifiers(text) == [
        "ONP-35194",
        "/oneapp/pagauto/api/v1/recurrences/actions",
        "CHANGE_PLAN",
        "IN_PROGRESS",
    ]


def test_missing_identifiers_and_documents_without_requirements_are_reported():
    texts = [
        _formatted("a.md", "Servizio /oneapp/a/api/v1/uno, stato CHANGE_PLAN, ticket ONP-12345."),
        _formatted("b.md", "Contenuto senza identificativi."),
        _formatted("c.md", "Altro ONP-99999."),
    ]
    requirements = [
        {"source_id": "a.md", "title": "T", "description": "usa /oneapp/a/api/v1/uno", "acceptance_criteria": ["stato CHANGE_PLAN"]},
        {"source_id": "b.md", "title": "T2", "description": "d", "acceptance_criteria": []},
    ]
    items = check_completeness(texts, requirements)
    by_source = {item["sources"][0]: item for item in items}
    assert "ONP-12345" in by_source["a.md"]["other_value"]
    assert "/oneapp" not in by_source["a.md"]["other_value"] and "CHANGE_PLAN" not in by_source["a.md"]["other_value"]
    assert "b.md" not in by_source  # no identifiers, nothing missing
    assert by_source["c.md"]["decision"] == "Nessun requisito estratto dal documento"
    assert all(item["category"] == "non_utilizzato" for item in items)


def test_complete_extraction_has_no_issues():
    texts = [_formatted("a.md", "Ticket ONP-12345 e CHANGE_PLAN.")]
    requirements = [{"source_id": "a.md", "title": "t", "description": "ONP-12345", "business_rules": ["CHANGE_PLAN"]}]
    assert check_completeness(texts, requirements) == []
    assert list(split_documents(texts)) == ["a.md"]
