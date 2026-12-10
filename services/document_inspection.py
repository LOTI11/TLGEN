"""Controllo dei documenti subito dopo il caricamento (solo codice, nessuna chiamata a Gemini).

Per ogni documento dei requisiti dice quanto testo si riesce a leggere, quante pagine e
quante immagini contiene e segnala i problemi noti prima che parta la generazione: file
illeggibile, senza dati, PDF scansionato, modello di documento non compilato, contenuti
che verrebbero ignorati.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader

from services.office_reading import (
    MAX_IMAGES_PER_DOCUMENT,
    OfficeContent,
    read_docx_content,
    read_xlsx_content,
)

# Pagine esaminate per stimare il testo e le immagini di un PDF (i PDF lunghi si campionano).
_PDF_SAMPLE_PAGES = 50
# Caratteri per pagina sotto i quali un PDF sembra scansionato (le immagini contengono il testo).
_SCANNED_CHARS_PER_PAGE = 40

# Segni tipici di un modello Confluence non compilato (istruzioni al posto del contenuto).
_PLACEHOLDER_MARKERS = re.compile(
    r"\[(?:nome|inserire|descrizione|titolo|link)[^\]]*\]"
    r"|\binserire\b|\bnice to have\b|\bdescrizione generale\b|\bes\.\s|\besempio\b"
    r"|\bda compilare\b|\bTBD\b|\bTODO\b|\bxxx+\b",
    re.IGNORECASE,
)
_TEMPLATE_MIN_MARKERS = 3
_TEMPLATE_MAX_BODY_WORDS = 120


@dataclass(frozen=True)
class DocumentInspection:
    name: str
    characters: int = 0
    pages: int | None = None
    images: int = 0  # immagini che verrebbero analizzate (Word/Excel) o presenti (PDF)
    sheets: int | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)
    error: str | None = None  # il documento non si riesce a leggere

    @property
    def summary(self) -> str:
        """Riga breve: «12.345 caratteri · 5 pagine · 3 immagini»."""
        parts = []
        if self.error is None:
            parts.append(f"{self.characters:,} caratteri".replace(",", "."))
            if self.pages is not None:
                parts.append(f"{self.pages} {'pagina' if self.pages == 1 else 'pagine'}")
            if self.sheets is not None:
                parts.append(f"{self.sheets} {'foglio' if self.sheets == 1 else 'fogli'}")
            if self.images:
                parts.append(f"{self.images} {'immagine' if self.images == 1 else 'immagini'}")
        return " · ".join(parts)


def looks_like_empty_template(text: str) -> bool:
    """Vero se il testo è una struttura con istruzioni e segnaposto ma quasi senza contenuto.

    Conta i segni di un modello non compilato e le parole delle righe che non sono né titoli
    né elenchi né tabelle (il contenuto vero di solito è in frasi).
    """
    markers = len(_PLACEHOLDER_MARKERS.findall(text))
    if markers < _TEMPLATE_MIN_MARKERS:
        return False
    body_words = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-", "*", "|", "[", "(")):
            continue
        body_words += len(stripped.split())
    return body_words <= _TEMPLATE_MAX_BODY_WORDS


def _pdf_image_count(reader: PdfReader, pages: int) -> int:
    count = 0
    for page in reader.pages[:pages]:
        try:
            xobjects = page["/Resources"]["/XObject"].get_object()
        except (KeyError, AttributeError, TypeError):
            continue
        for obj in xobjects.values():
            try:
                if obj.get_object().get("/Subtype") == "/Image":
                    count += 1
            except Exception:
                continue
    return count


def _inspect_pdf(name: str, content: bytes) -> DocumentInspection:
    reader = PdfReader(BytesIO(content))
    total = len(reader.pages)
    sample = min(total, _PDF_SAMPLE_PAGES)
    characters = sum(len((p.extract_text() or "").strip()) for p in reader.pages[:sample])
    images = _pdf_image_count(reader, sample)
    warnings = []
    if sample and characters / sample < _SCANNED_CHARS_PER_PAGE:
        warnings.append(
            "Poco testo selezionabile: sembra scansionato. Gemini leggerà le pagine come immagini."
        )
    elif images:
        warnings.append("Contiene immagini: Gemini le leggerà insieme al testo.")
    if total > sample:
        warnings.append(f"Documento lungo: qui sono state esaminate solo le prime {sample} pagine.")
    return DocumentInspection(name, characters, total, images, warnings=tuple(warnings))


def _inspect_office(name: str, content: OfficeContent) -> DocumentInspection:
    plain = content.plain_text
    warnings = list(_office_warnings(content))
    if not plain.strip() and not content.images:
        return DocumentInspection(name, 0, sheets=content.sheets, error="Nessun dato trovato nel file.")
    if looks_like_empty_template(plain):
        warnings.insert(0, "Sembra un template vuoto (istruzioni, nessun contenuto).")
    return DocumentInspection(
        name, len(plain), images=len(content.images), sheets=content.sheets, warnings=tuple(warnings)
    )


def _office_warnings(content: OfficeContent) -> list[str]:
    warnings = []
    if content.images:
        warnings.append(
            f"{len(content.images)} {'immagine verrà descritta' if len(content.images) == 1 else 'immagini verranno descritte'} da Gemini "
            f"(al massimo {MAX_IMAGES_PER_DOCUMENT} per documento)."
        )
    warnings.extend(content.notes)
    return warnings


def inspect_document(name: str, content: bytes) -> DocumentInspection:
    """Controlla un documento dei requisiti (.md, .pdf, .docx, .xlsx)."""
    suffix = Path(name).suffix.lower()
    try:
        if suffix == ".pdf":
            return _inspect_pdf(name, content)
        if suffix == ".docx":
            return _inspect_office(name, read_docx_content(content))
        if suffix == ".xlsx":
            return _inspect_office(name, read_xlsx_content(content))
        text = content.decode("utf-8-sig")
    except Exception as exc:  # file corrotto, cifrato, encoding errato, ...
        return DocumentInspection(name, error=f"Non leggibile ({type(exc).__name__}).")
    if not text.strip():
        return DocumentInspection(name, error="Il file è vuoto.")
    warnings = ("Sembra un template vuoto (istruzioni, nessun contenuto).",) if (
        looks_like_empty_template(text)
    ) else ()
    return DocumentInspection(name, len(text), warnings=warnings)
