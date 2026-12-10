"""Controllo leggero dei PDF caricati come design UI (solo codice, nessuna chiamata a Gemini).

Un design UI esportato da Figma contiene immagini oppure grafica vettoriale (schermate,
diagrammi di flusso). Un PDF fatto solo di testo (un documento di requisiti caricato nel box
sbagliato) non va bene. Il controllo legge soltanto gli oggetti di ogni pagina, senza
disegnarla: costo trascurabile anche per PDF di molte pagine.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO

from pypdf import PdfReader

# Pagine esaminate (i PDF lunghi si campionano: basta trovare grafica in una pagina).
SAMPLE_PAGES = 30
# Operatori di tracciato (rettangolo, linea, curva) oltre i quali la pagina conta come vettoriale:
# una tabella o un filetto in un documento di testo ne ha pochi.
MIN_PATH_OPERATORS = 15
_PATH_OPERATORS = re.compile(rb"(?<![\w/.])(?:re|l|c|v|y)(?=\s|$)")


@dataclass(frozen=True)
class UiPdfCheck:
    ok: bool
    message: str = ""  # per l'utente, in italiano (vuoto se ok)
    pages: int = 0
    image_pages: int = 0
    vector_pages: int = 0


MAX_FORM_DEPTH = 3  # i Form XObject (usati da Figma) contengono altri oggetti


def _scan(obj, depth: int = 0) -> tuple[bool, int]:
    """(ha immagini, operatori di tracciato) di una pagina o di un Form XObject, in ricorsione."""
    obj = obj.get_object()
    has_image = False
    operators = 0
    try:
        data = obj.get_contents().get_data() if hasattr(obj, "get_contents") else obj.get_data()
    except Exception:
        data = b""
    operators += len(_PATH_OPERATORS.findall(data or b""))
    resources = obj.get("/Resources")
    xobjects = resources.get_object().get("/XObject") if resources else None
    for xobject in (xobjects.get_object().values() if xobjects else ()):
        xobject = xobject.get_object()
        subtype = xobject.get("/Subtype")
        if subtype == "/Image":
            has_image = True
        elif subtype == "/Form" and depth < MAX_FORM_DEPTH:
            sub_image, sub_operators = _scan(xobject, depth + 1)
            has_image = has_image or sub_image
            operators += sub_operators
        if has_image:
            break
    return has_image, operators


def check_ui_pdf(content: bytes) -> UiPdfCheck:
    """``ok`` se almeno una pagina contiene immagini o grafica vettoriale."""
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted:
            return UiPdfCheck(False, "PDF protetto da password: non si può leggere.")
        pages = list(reader.pages)
    except Exception as exc:
        return UiPdfCheck(False, f"PDF non leggibile ({exc}).")
    if not pages:
        return UiPdfCheck(False, "PDF senza pagine.")
    image_pages = vector_pages = 0
    for page in pages[:SAMPLE_PAGES]:
        try:
            has_image, operators = _scan(page)
        except Exception:
            continue
        if has_image:
            image_pages += 1
        elif operators >= MIN_PATH_OPERATORS:
            vector_pages += 1
    if image_pages or vector_pages:
        return UiPdfCheck(True, "", len(pages), image_pages, vector_pages)
    return UiPdfCheck(
        False,
        "Il PDF non contiene immagini né grafica vettoriale o diagrammi di flusso: sembra un "
        "documento di solo testo, non un design UI.",
        len(pages),
    )
