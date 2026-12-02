"""Lettura di Word (.docx) ed Excel (.xlsx) con il codice, comprese le immagini incorporate.

Il testo viene letto dal codice, nell'ordine del documento. Dove c'è un'immagine il testo
contiene un segnaposto ``[IMMAGINE n]``: la descrizione delle immagini la fa Gemini
(``services.image_description``) e sostituisce i segnaposto; senza descrizioni i segnaposto
si tolgono e resta il solo testo.

Le immagini vengono filtrate per non pagare descrizioni inutili:

- sotto i 100 pixel (di larghezza o di altezza): loghi, icone, linee decorative;
- uguali a un'altra già trovata nello stesso documento: descritte una volta sola;
- oltre le 20 immagini per documento: ignorate le ultime;
- formati che Gemini non legge (EMF, WMF, ...): ignorate.

Tutto ciò che viene ignorato (immagini, grafici, righe oltre il limite, formule senza valore
salvato) è elencato in ``notes``, da riportare nel Report.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from io import BytesIO
from typing import Any

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from PIL import Image, UnidentifiedImageError

MIN_IMAGE_SIDE = 100  # pixel
MAX_IMAGES_PER_DOCUMENT = 20
MAX_EXCEL_ROWS_PER_SHEET = 2000

# Formati di immagine che Gemini legge direttamente.
_NATIVE_FORMATS = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
# Formati che Pillow sa leggere e che vengono convertiti in PNG.
_CONVERTIBLE_FORMATS = {"GIF", "BMP", "TIFF", "MPO"}

_PLACEHOLDER = re.compile(r"\[IMMAGINE (\d+)\]")
_A_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"
_R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_R_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_V_IMAGEDATA = "{urn:schemas-microsoft-com:vml}imagedata"


@dataclass(frozen=True)
class OfficeImage:
    """Un'immagine da descrivere (già filtrata e in un formato che Gemini legge)."""

    id: int  # identificativo (1..n) tra le immagini da descrivere
    data: bytes
    mime: str
    width: int
    height: int
    digest: str  # SHA-256 del contenuto, per la cache delle descrizioni


@dataclass
class OfficeContent:
    text: str  # con i segnaposto [IMMAGINE n]
    images: list[OfficeImage] = field(default_factory=list)
    # segnaposto (n del testo) -> id dell'immagine da descrivere, None se ignorata
    placeholders: dict[int, int | None] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)  # cosa è stato ignorato, per il Report
    sheets: int | None = None  # solo Excel: fogli con dati

    @property
    def plain_text(self) -> str:
        """Testo senza segnaposto (immagini ignorate)."""
        return _tidy(_PLACEHOLDER.sub("", self.text))

    def render(self, descriptions: dict[int, str]) -> str:
        """Testo con le descrizioni al posto dei segnaposto (``descriptions``: id immagine -> testo)."""

        def replace(match: re.Match[str]) -> str:
            image_id = self.placeholders.get(int(match.group(1)))
            description = descriptions.get(image_id) if image_id is not None else None
            return f"[Immagine: {description}]" if description else ""

        return _tidy(_PLACEHOLDER.sub(replace, self.text))


def _tidy(text: str) -> str:
    """Toglie le righe rimaste vuote dopo la sostituzione dei segnaposto."""
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip()).strip()


# --------------------------------------------------------------------- immagini


class _RawImages:
    """Immagini trovate nel documento, nell'ordine; ``add`` restituisce il segnaposto."""

    def __init__(self) -> None:
        self.items: list[tuple[bytes, str]] = []  # (contenuto, posizione)

    def add(self, blob: bytes, location: str) -> str:
        self.items.append((blob, location))
        return f"[IMMAGINE {len(self.items)}]"


