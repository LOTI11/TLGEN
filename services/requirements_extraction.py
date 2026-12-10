"""Estrazione dei requisiti dalle user story (prompt 1), con risposta sempre completa.

Due modalità:

- **un'unica richiesta** con tutti i documenti (un solo documento, o ``per_document=False``).
  Se la risposta supera il massimo di token in uscita, i documenti vengono divisi in due
  gruppi (e così via) e i requisiti uniti: nessun requisito viene perso per un troncamento;
- **una richiesta per documento, in parallelo** (``per_document=True``): ogni documento si
  analizza da solo e il ``source_id`` è sempre il suo; il confronto tra documenti lo fa poi
  lo stage di consolidamento.

La risposta ha sempre la forma dello schema ``RequirementsResponse``: il JSON non può essere
malformato e i campi sono quelli attesi dal resto della pipeline.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from models.llm_schemas import RequirementsResponse
from services.json_generation import (
    DATA_INPUT,
    REQUIREMENTS_JSON_FILE,
    REQUIREMENTS_RAW_FILE,
    JsonGenerationError,
    request_json,
    require_list,
    save_json,
    split_on_truncation,
)
from services.llm_types import JsonLlmClient, StatusCallback
from services.prompt_builder import (
    REQUIREMENTS_PROMPT_FINAL,
    InitiativeData,
    build_requirements_prompt,
)

REQUIREMENTS_THINKING_BUDGET = 8192
# Richieste contemporanee nella modalità per documento (oltre si rischia il limite di quota).
EXTRACTION_WORKERS = 3
# Risposte grezze della modalità per documento (una per documento).
REQUIREMENTS_RAW_DIR = DATA_INPUT / "requirementsRaw"


@dataclass(frozen=True)
class RequirementsExtraction:
    data: dict[str, Any]
    text: str  # JSON formattato, come salvato su file
    parts: int
    usage: list[str]


def merge_requirement_parts(parts: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if len(parts) == 1:
        return parts[0]
    return {
        "source_files": [f for part in parts for f in part.get("source_files") or []],
        "requirements": [r for part in parts for r in part.get("requirements") or []],
    }


def _check(data: Any) -> None:
    require_list(data, "requirements")


def extract_requirements(
    document_texts: Sequence[str],
    initiative: InitiativeData,
    llm: JsonLlmClient,
    on_status: StatusCallback | None = None,
    raw_file: Path = REQUIREMENTS_RAW_FILE,
    json_file: Path = REQUIREMENTS_JSON_FILE,
    prompt_file: Path | None = REQUIREMENTS_PROMPT_FINAL,
    per_document: bool = False,
    max_workers: int = EXTRACTION_WORKERS,
    raw_dir: Path = REQUIREMENTS_RAW_DIR,
    finalize: Callable[[dict[str, Any]], None] | None = None,
) -> RequirementsExtraction:
    """Estrae i requisiti dai documenti (testo già racchiuso tra FILE / FINE FILE).

    ``finalize`` riceve i dati uniti e li modifica sul posto prima del salvataggio (es. per
    impostare ``source`` e gli ID in base all'origine dei documenti).
    """
    usage: list[str] = []
    usage_lock = threading.Lock()

    def request(prompt: str, raw: Path | None) -> dict[str, Any]:
        data, result = request_json(
            llm,
            prompt,
            schema=RequirementsResponse,
            thinking_budget=REQUIREMENTS_THINKING_BUDGET,
            raw_file=raw,
            check=_check,
            on_status=on_status,
        )
        with usage_lock:
            usage.append(result.usage())
        return data

    def run(subset: Sequence[str]) -> dict[str, Any]:
        prompt = build_requirements_prompt("\n".join(subset), initiative, output_file=prompt_file)
        if on_status:
            on_status(f"Estrazione dei requisiti da {len(subset)} documenti…")
        return request(prompt, raw_file)

    def split(first: int, second: int) -> None:
        if on_status:
            on_status(f"Risposta troppo lunga: documenti divisi in {first} + {second}…")

    if per_document and len(document_texts) > 1:
        parts = _extract_per_document(document_texts, initiative, request, on_status, max_workers, raw_dir)
    else:
        parts = split_on_truncation(list(document_texts), run, on_split=split)
    data = merge_requirement_parts(parts)
    if not data.get("requirements"):
        raise JsonGenerationError("Il modello non ha estratto alcun requisito dai documenti.")
    if finalize:
        finalize(data)
    return RequirementsExtraction(data, save_json(data, json_file), len(parts), usage)


def _extract_per_document(
    document_texts: Sequence[str],
    initiative: InitiativeData,
    request: Any,
    on_status: StatusCallback | None,
    max_workers: int,
    raw_dir: Path,
) -> list[dict[str, Any]]:
    """Una richiesta per documento, in parallelo; risultati nell'ordine dei documenti."""
    total = len(document_texts)
    done = 0
    lock = threading.Lock()
    if raw_dir.is_dir():
        for old in raw_dir.glob("*.json"):
            old.unlink()

    def one(number: int, text: str) -> dict[str, Any]:
        nonlocal done
        prompt = build_requirements_prompt(text, initiative, output_file=None)
        raw = raw_dir / f"{number:02d}_requirements.json"
        data = split_on_truncation([text], lambda _items: request(prompt, raw))[0]
        with lock:
            done += 1
            if on_status:
                on_status(f"Estrazione dei requisiti, una richiesta per documento: {done}/{total} completati…")
        return data

    if on_status:
        on_status(f"Estrazione dei requisiti, una richiesta per documento: 0/{total} completati…")
    pool = ThreadPoolExecutor(max_workers=max(1, max_workers), thread_name_prefix="tlgen-extract")
    try:
        futures = [pool.submit(one, n, t) for n, t in enumerate(document_texts, start=1)]
        results = [future.result() for future in futures]
    except BaseException:  # errore o stop: i documenti non ancora avviati non partono
        pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown()
    return results
