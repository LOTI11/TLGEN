"""Schemi delle risposte richieste a Gemini nella generazione dei casi di test.

Vengono passati al modello come ``response_schema``: la risposta è JSON con
esattamente questi campi e questi valori ammessi. I campi di tracciabilità
(initiative_id, epic_id, ...) non sono qui perché li compila il codice a
partire dal requisito (vedi ``services.test_case_generation``).
"""

from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel

from models.TestCase import StepType


class CaseKind(str, Enum):
    FUNZIONALE = "Funzionale"
    INTEGRATO = "Integrato"


# --------------------------------------------------------------- fase A: elenco


class OutlineCase(BaseModel):
    """Un caso di test individuato, senza step."""

    requirement_ref: str  # riferimento del requisito nel prompt, es. "R2"
    test_case_title: str
    scenario_test_case: str
    test_type: CaseKind
    covered_conditions: list[str]  # condizioni verificate (acceptance criteria, regole, stati)


class RemovedCase(BaseModel):
    """Caso da togliere dalla test list perché un'istruzione dell'utente lo chiede."""

    case_ref: str  # riferimento del caso nel prompt, es. "T3"
    reason: str  # istruzione che lo richiede


class InstructionActionsResponse(BaseModel):
    """Casi da aggiungere o togliere per applicare le istruzioni dell'utente."""

    add: list[OutlineCase]  # requirement_ref non si usa: i casi non derivano da un requisito
    remove: list[RemovedCase]
    notes: list[str]  # istruzioni di aggiunta/rimozione riconosciute e come sono state applicate


class NotCoveredRequirement(BaseModel):
    """Requisito per cui il modello non ha generato nessun caso, con il motivo."""

    requirement_ref: str  # riferimento del requisito nel prompt, es. "R2"
    reason: str  # perché non è coperto (es. descrizione troppo generica, criteri mancanti)
    suggestion: str  # cosa può fare l'utente per renderlo coprabile


class OutlineResponse(BaseModel):
    test_cases: list[OutlineCase]
    not_covered: list[NotCoveredRequirement]  # [] se ogni requisito ha almeno un caso


# --------------------------------------------------------------- fase B: step


class DetailStep(BaseModel):
    step_number: int
    step_type: StepType
    step_name: str
    actions_and_data: str
    expected_result: str


class DetailCase(BaseModel):
    case_ref: str  # riferimento del caso nel prompt, es. "C3"
    description_notes: str
    steps: list[DetailStep]


class DetailResponse(BaseModel):
    test_cases: list[DetailCase]


# ------------------------------------------------- consolidamento dei requisiti


class ReportCategory(str, Enum):
    """Categorie del Report che il modello può segnalare (vedi ``services.processing_report``)."""

    CONFLITTO_FONTI = "conflitto_fonti"
    CONFLITTO_SECONDARI = "conflitto_secondari"
    POSSIBILE_DUPLICATO = "possibile_duplicato"
    AMBIGUO = "ambiguo"
    NON_UTILIZZATO = "non_utilizzato"


class MergedRequirement(BaseModel):
    """Requisito unico risultante dall'unione di requisiti simili di documenti diversi."""

    title: str
    description: str
    acceptance_criteria: list[str]
    business_rules: list[str]
    systems: list[str]
    platforms: list[str]


class MergeGroup(BaseModel):
    requirement_refs: list[str]  # riferimenti dei requisiti uniti, es. ["R2", "R7"]
    merged: MergedRequirement
    reason: str


class ReportEntry(BaseModel):
    category: ReportCategory
    requirement_ref: str  # riferimento del requisito coinvolto, es. "R3" ("" se nessuno)
    requirement: str  # titolo del requisito (usato solo se il riferimento non è valido)
    sources: list[str]
    primary_value: str
    other_value: str
    primary_source: str  # documento della fonte prioritaria (valore mantenuto); "" se non applicabile
    other_source: str  # documento della fonte con il valore scartato o contestato
    decision: str
    reason: str
    suggestion: str  # cosa può fare l'utente per risolvere ("" se nulla)


class ConsolidationResponse(BaseModel):
    merges: list[MergeGroup]
    report: list[ReportEntry]


# ------------------------------------------------ descrizione delle immagini


class ImageDescription(BaseModel):
    id: int  # numero dell'immagine nella richiesta ("IMMAGINE 3" -> 3)
    description: str  # "" se l'immagine è solo decorativa


class ImageDescriptionsResponse(BaseModel):
    images: list[ImageDescription]


# --------------------------------------------------- estrazione dei requisiti


class SourceFileEntry(BaseModel):
    file_name: str


class ExtractedRequirement(BaseModel):
    """Un requisito, con i campi esatti richiesti da parser.md (i null restano null)."""

    source: str
    source_id: str
    iniziativa_id: Optional[str]
    epic_id: Optional[str]
    user_requirement_id: Optional[str]
    jira_id: Optional[str]
    confluence_id: Optional[str]
    title: str
    description: str
    acceptance_criteria: list[str]
    business_rules: list[str]
    systems: list[str]
    platforms: list[str]
    source_reference: Optional[str]


class RequirementsResponse(BaseModel):
    source_files: list[SourceFileEntry]
    requirements: list[ExtractedRequirement]


# ------------------------------------------- verifiche delle schermate (UI)


class ScreenCheck(BaseModel):
    """Un caso di verifica di una schermata (o di una sua variante di stato) del design."""

    screen_ref: str  # riferimento della schermata nel prompt, es. "U2"
    test_case_title: str
    scenario_test_case: str
    covered_conditions: list[str]  # cosa si verifica: testi, etichette, CTA, messaggi, navigazione


class ScreenChecksResponse(BaseModel):
    checks: list[ScreenCheck]


# ----------------------------------------- verifica delle istruzioni dell'utente


class InstructionCheckKind(str, Enum):
    """Come si verifica una voce: con un controllo del codice o con la valutazione del modello."""

    TITOLO_LUNGHEZZA_MIN = "titolo_lunghezza_min"
    TITOLO_LUNGHEZZA_MAX = "titolo_lunghezza_max"
    CASI_AGGIUNTI = "casi_aggiunti"
    CASI_RIMOSSI = "casi_rimossi"
    ALTRO = "altro"


class InstructionItem(BaseModel):
    """Una richiesta singola estratta dalle istruzioni dell'utente."""

    id: str
    text: str
    kind: InstructionCheckKind
    value: Optional[int]  # numero indicato dall'utente per quel controllo (null se non c'è)


class InstructionItemsResponse(BaseModel):
    items: list[InstructionItem]


class InstructionVerdictStatus(str, Enum):
    RISPETTATA = "rispettata"
    PARZIALE = "parziale"
    NON_RISPETTATA = "non_rispettata"
    NON_VERIFICATA = "non_verificata"


class InstructionVerdict(BaseModel):
    id: str
    status: InstructionVerdictStatus
    evidence: str
    suggestion: str


class InstructionJudgeResponse(BaseModel):
    verdicts: list[InstructionVerdict]