def _prepare_image(blob: bytes) -> tuple[bytes, str, int, int] | str:
    """(dati, mime, larghezza, altezza) oppure il motivo per cui l'immagine non si usa."""
    try:
        with Image.open(BytesIO(blob)) as image:
            image.load()
            fmt = (image.format or "").upper()
            width, height = image.size
            if fmt in _NATIVE_FORMATS:
                return blob, _NATIVE_FORMATS[fmt], width, height
            if fmt in _CONVERTIBLE_FORMATS:
                converted = BytesIO()
                image.convert("RGBA" if image.mode in {"RGBA", "LA", "P"} else "RGB").save(
                    converted, format="PNG"
                )
                return converted.getvalue(), "image/png", width, height
            return f"formato {fmt or 'sconosciuto'} non supportato"
    except (UnidentifiedImageError, OSError, ValueError):
        return "formato non riconosciuto (es. EMF/WMF)"


def select_images(raw: _RawImages, notes: list[str]) -> tuple[list[OfficeImage], dict[int, int | None]]:
    """Applica i criteri di scelta; restituisce le immagini da descrivere e la mappa segnaposto."""
    images: list[OfficeImage] = []
    by_digest: dict[str, int] = {}
    placeholders: dict[int, int | None] = {}
    small = unsupported = beyond_limit = 0
    for number, (blob, _location) in enumerate(raw.items, start=1):
        prepared = _prepare_image(blob)
        if isinstance(prepared, str):
            unsupported += 1
            placeholders[number] = None
            continue
        data, mime, width, height = prepared
        if width < MIN_IMAGE_SIDE or height < MIN_IMAGE_SIDE:
            small += 1
            placeholders[number] = None
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in by_digest:  # immagine ripetuta (logo, intestazione): una sola descrizione
            placeholders[number] = by_digest[digest]
            continue
        if len(images) >= MAX_IMAGES_PER_DOCUMENT:
            beyond_limit += 1
            placeholders[number] = None
            continue
        image = OfficeImage(len(images) + 1, data, mime, width, height, digest)
        images.append(image)
        by_digest[digest] = image.id
        placeholders[number] = image.id
    if small:
        notes.append(
            f"{small} immagini ignorate perché più piccole di {MIN_IMAGE_SIDE} pixel "
            "(loghi, icone o elementi decorativi)."
        )
    if unsupported:
        notes.append(f"{unsupported} immagini ignorate: formato non leggibile (es. EMF/WMF).")
    if beyond_limit:
        notes.append(
            f"{beyond_limit} immagini ignorate: oltre il limite di {MAX_IMAGES_PER_DOCUMENT} per documento."
        )
    return images, placeholders


# ------------------------------------------------------------------------ Word


def _paragraph_image_ids(paragraph: Paragraph) -> list[str]:
    element = paragraph._p
    ids = [blip.get(_R_EMBED) for blip in element.iter(_A_BLIP)]
    ids += [image.get(_R_ID) for image in element.iter(_V_IMAGEDATA)]
    return [i for i in ids if i]


def _docx_paragraph_lines(paragraph: Paragraph, document: Any, raw: _RawImages, where: str) -> list[str]:
    lines = [paragraph.text] if paragraph.text.strip() else []
    for rel_id in _paragraph_image_ids(paragraph):
        part = document.part.related_parts.get(rel_id)
        if part is not None:
            lines.append(raw.add(part.blob, where))
    return lines


def _docx_table_lines(table: Table, document: Any, raw: _RawImages) -> list[str]:
    lines: list[str] = []
    for row in table.rows:
        cells, seen, extra = [], set(), []
        for cell in row.cells:
            if id(cell._tc) in seen:  # cella unita: il testo non va ripetuto
                continue
            seen.add(id(cell._tc))
            cells.append(cell.text.strip())
            for paragraph in cell.paragraphs:
                for rel_id in _paragraph_image_ids(paragraph):
                    part = document.part.related_parts.get(rel_id)
                    if part is not None:
                        extra.append(raw.add(part.blob, "tabella"))
            for nested in cell.tables:
                extra.extend(_docx_table_lines(nested, document, raw))
        if any(cells):
            lines.append(" | ".join(cells))
        lines.extend(extra)
    return lines


def _docx_header_footer_lines(document: Any) -> list[str]:
    seen: set[str] = set()
    lines: list[str] = []
    for section in document.sections:
        for label, part in (("Intestazione", section.header), ("Piè di pagina", section.footer)):
            if part.is_linked_to_previous:
                continue
            text = " ".join(p.text.strip() for p in part.paragraphs if p.text.strip())
            if text and (label, text) not in seen:
                seen.add((label, text))
                lines.append(f"[{label}: {text}]")
    return lines


