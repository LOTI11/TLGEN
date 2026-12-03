"""Interruzione della generazione: stop dell'utente (o browser chiuso) e blocco delle chiamate.

``PipelineCancelled`` estende ``BaseException`` di proposito: i blocchi ``except Exception``
sparsi nel codice (ripiego sul testo del PDF, user story fallite, ...) non devono
inghiottire uno stop, che deve arrivare fino alla pipeline.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from services.llm_types import TruncatedResponseError

STOP_MESSAGE = "Stopped by the user"
BROWSER_CLOSED_MESSAGE = "Stopped: the browser page was closed or lost"


class PipelineCancelled(BaseException):
    """La generazione è stata interrotta."""


class CancelToken:
    """Segnale di stop condiviso tra l'interfaccia e il thread della pipeline.

    ``heartbeat_timeout``: se l'interfaccia non chiama ``heartbeat()`` per più di questi
    secondi (scheda chiusa, connessione persa) la generazione viene fermata da sola,
    per non continuare a consumare chiamate che nessuno sta guardando.
    """

    def __init__(self, heartbeat_timeout: float | None = None) -> None:
        self._event = threading.Event()
        self._heartbeat_timeout = heartbeat_timeout
        self._last_seen = time.monotonic()
        self.reason = STOP_MESSAGE

    def cancel(self, reason: str = STOP_MESSAGE) -> None:
        if not self._event.is_set():
            self.reason = reason
            self._event.set()

    def heartbeat(self) -> None:
        self._last_seen = time.monotonic()

    @property
    def cancelled(self) -> bool:
        if self._event.is_set():
            return True
        timeout = self._heartbeat_timeout
        if timeout is not None and time.monotonic() - self._last_seen > timeout:
            self.cancel(BROWSER_CLOSED_MESSAGE)
            return True
        return False

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise PipelineCancelled(self.reason)

    def wait(self, seconds: float, step: float = 0.25) -> None:
        """Attesa interrompibile: controlla lo stop ogni ``step`` secondi."""
        deadline = time.monotonic() + seconds
        while True:
            self.raise_if_cancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(step, remaining))


class CancellableLlm:
    """Client JSON che passa il segnale di stop a ogni richiesta (vedi ``GeminiService``).

    ``on_result`` riceve il risultato di ogni richiesta, comprese quelle troncate (che i
    token li hanno consumati): serve a contare i token usati da ogni fase.
    """

    def __init__(
        self, llm: Any, token: CancelToken, on_result: Callable[[Any], None] | None = None
    ) -> None:
        self.llm = llm
        self.token = token
        self.on_result = on_result

    def generate_json(self, prompt: str, **kwargs: Any) -> Any:
        self.token.raise_if_cancelled()
        try:
            result = self.llm.generate_json(prompt, cancel=self.token, **kwargs)
        except TruncatedResponseError as exc:
            if self.on_result:
                self.on_result(exc.result)
            raise
        if self.on_result:
            self.on_result(result)
        return result
