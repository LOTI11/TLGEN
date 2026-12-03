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


class OutlineResponse(BaseModel):
    test_cases: list[OutlineCase]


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
    decision: str
    reason: str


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
