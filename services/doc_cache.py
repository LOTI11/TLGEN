"""Cache su disco dei risultati delle chiamate a Gemini che dipendono solo dal file.

Una trascrizione di PDF o la descrizione di un'immagine non cambiano se il file, il prompt
e il modello sono gli stessi: riusarle evita di ripagare la stessa chiamata a ogni
esecuzione. La chiave è l'impronta (SHA-256) di file, prompt e modello.

I file stanno in ``data/input/cache`` (cartella ignorata da git, come gli altri dati dei
documenti cliente). Per rifare tutto da zero basta eliminare la cartella oppure
impostare la variabile d'ambiente ``TLGEN_NO_CACHE=1``.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from services.json_generation import DATA_INPUT

CACHE_DIR = DATA_INPUT / "cache"


def model_name() -> str:
    """Modello Gemini in uso (fa parte della chiave: un altro modello, un'altra risposta)."""
    return os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")


def enabled() -> bool:
    return os.environ.get("TLGEN_NO_CACHE", "").strip().lower() not in {"1", "true", "yes"}


def make_key(*parts: bytes | str) -> str:
    """Impronta di ``parts`` (ogni parte separata, per non confondere ``ab|c`` con ``a|bc``)."""
    digest = hashlib.sha256()
    for part in parts:
        data = part if isinstance(part, bytes) else part.encode("utf-8")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def _path(namespace: str, key: str, cache_dir: Path | None) -> Path:
    return (cache_dir or CACHE_DIR) / namespace / f"{key}.txt"


def get(namespace: str, key: str, cache_dir: Path | None = None) -> str | None:
    if not enabled():
        return None
    try:
        return _path(namespace, key, cache_dir).read_text(encoding="utf-8")
    except OSError:
        return None


def put(namespace: str, key: str, text: str, cache_dir: Path | None = None) -> None:
    """Salva ``text``; un errore di scrittura non deve mai bloccare la generazione."""
    if not enabled():
        return
    path = _path(namespace, key, cache_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
