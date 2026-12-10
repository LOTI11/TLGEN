"""Descrizione con Gemini delle immagini di Word ed Excel e lettore dei documenti Office.

Il testo di un Word o di un Excel lo legge il codice (``services.office_reading``); Gemini
interviene solo per le immagini, che già filtrate (dimensione minima, duplicati, tetto per
documento) vengono descritte e sostituiscono i segnaposto nel testo. Le descrizioni
si salvano in cache (``services.doc_cache``): la stessa immagine non si ripaga.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from models.llm_schemas import ImageDescriptionsResponse
from services import doc_cache
from services.input_preparation import DocumentReadError, SourceDocument
from services.json_generation import JsonGenerationError, request_json, split_on_truncation
from services.llm_types import JsonLlmClient, StatusCallback
from services.office_reading import OfficeContent, OfficeImage, read_docx_content, read_xlsx_content
from services.processing_report import make_item
from services.prompt_builder import build_image_description_prompt

IMAGES_PER_REQUEST = 8
IMAGE_THINKING_BUDGET = 1024
_CACHE_NAMESPACE = "image"


def _describe_chunk(
    images: Sequence[OfficeImage], llm: JsonLlmClient, on_status: StatusCallback | None, prompt: str
) -> dict[int, str]:
    expected = {image.id for image in images}
    parsed: list[ImageDescriptionsResponse] = []

    def check(data: Any) -> None:
        try:
            response = ImageDescriptionsResponse.model_validate(data)
        except ValidationError as exc:
            raise JsonGenerationError(f"descrizioni non valide ({exc.error_count()} errori)") from exc
        if {item.id for item in response.images} != expected:
            raise JsonGenerationError(f"immagini attese {sorted(expected)}")
        parsed[:] = [response]

    request_json(
        llm,
        prompt,
        files=[(f"IMMAGINE {image.id}", image.data, image.mime) for image in images],
        schema=ImageDescriptionsResponse,
        thinking_budget=IMAGE_THINKING_BUDGET,
        check=check,
        on_status=on_status,
    )
    return {item.id: item.description.strip() for item in parsed[0].images}


def describe_images(
    images: Sequence[OfficeImage], llm: JsonLlmClient, on_status: StatusCallback | None = None,
    cache_dir: Path | None = None,
) -> dict[int, str]:
    """Descrizione di ogni immagine (id -> testo, "" se decorativa); usa la cache quando può."""
    prompt = build_image_description_prompt()
    descriptions: dict[int, str] = {}
    missing: list[OfficeImage] = []
    for image in images:
        key = doc_cache.make_key(image.data, prompt, doc_cache.model_name())
        cached = doc_cache.get(_CACHE_NAMESPACE, key, cache_dir)
        if cached is None:
            missing.append(image)
        else:
            descriptions[image.id] = cached

    def run(subset: Sequence[OfficeImage]) -> dict[int, str]:
        return _describe_chunk(subset, llm, on_status, prompt)

    chunks = [missing[i : i + IMAGES_PER_REQUEST] for i in range(0, len(missing), IMAGES_PER_REQUEST)]
    by_id = {image.id: image for image in missing}
    for chunk in chunks:
        for part in split_on_truncation(chunk, run):
            for image_id, text in part.items():
                descriptions[image_id] = text
                image = by_id[image_id]
                doc_cache.put(
                    _CACHE_NAMESPACE,
                    doc_cache.make_key(image.data, prompt, doc_cache.model_name()),
                    text,
                    cache_dir,
                )
    return descriptions


def make_office_reader(
    llm_factory: Callable[[], JsonLlmClient],
    on_status: StatusCallback | None = None,
    on_issue: Callable[[dict[str, Any]], None] | None = None,
) -> Callable[[SourceDocument], str]:
    """Lettore di .docx/.xlsx per ``read_documents_tolerant``: testo dal codice, immagini da Gemini.

    Senza immagini da descrivere Gemini non viene mai contattato. ``on_issue`` riceve le voci
    del Report: cosa è stato ignorato e le immagini che Gemini non ha potuto descrivere.
    """
    client: list[JsonLlmClient] = []
    lock = threading.Lock()

    def read(document: SourceDocument) -> str:
        suffix = Path(document.name).suffix.lower()
        reader = read_docx_content if suffix == ".docx" else read_xlsx_content
        try:
            content: OfficeContent = reader(document.content)
        except Exception as exc:  # file corrotto, cifrato, ...
            raise DocumentReadError(f"{document.name}: lettura non riuscita ({exc}).") from exc

        if content.notes and on_issue:
            on_issue(
                make_item(
                    "non_utilizzato",
                    sources=[document.name],
                    other_value="\n".join(content.notes),
                    decision="Usato il contenuto leggibile; il resto è stato ignorato",
                    reason="Contenuto non leggibile, decorativo o oltre i limiti di lettura",
                )
            )

        text = content.plain_text
        if content.images:
            try:
                with lock:
                    if not client:
                        client.append(llm_factory())
                if on_status:
                    on_status(f"Descrizione di {len(content.images)} immagini di {document.name} con Gemini…")
                descriptions = describe_images(content.images, client[0], on_status)
                text = content.render(descriptions)
            except Exception as exc:  # PipelineCancelled non è un Exception: passa oltre
                if on_issue:
                    on_issue(
                        make_item(
                            "errore_elaborazione",
                            sources=[document.name],
                            decision="Immagini non analizzate: usato solo il testo",
                            reason=f"{type(exc).__name__}: {exc}",
                        )
                    )
        if not text.strip():
            raise DocumentReadError(f"{document.name}: nessun testo estratto.")
        return text

    return read
