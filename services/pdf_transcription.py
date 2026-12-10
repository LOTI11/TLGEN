"""Trascrizione dei PDF con Gemini (testo, tabelle e immagini che il solo testo perderebbe).

Il PDF viene allegato alla richiesta (come fa lo stage UI con i design) e Gemini lo
trascrive in Markdown. Il testo ottenuto prosegue nella pipeline come quello di un ``.md``.
Word ed Excel non passano di qui: restano letti dal codice (``input_preparation``).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from io import BytesIO

from pydantic import BaseModel
from pypdf import PdfReader, PdfWriter

from services import doc_cache
from services.input_preparation import DocumentReadError, SourceDocument, extract_text
from services.json_generation import request_json, split_on_truncation
from services.llm_types import JsonLlmClient, StatusCallback
from services.prompt_builder import build_pdf_transcription_prompt

PDF_MIME_TYPE = "application/pdf"
TRANSCRIPTION_THINKING_BUDGET = 1024
_CACHE_NAMESPACE = "pdf"


class PdfTranscription(BaseModel):
    text: str


def _page_subset(reader: PdfReader, pages: Sequence[int]) -> bytes:
    writer = PdfWriter()
    for index in pages:
        writer.add_page(reader.pages[index])
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _transcribe_chunk(
    name: str, content: bytes, llm: JsonLlmClient, on_status: StatusCallback | None
) -> str:
    data, _ = request_json(
        llm,
        build_pdf_transcription_prompt(),
        files=[(name, content, PDF_MIME_TYPE)],
        schema=PdfTranscription,
        thinking_budget=TRANSCRIPTION_THINKING_BUDGET,
        check=lambda d: PdfTranscription.model_validate(d),
        on_status=on_status,
    )
    return PdfTranscription.model_validate(data).text.strip()


def transcribe_pdf(
    document: SourceDocument, llm: JsonLlmClient, on_status: StatusCallback | None = None
) -> str:
    """Testo Markdown del PDF; solleva un errore se la trascrizione è vuota o non riesce.

    Prima prova l'intero PDF in una sola richiesta. Se la risposta supera il massimo di
    token in uscita divide le pagine a metà (e così via) e unisce le trascrizioni
    nell'ordine delle pagine: nessuna parte viene persa per un troncamento.
    """
    reader = PdfReader(BytesIO(document.content))
    total = len(reader.pages)

    def run(pages: Sequence[int]) -> str:
        whole = len(pages) == total
        content = document.content if whole else _page_subset(reader, pages)
        if on_status and not whole:
            on_status(f"Trascrizione di {document.name}: pagine {pages[0] + 1}-{pages[-1] + 1}…")
        return _transcribe_chunk(document.name, content, llm, on_status)

    def split(first: int, second: int) -> None:
        if on_status:
            on_status(f"{document.name}: risposta troppo lunga, divisione in {first} + {second} pagine…")

    text = "\n\n".join(
        part for part in split_on_truncation(list(range(total)), run, on_split=split) if part
    )
    if not text:
        raise DocumentReadError(f"{document.name}: trascrizione vuota.")
    return text


def make_pdf_reader(
    llm_factory: Callable[[], JsonLlmClient],
    on_status: StatusCallback | None = None,
    on_fallback: Callable[[str, str], None] | None = None,
) -> Callable[[SourceDocument], str]:
    """Lettore dei PDF per ``read_documents_tolerant``: Gemini, con ripiego sul testo del PDF.

    Una trascrizione già fatta dello stesso PDF (stesso file, prompt e modello) si riusa dalla
    cache senza chiamare Gemini. Se Gemini non riesce (errore, risposta troncata o vuota) il
    PDF viene letto con l'estrazione standard e ``on_fallback(nome, motivo)`` lo segnala.
    ``llm_factory`` è chiamata una sola volta, solo se serve; il lettore può essere usato da
    più thread insieme.
    """
    client: list[JsonLlmClient] = []
    lock = threading.Lock()

    def read(document: SourceDocument) -> str:
        key = doc_cache.make_key(
            document.content, build_pdf_transcription_prompt(), doc_cache.model_name()
        )
        cached = doc_cache.get(_CACHE_NAMESPACE, key)
        if cached:
            if on_status:
                on_status(f"Trascrizione di {document.name} riutilizzata dalla cache")
            return cached
        try:
            with lock:
                if not client:
                    client.append(llm_factory())
            if on_status:
                on_status(f"Trascrizione di {document.name} con Gemini…")
            text = transcribe_pdf(document, client[0], on_status)
            doc_cache.put(_CACHE_NAMESPACE, key, text)
            return text
        except Exception as exc:
            if on_fallback:
                on_fallback(document.name, f"{type(exc).__name__}: {exc}")
            return extract_text(document)  # DocumentReadError if there is no text either

    return read