def read_docx_content(content: bytes) -> OfficeContent:
    """Testo di un Word nell'ordine del documento (paragrafi e tabelle), con le immagini."""
    document = Document(BytesIO(content))
    raw = _RawImages()
    lines = _docx_header_footer_lines(document)
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            lines.extend(_docx_paragraph_lines(Paragraph(child, document), document, raw, "testo"))
        elif tag == "tbl":
            lines.extend(_docx_table_lines(Table(child, document), document, raw))
    notes: list[str] = []
    images, placeholders = select_images(raw, notes)
    return OfficeContent("\n".join(lines), images, placeholders, notes)


# ----------------------------------------------------------------------- Excel


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y") if value.time() == time(0) else value.strftime("%d/%m/%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _anchor_row(image: Any) -> int | None:
    try:
        return int(image.anchor._from.row) + 1
    except (AttributeError, TypeError, ValueError):
        return None


def _formulas_without_value(content: bytes) -> int:
    """Celle con una formula ma senza valore salvato nel file (mai calcolate da Excel)."""
    values = load_workbook(BytesIO(content), read_only=True, data_only=True)
    formulas = load_workbook(BytesIO(content), read_only=True, data_only=False)
    try:
        count = 0
        for ws_values, ws_formulas in zip(values.worksheets, formulas.worksheets):
            for row_values, row_formulas in zip(
                ws_values.iter_rows(values_only=True), ws_formulas.iter_rows(values_only=True)
            ):
                for value, formula in zip(row_values, row_formulas):
                    if value is None and isinstance(formula, str) and formula.startswith("="):
                        count += 1
        return count
    finally:
        values.close()
        formulas.close()


def read_xlsx_content(content: bytes) -> OfficeContent:
    """Ogni foglio con dati diventa un blocco di righe (celle separate da ' | '), con le immagini."""
    workbook = load_workbook(BytesIO(content), data_only=True)
    raw = _RawImages()
    notes: list[str] = []
    blocks: list[str] = []
    charts = truncated = 0
    try:
        for sheet in workbook.worksheets:
            rows: list[tuple[int, str]] = []
            for number, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                cells = [_cell_text(value) for value in row]
                if any(cells):
                    rows.append((number, " | ".join(cells)))
            if len(rows) > MAX_EXCEL_ROWS_PER_SHEET:
                truncated += len(rows) - MAX_EXCEL_ROWS_PER_SHEET
                rows = rows[:MAX_EXCEL_ROWS_PER_SHEET]
            charts += len(getattr(sheet, "_charts", []) or [])
            pictures = sorted(
                getattr(sheet, "_images", []) or [], key=lambda image: _anchor_row(image) or 10**9
            )
            lines: list[str] = []
            pending = list(pictures)
            for number, text in rows:
                lines.append(text)
                while pending and (_anchor_row(pending[0]) or 10**9) <= number:
                    lines.append(raw.add(pending.pop(0)._data(), f"foglio {sheet.title}"))
            lines.extend(raw.add(image._data(), f"foglio {sheet.title}") for image in pending)
            if lines:
                hidden = " (nascosto)" if sheet.sheet_state != "visible" else ""
                blocks.append(f"## Foglio: {sheet.title}{hidden}\n" + "\n".join(lines))
    finally:
        workbook.close()
    if truncated:
        notes.append(
            f"{truncated} righe oltre il limite di {MAX_EXCEL_ROWS_PER_SHEET} per foglio non lette."
        )
    if charts:
        notes.append(f"{charts} grafici non analizzati (i grafici non vengono letti).")
    try:
        unvalued = _formulas_without_value(content)
    except Exception:  # un controllo accessorio non deve far fallire la lettura
        unvalued = 0
    if unvalued:
        notes.append(
            f"{unvalued} celle con formula senza valore salvato nel file (lette come vuote): "
            "aprire e salvare il file in Excel."
        )
    images, placeholders = select_images(raw, notes)
    return OfficeContent("\n\n".join(blocks), images, placeholders, notes, sheets=len(blocks))
