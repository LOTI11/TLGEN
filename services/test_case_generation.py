"""Generazione della test list in più richieste, con risposte sempre complete.

Una sola risposta del modello non può contenere un'intera test list (massimo di
circa 65.000 token in uscita, ragionamento incluso). Il lavoro è quindi diviso
dal codice:

1. i requisiti sono raggruppati per user story (``source_id``), ognuna con le sole
   schermate UI collegate;
2. fase A: per ogni user story il modello individua l'elenco dei casi (senza step);
   se un requisito resta senza casi viene richiesto un elenco solo per quello;
3. fase B: gli step vengono generati a gruppi di pochi casi;
4. ogni caso è controllato rispetto allo standard (tipi di step, ordine, campi
   vuoti, riferimenti interni); i casi non conformi vengono rigenerati con
   l'elenco degli errori;
5. i campi di tracciabilità sono compilati dal codice a partire dal requisito,
   secondo le regole del prompt (iniziativa, epica, requisito utente, macro area,
   use case, id3, scenario, durata).

Ogni risposta troncata viene divisa a metà (``split_on_truncation``): non arriva
mai all'export un caso incompleto.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from models.TestCase import StepType, TestCase
from models.llm_schemas import (
    CaseKind,
    DetailCase,
    InstructionActionsResponse,
    DetailResponse,
    OutlineCase,
    OutlineResponse,
    ScreenChecksResponse,
)
from services.processing_report import make_item
from services.json_generation import (
    DATA_INPUT,
    TEST_CASES_JSON_FILE,
    JsonGenerationError,
    request_json,
    save_json,
    split_on_truncation,
)
from services.llm_types import JsonLlmClient, StatusCallback
from services.prompt_builder import (
    TEST_CASES_PROMPT_DIR,
    InitiativeData,
    build_detail_prompt,
    build_granular_prompt,
    build_instruction_actions_prompt,
    build_outline_prompt,
    build_screen_checks_prompt,
)

OUTLINE_THINKING_BUDGET = 8192
DETAIL_THINKING_BUDGET = 6144
SCREENS_THINKING_BUDGET = 4096
# Casi per richiesta nella fase B: circa 5 x 25 step x 110 token = 14.000 token,
# molto sotto il massimo in uscita anche con il ragionamento.
DETAIL_BATCH_SIZE = 5
# Nuovi tentativi per un caso che non rispetta lo standard.
MAX_FIX_ATTEMPTS = 2
# Sgranulatura: se i casi sono meno del numero desiderato si chiedono altri casi spezzando quelli
# raggruppati. Al massimo GRANULAR_ROUNDS giri per user story, GRANULAR_BATCH casi per giro.
GRANULAR_ROUNDS = 4
GRANULAR_BATCH = 60

TEST_CASES_RAW_DIR = DATA_INPUT / "testCasesRaw"
TEST_CASES_PARTIAL_FILE = DATA_INPUT / "jsonAI" / "test_cases_partial.json"

# Valori fissi del prompt (sezione TRACCIABILITÀ REQUISITO -> TEST CASE).
SCENARIO_FUNCTIONALITY = "Scenario"
ESTIMATED_DURATION = "00:20"

_REQUIREMENT_FIELDS = (
    "jira_id",
    "confluence_id",
    "title",
    "description",
    "acceptance_criteria",
    "business_rules",
    "systems",
    "platforms",
    "source_reference",
)
_SCREEN_FIELDS = ("screen_id", "name", "state", "purpose", "elements", "messages", "navigation")
_INTERNAL_REF = re.compile(r"\b(?:P\d+-)?[RCS]\d{1,3}\b")


# ------------------------------------------------------------------ piano


@dataclass
class UserStory:
    source_id: str
    requirements: list[dict[str, Any]]  # requisiti originali, nell'ordine del JSON
    ui_spec: dict[str, Any] | None = None
    target: int | None = None  # casi desiderati per questa user story (None = decide il modello)

    @property
    def label(self) -> str:
        return use_case_name(self.source_id)

    @property
    def weight(self) -> int:
        return sum(
            1 + len(r.get("acceptance_criteria") or []) + len(r.get("business_rules") or [])
            for r in self.requirements
        )

    def ref(self, index: int) -> str:
        return f"R{index + 1}"

    def payload(
        self, indexes: Sequence[int] | None = None, with_ref: bool = True
    ) -> list[dict[str, Any]]:
        """Requisiti come li vede il modello: campi funzionali (niente ID utente).

        ``ref`` (R1, R2, ...) serve solo nella fase A per collegare i casi ai requisiti;
        nella fase B non viene passato, altrimenti il modello lo cita nei testi.
        """
        chosen = range(len(self.requirements)) if indexes is None else indexes
        return [
            {
                **({"ref": self.ref(i)} if with_ref else {}),
                **{k: self.requirements[i].get(k) for k in _REQUIREMENT_FIELDS},
            }
            for i in chosen
        ]


def normalize_title(title: str) -> str:
    """Titolo confrontabile: senza maiuscole, accenti e punteggiatura (due titoli uguali = stesso caso)."""
    text = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def screen_key(screen: Mapping[str, Any]) -> str:
    """Identità di una schermata: la stessa schermata collegata a più documenti ha la stessa chiave."""
    return hashlib.sha1(json.dumps(screen, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def use_case_name(source_id: str) -> str:
    """source_id senza estensione del file (regola di requirement_use_case)."""
    name = (source_id or "").strip()
    return re.sub(r"\.(md|pdf|docx|xlsx|json|txt)$", "", name, flags=re.IGNORECASE)


def _story_key(source_id: str) -> str:
    return re.sub(r"\s+", " ", use_case_name(source_id)).strip().casefold()


def _clean(value: Any) -> Any:
    """Toglie valori vuoti (null, "", []) per non sprecare token."""
    if isinstance(value, dict):
        cleaned = {k: _clean(v) for k, v in value.items()}
        return {k: v for k, v in cleaned.items() if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [c for c in (_clean(v) for v in value) if c not in (None, "", [], {})]
    return value


def _screen_label(screen: Mapping[str, Any]) -> str:
    name = str(screen.get("name") or "").strip() or "Schermata senza nome"
    state = str(screen.get("state") or "").strip()
    return f"{name} ({state})" if state and state.casefold() != "default" else name


def ui_for_story(ui_spec: Mapping[str, Any] | None, source_id: str) -> dict[str, Any] | None:
    """Schermate e flussi collegati alla user story, in forma compatta; None se nessuno.

    Gli screen_id non vengono passati al modello (finirebbero negli step): ogni
    riferimento a una schermata, anche nella navigazione e nei flussi, diventa il
    suo nome (con lo stato, se non è quello di default).
    """
    if not ui_spec:
        return None
    key = _story_key(source_id)
    all_screens = ui_spec.get("screens") or []
    labels = {s.get("screen_id"): _screen_label(s) for s in all_screens}

    def linked(item: Mapping[str, Any]) -> bool:
        return any(_story_key(s) == key for s in item.get("requirement_source_ids") or [])

    flows = [f for f in ui_spec.get("flows") or [] if linked(f)]
    flow_screens = {s for f in flows for s in f.get("screen_ids") or []}
    screens = []
    for screen in all_screens:
        if not (linked(screen) or screen.get("screen_id") in flow_screens):
            continue
        item = {k: screen.get(k) for k in _SCREEN_FIELDS if k not in ("screen_id", "navigation")}
        item["navigation"] = [
            {
                "trigger_label": nav.get("trigger_label"),
                "target_screen": labels.get(nav.get("target_screen_id"))
                or nav.get("target_description"),
            }
            for nav in screen.get("navigation") or []
        ]
        screens.append(item)
    if not screens:
        return None
    return _clean(
        {
            "screens": screens,
            "flows": [
                {
                    "name": f.get("name"),
                    "screens": [labels.get(s, s) for s in f.get("screen_ids") or []],
                    "description": f.get("description"),
                }
                for f in flows
            ],
        }
    )


def plan_user_stories(
    requirements_data: Mapping[str, Any], ui_spec: Mapping[str, Any] | None = None
) -> list[UserStory]:
    """Raggruppa i requisiti per user story, nell'ordine in cui compaiono."""
    stories: dict[str, UserStory] = {}
    for requirement in requirements_data.get("requirements") or []:
        source_id = str(requirement.get("source_id") or "senza user story")
        story = stories.setdefault(_story_key(source_id), UserStory(source_id, []))
        story.requirements.append(requirement)
    for story in stories.values():
        story.ui_spec = ui_for_story(ui_spec, story.source_id)
    return list(stories.values())


def allocate_targets(stories: Sequence[UserStory], total: int | None) -> None:
    """Con un numero desiderato: lo ripartisce tra le user story in base alla complessità.

    Metodo dei resti più grandi (la somma è sempre ``total``); se il numero lo
    consente ogni user story ha almeno un caso.
    """
    for story in stories:
        story.target = None
    if not total or total < 1 or not stories:
        return
    minimum = 1 if total >= len(stories) else 0
    remaining = total - minimum * len(stories)
    weights = [s.weight for s in stories]
    shares = [remaining * w / sum(weights) for w in weights]
    counts = [minimum + int(share) for share in shares]
    leftover = total - sum(counts)
    order = sorted(range(len(stories)), key=lambda i: shares[i] - int(shares[i]), reverse=True)
    for i in order[:leftover]:
        counts[i] += 1
    for story, count in zip(stories, counts):
        story.target = count


# ------------------------------------------------------------------ controlli


def check_standards(case: DetailCase, test_type: CaseKind) -> list[str]:
    """Regole dello standard verificabili dal codice; lista vuota = caso conforme."""
    issues: list[str] = []
    steps = case.steps
    if not steps:
        return ["il caso non ha step."]
    types = [s.step_type for s in steps]

    if not case.description_notes.strip():
        issues.append("description_notes è vuoto.")
    elif _INTERNAL_REF.search(case.description_notes):
        issues.append(
            "description_notes contiene un riferimento interno "
            f"('{_INTERNAL_REF.search(case.description_notes).group(0)}'); "
            "cita il requisito con il suo titolo."
        )
    if types[0] != StepType.ATTIVITA_PRELIMINARI_PRECONDIZIONI:
        issues.append('il primo step deve essere "Attività Preliminari e/o Precondizioni".')
    if types.count(StepType.STATO_BASE) != 1:
        issues.append('deve esserci esattamente uno step "Stato Base".')
    else:
        base = types.index(StepType.STATO_BASE)
        if any(t != StepType.ATTIVITA_PRELIMINARI_PRECONDIZIONI for t in types[:base]):
            issues.append('prima dello "Stato Base" sono ammesse solo precondizioni.')
        if StepType.ATTIVITA_PRELIMINARI_PRECONDIZIONI in types[base + 1 :]:
            issues.append('le precondizioni devono precedere lo "Stato Base".')
    if StepType.AZIONE not in types:
        issues.append('manca almeno uno step "Azione".')
    if StepType.VERIFICA_INTERNA not in types:
        issues.append('manca almeno uno step "Verifica interna".')
    has_external = StepType.VERIFICA_ESTERNA in types
    if test_type == CaseKind.INTEGRATO and not has_external:
        issues.append('il test è Integrato: serve almeno uno step "Verifica esterna".')
    if test_type == CaseKind.FUNZIONALE and has_external:
        issues.append('il test è Funzionale: non sono ammessi step "Verifica esterna".')

    for number, step in enumerate(steps, start=1):
        for name in ("step_name", "actions_and_data", "expected_result"):
            text = getattr(step, name)
            if not text.strip():
                issues.append(f"step {number}: {name} è vuoto.")
            elif _INTERNAL_REF.search(text):
                issues.append(
                    f"step {number}: {name} contiene un riferimento interno "
                    f"('{_INTERNAL_REF.search(text).group(0)}'); usa il nome della schermata."
                )
    return issues


# ------------------------------------------------------------------ generazione


@dataclass
class _Case:
    """Un caso durante la generazione."""

    ref: str  # C1, C2, ... (univoco nella user story)
    requirement_index: int | None  # None: verifica di una schermata, collegata al documento
    outline: OutlineCase
    detail: DetailCase | None = None
    issues: list[str] = field(default_factory=list)
    origin: str | None = None  # "instructions": caso aggiunto da un'istruzione dell'utente
    screen: str | None = None  # nome (e stato) della schermata verificata, solo per i casi UI

    def payload(self, story: UserStory) -> dict[str, Any]:
        if self.requirement_index is None:  # il "requisito" è il documento della user story
            requirement_title = story.label
        else:
            requirement_title = story.requirements[self.requirement_index].get("title")
        return {
            "case_ref": self.ref,
            "requirement_title": requirement_title,
            "test_case_title": self.outline.test_case_title,
            "scenario_test_case": self.outline.scenario_test_case,
            "test_type": self.outline.test_type.value,
            "covered_conditions": self.outline.covered_conditions,
        }


@dataclass
class GenerationReport:
    data: dict[str, Any]
    text: str
    stories: int
    calls: int
    warnings: list[str]
    failed_stories: list[str] = field(default_factory=list)
    # Requisiti senza nessun caso di test, come voci del Report (requisito, fonte, motivo, suggerimento).
    uncovered: list[dict[str, Any]] = field(default_factory=list)
    # Casi aggiunti/tolti per le istruzioni dell'utente: {"added": [titoli], "removed": [...], "notes": [...]}.
    instruction_actions: dict[str, Any] = field(default_factory=dict)
    # Casi ottenuti spezzando quelli raggruppati per avvicinarsi al numero desiderato.
    granulated: int = 0


# Il "documento" dei casi aggiunti dalle istruzioni (non derivano da nessun requisito reale).
INSTRUCTIONS_SOURCE = "Istruzioni utente"
INSTRUCTIONS_REQUIREMENT_TITLE = "Istruzioni dell'utente"


NO_REASON_TEXT = "Il modello non ha generato nessun caso di test per questo requisito."
NO_SUGGESTION_TEXT = (
    "Controlla che il requisito abbia una descrizione e criteri di accettazione verificabili, "
    "poi rigenera."
)


class TestListGenerator:
    """Esegue il piano: fase A e fase B per ogni user story, poi unisce e salva."""

    __test__ = False  # not a pytest class

    def __init__(
        self,
        llm: JsonLlmClient,
        initiative: InitiativeData,
        on_status: StatusCallback | None = None,
        prompt_dir: Path | None = TEST_CASES_PROMPT_DIR,
        raw_dir: Path | None = TEST_CASES_RAW_DIR,
        partial_file: Path | None = TEST_CASES_PARTIAL_FILE,
        instructions: str = "",
        titles_only: bool = False,
        screen_checks: bool = False,
    ) -> None:
        # In più dei casi sui requisiti: un caso di verifica per ogni schermata/variante dei design.
        self.screen_checks = screen_checks
        # Unicità tra le user story: schermate già verificate e titoli già generati.
        self._screens_covered: set[str] = set()
        self._seen_titles: set[str] = set()
        self.duplicates = 0
        self.instructions = instructions
        # Solo l'elenco dei casi (fase A): niente step, niente descrizione, niente fase B.
        self.titles_only = titles_only
        self.llm = llm
        self.initiative = initiative
        self.on_status = on_status
        self.prompt_dir = prompt_dir
        self.raw_dir = raw_dir
        self.partial_file = partial_file
        self.calls = 0
        self.warnings: list[str] = []
        self.uncovered: list[dict[str, Any]] = []
        self.granulated = 0
        # Motivo indicato dal modello per un requisito non coperto: (user story, indice) -> (motivo, suggerimento).
        self._not_covered_reasons: dict[tuple[str, int], tuple[str, str]] = {}
        for directory in (prompt_dir, raw_dir):
            if directory is not None and directory.is_dir():
                for old in directory.glob("*.*"):
                    old.unlink()

    # -------------------------------------------------------------- utilità

    def _status(self, message: str) -> None:
        if self.on_status:
            self.on_status(message)

    def _files(self, story_number: int, step: str) -> tuple[Path | None, Path | None]:
        self.calls += 1
        name = f"{self.calls:03d}_US{story_number:02d}_{step}"
        prompt = self.prompt_dir / f"{name}.md" if self.prompt_dir else None
        raw = self.raw_dir / f"{name}.json" if self.raw_dir else None
        return prompt, raw

    # -------------------------------------------------------------- fase A

    def _outline(
        self,
        story: UserStory,
        number: int,
        indexes: Sequence[int],
        known_titles: Sequence[str],
        target: int | None,
        granular: tuple[list[dict[str, Any]], int] | None = None,
    ) -> list[tuple[int, OutlineCase]]:
        """Elenco dei casi; con ``granular`` = (casi esistenti, quanti ne servono) li ottiene spezzando."""
        refs = {story.ref(i): i for i in indexes}

        def run(subset: Sequence[int]) -> list[tuple[int, OutlineCase]]:
            subset_target = (
                max(1, round(target * len(subset) / len(indexes))) if target else None
            )
            prompt_file, raw_file = self._files(number, "sgranulatura" if granular else "elenco")
            if granular:
                prompt = build_granular_prompt(
                    story.payload(subset),
                    story.ui_spec,
                    granular[0],
                    known_titles,
                    granular[1],
                    output_file=prompt_file,
                    instructions=self.instructions,
                )
            else:
                prompt = build_outline_prompt(
                    story.payload(subset),
                    story.ui_spec,
                    known_titles,
                    subset_target,
                    output_file=prompt_file,
                    instructions=self.instructions,
                )
            allowed = {story.ref(i) for i in subset}
            parsed: list[OutlineCase] = []

            def check(data: Any) -> None:
                if isinstance(data, dict):
                    data.setdefault("not_covered", [])  # risposte senza il campo (vecchie o di test)
                try:
                    response = OutlineResponse.model_validate(data)
                except ValidationError as exc:
                    raise JsonGenerationError(f"elenco non valido: {exc}") from exc
                wrong = []
                for case in response.test_cases:
                    # "R1, R2" (more requirements): the first valid one is the main requirement.
                    valid = [r for r in re.findall(r"R\d+", case.requirement_ref) if r in allowed]
                    if valid:
                        case.requirement_ref = valid[0]
                    else:
                        wrong.append(case.requirement_ref)
                if wrong:
                    raise JsonGenerationError(f"requirement_ref non validi: {wrong}")
                if any(not c.test_case_title.strip() for c in response.test_cases):
                    raise JsonGenerationError("caso senza titolo")
                parsed[:] = response.test_cases
                for entry in response.not_covered:
                    ref = next(iter(re.findall(r"R\d+", entry.requirement_ref)), "")
                    if ref in allowed:
                        self._not_covered_reasons[(story.source_id, refs[ref])] = (
                            entry.reason.strip(),
                            entry.suggestion.strip(),
                        )

            request_json(
                self.llm,
                prompt,
                schema=OutlineResponse,
                thinking_budget=OUTLINE_THINKING_BUDGET,
                raw_file=raw_file,
                check=check,
                on_status=self.on_status,
            )
            return [(refs[c.requirement_ref], c) for c in parsed]

        parts = split_on_truncation(list(indexes), run, on_split=self._split_message("requirements"))
        return [item for part in parts for item in part]

    def _split_message(self, what: str):
        def message(first: int, second: int) -> None:
            self._status(f"Risposta troppo lunga: {what} divisi in {first} + {second}…")

        return message

    def _granulate(
        self,
        story: UserStory,
        number: int,
        indexes: Sequence[int],
        outline: list[tuple[int, OutlineCase]],
        known_titles: Sequence[str],
        prefix: str,
    ) -> list[tuple[int, OutlineCase]]:
        """Numero desiderato non raggiunto: altri casi spezzando quelli raggruppati.

        Solo con un numero desiderato. Ogni giro chiede al modello i casi mancanti (al
        massimo ``GRANULAR_BATCH``) mostrandogli quelli già individuati; i titoli già usati
        si scartano. Si ferma al numero, dopo ``GRANULAR_ROUNDS`` giri o quando il modello non
        trova altro: la copertura e l'assenza di duplicati restano più importanti del numero.
        """
        target = story.target
        if not target or not indexes:
            return outline
        outline = list(outline)
        for round_number in range(1, GRANULAR_ROUNDS + 1):
            missing = target - len(outline)
            if missing <= 0:
                break
            asked = min(missing, GRANULAR_BATCH)
            self._status(
                f"{prefix} · sgranulatura dei casi ({len(outline)} su {target}), giro {round_number}…"
            )
            titles = list(known_titles) + [c.test_case_title for _, c in outline]
            existing = [
                {
                    "requirement": story.ref(index),
                    "title": case.test_case_title,
                    "conditions": case.covered_conditions,
                }
                for index, case in outline
            ]
            try:
                proposed = self._outline(story, number, indexes, titles, None, granular=(existing, asked))
            except Exception as exc:  # the cases already found must not be lost for this
                self.warnings.append(
                    f"{story.label}: sgranulatura dei casi non riuscita ({type(exc).__name__}: {exc})."
                )
                break
            seen = {normalize_title(t) for t in titles}
            fresh: list[tuple[int, OutlineCase]] = []
            for index, case in proposed:
                key = normalize_title(case.test_case_title)
                if key not in seen:
                    seen.add(key)
                    fresh.append((index, case))
            fresh = fresh[:asked]
            outline += fresh
            self.granulated += len(fresh)
            if len(fresh) < max(1, asked // 10):
                break  # the model has no more distinct conditions to split
        return outline

    # ---------------------------------------------------- verifiche delle schermate

    def _screen_checks(
        self, story: UserStory, number: int, known_titles: Sequence[str], first_number: int
    ) -> list[_Case]:
        """Un caso di verifica per ogni schermata (o variante di stato) collegata alla user story.

        Il numero è limitato dal codice: al massimo una voce per schermata, qualunque cosa
        risponda il modello. Non incide sul numero di casi richiesto sui requisiti.
        """
        ui = story.ui_spec or {}
        # A screen linked to several documents is checked once, in the first user story that
        # has it: the same case is not written again for every document.
        screens = [
            s for s in (ui.get("screens") or []) if screen_key(s) not in self._screens_covered
        ]
        if not screens:
            return []
        keys = [screen_key(s) for s in screens]
        labels = {f"U{i + 1}": _screen_label(s) for i, s in enumerate(screens)}
        payload = [{"ref": f"U{i + 1}", **s} for i, s in enumerate(screens)]
        flows = list(ui.get("flows") or [])

        def run(subset: Sequence[str]) -> list[Any]:
            prompt_file, raw_file = self._files(number, "schermate")
            prompt = build_screen_checks_prompt(
                [p for p in payload if p["ref"] in subset],
                flows,
                known_titles,
                output_file=prompt_file,
                instructions=self.instructions,
            )
            parsed: list[Any] = []

            def check(data: Any) -> None:
                try:
                    response = ScreenChecksResponse.model_validate(data)
                except ValidationError as exc:
                    raise JsonGenerationError(f"verifiche non valide: {exc}") from exc
                found = [c.screen_ref.strip() for c in response.checks]
                wrong = [r for r in found if r not in subset]
                if wrong:
                    raise JsonGenerationError(f"schermate inesistenti: {wrong}")
                if len(set(found)) != len(found):
                    raise JsonGenerationError("più verifiche per la stessa schermata")
                if any(not c.test_case_title.strip() for c in response.checks):
                    raise JsonGenerationError("verifica senza titolo")
                parsed[:] = response.checks

            request_json(
                self.llm,
                prompt,
                schema=ScreenChecksResponse,
                thinking_budget=SCREENS_THINKING_BUDGET,
                raw_file=raw_file,
                check=check,
                on_status=self.on_status,
            )
            return list(parsed)

        parts = split_on_truncation(list(labels), run, on_split=self._split_message("screens"))
        answered = [item for part in parts for item in part]
        # One case per screen is the rule: the screens the model left out get one more try.
        missing = [ref for ref in labels if ref not in {c.screen_ref.strip() for c in answered}]
        if missing:
            self._status(f"US {number} · verifiche schermate per {len(missing)} schermate saltate…")
            retry = split_on_truncation(missing, run, on_split=self._split_message("screens"))
            answered += [item for part in retry for item in part]
            still = [ref for ref in labels if ref not in {c.screen_ref.strip() for c in answered}]
            if still:
                self.warnings.append(
                    f"{story.label}: nessuna verifica per le schermate "
                    + ", ".join(labels[ref] for ref in still)
                    + "."
                )
        self._screens_covered.update(keys)  # asked once: not asked again for another document
        cases = []
        for offset, check in enumerate(answered):
            ref = check.screen_ref.strip()
            outline = OutlineCase(
                requirement_ref=ref,
                test_case_title=check.test_case_title.strip(),
                scenario_test_case=check.scenario_test_case.strip(),
                test_type=CaseKind.FUNZIONALE,
                covered_conditions=[c.strip() for c in check.covered_conditions if c.strip()],
            )
            cases.append(_Case(f"C{first_number + offset}", None, outline, screen=labels[ref]))
        return cases

    # -------------------------------------------------------------- fase B

    def _detail(
        self, story: UserStory, number: int, cases: Sequence[_Case], corrections: Sequence[str] = ()
    ) -> None:
        """Genera gli step di ``cases`` (divisi a metà se la risposta è troppo lunga)."""

        def run(subset: Sequence[_Case]) -> None:
            prompt_file, raw_file = self._files(number, "step")
            prompt = build_detail_prompt(
                [c.payload(story) for c in subset],
                story.payload(
                    sorted({c.requirement_index for c in subset if c.requirement_index is not None}),
                    with_ref=False,
                ),
                story.ui_spec,
                corrections,
                output_file=prompt_file,
                instructions=self.instructions,
            )
            expected = [c.ref for c in subset]
            details: dict[str, DetailCase] = {}

            def check(data: Any) -> None:
                try:
                    response = DetailResponse.model_validate(data)
                except ValidationError as exc:
                    raise JsonGenerationError(f"step non validi: {exc}") from exc
                refs = [c.case_ref for c in response.test_cases]
                if sorted(refs) != sorted(expected):
                    raise JsonGenerationError(f"casi attesi {expected}, ricevuti {refs}")
                details.clear()
                details.update({c.case_ref: c for c in response.test_cases})

            request_json(
                self.llm,
                prompt,
                schema=DetailResponse,
                thinking_budget=DETAIL_THINKING_BUDGET,
                raw_file=raw_file,
                check=check,
                on_status=self.on_status,
            )
            for case in subset:
                case.detail = details[case.ref]
                case.issues = check_standards(case.detail, case.outline.test_type)

        split_on_truncation(list(cases), run, on_split=self._split_message("test cases"))

    def _fix(self, story: UserStory, number: int, case: _Case) -> None:
        """Rigenera un caso non conforme; tiene la versione con meno errori."""
        for attempt in range(1, MAX_FIX_ATTEMPTS + 1):
            if not case.issues:
                return
            self._status(
                f"US {number} · correzione di '{case.outline.test_case_title}' "
                f"(tentativo {attempt}/{MAX_FIX_ATTEMPTS})…"
            )
            best_detail, best_issues = case.detail, case.issues
            self._detail(story, number, [case], [f"{case.ref}: {i}" for i in best_issues])
            if len(case.issues) > len(best_issues):
                case.detail, case.issues = best_detail, best_issues

    # -------------------------------------------------------------- assemblaggio

    def _test_case(self, story: UserStory, case: _Case) -> dict[str, Any]:
        screen = case.requirement_index is None
        # Una verifica di schermata si collega al documento: i dati di tracciabilità sono quelli
        # della user story (stessi per tutti i suoi requisiti) e non ha un requisito proprio.
        requirement = story.requirements[0 if screen else case.requirement_index]
        detail = case.detail
        if detail is None and not self.titles_only:
            raise JsonGenerationError(f"caso senza dettaglio: {case.outline.test_case_title}")
        test_case = TestCase(
            initiative_id=str(requirement.get("iniziativa_id") or ""),
            application_module=self.initiative.application_module.strip() or None,
            user_requirement_id=requirement.get("user_requirement_id"),
            id1=None,
            macro_area=self.initiative.name.strip() or None,
            id2=None,
            requirement_use_case=use_case_name(str(requirement.get("source_id") or "")),
            id3="" if screen else str(requirement.get("confluence_id") or ""),
            scenario_functionality=SCENARIO_FUNCTIONALITY,
            scenario_test_case=case.outline.scenario_test_case,
            test_case_title=case.outline.test_case_title,
            test_case_macro_funzionalita=None if screen else requirement.get("title"),
            description_notes=(detail.description_notes.strip() or None) if detail else None,
            test_type=case.outline.test_type.value,
            level="",
            estimated_duration=ESTIMATED_DURATION,
            steps=[
                {
                    "step_number": number,
                    "step_type": step.step_type,
                    "step_name": step.step_name.strip(),
                    "actions_and_data": step.actions_and_data.strip(),
                    "expected_result": step.expected_result.strip(),
                }
                for number, step in enumerate(
                    detail.steps if detail else [], start=1  # numerazione sempre 1..n
                )
            ],
        )
        data = test_case.model_dump(mode="json")
        # epic_id non è nel modello TestCase ma resta nel JSON (tracciabilità).
        data["epic_id"] = requirement.get("epic_id")
        if screen:  # non nel modello TestCase: serve a contare e distinguere le verifiche di schermata
            data["origin"] = "screen"
            data["screen"] = case.screen
        elif case.origin:  # caso aggiunto da un'istruzione dell'utente
            data["origin"] = case.origin
        return data

    # -------------------------------------------------------------- esecuzione

    def _story(
        self, story: UserStory, number: int, total: int, known_titles: list[str]
    ) -> list[dict[str, Any]]:
        """Fase A e fase B di una user story; restituisce i suoi casi completi."""
        prefix = f"US {number}/{total} · {story.label}"
        self._status(f"{prefix} · elenco dei casi…")
        indexes = list(range(len(story.requirements)))
        outline = self._outline(story, number, indexes, known_titles, story.target)

        # Copertura: ogni requisito deve avere almeno un caso, anche se il numero desiderato
        # viene superato. Una richiesta in più chiede i casi dei requisiti rimasti scoperti.
        missing = [i for i in indexes if all(i != idx for idx, _ in outline)]
        if missing:
            self._status(f"{prefix} · elenco dei casi per {len(missing)} requisiti non coperti…")
            titles = known_titles + [c.test_case_title for _, c in outline]
            outline += self._outline(story, number, missing, titles, None)
            missing = [i for i in indexes if all(i != idx for idx, _ in outline)]
        for i in missing:
            requirement = story.requirements[i]
            reason, suggestion = self._not_covered_reasons.get((story.source_id, i), ("", ""))
            self.uncovered.append(
                make_item(
                    "requisito_non_coperto",
                    requirement=str(requirement.get("title") or ""),
                    requirement_source=str(requirement.get("source_id") or ""),
                    sources=[str(requirement.get("source_id") or "")],
                    decision="Nessun caso di test generato",
                    reason=reason or NO_REASON_TEXT,
                    suggestion=suggestion or NO_SUGGESTION_TEXT,
                )
            )
        outline = self._granulate(story, number, indexes, outline, known_titles, prefix)
        # Casi univoci: un titolo identico a uno già generato (anche da un altro documento) non
        # si riscrive.
        unique: list[tuple[int, OutlineCase]] = []
        for index, item in outline:
            key = normalize_title(item.test_case_title)
            if key in self._seen_titles:
                self.duplicates += 1
                continue
            self._seen_titles.add(key)
            unique.append((index, item))
        outline = unique
        if not outline:
            return []

        cases = [_Case(f"C{n}", index, item) for n, (index, item) in enumerate(outline, start=1)]
        if self.screen_checks and story.ui_spec:
            self._status(f"{prefix} · verifiche schermate…")
            try:
                titles = known_titles + [c.outline.test_case_title for c in cases]
                screens = self._screen_checks(story, number, titles, len(cases) + 1)
                for case in screens:
                    key = normalize_title(case.outline.test_case_title)
                    if key in self._seen_titles:
                        self.duplicates += 1
                        continue
                    self._seen_titles.add(key)
                    cases.append(case)
            except Exception as exc:  # the requirement cases must not be lost for this
                self.warnings.append(
                    f"{story.label}: verifiche delle schermate non generate ({type(exc).__name__}: {exc})."
                )
        if self.titles_only:
            known_titles += [c.outline.test_case_title for c in cases]
            return [self._test_case(story, case) for case in cases]
        for start in range(0, len(cases), DETAIL_BATCH_SIZE):
            batch = cases[start : start + DETAIL_BATCH_SIZE]
            self._status(
                f"{prefix} · step dei casi {start + 1}-{start + len(batch)} di {len(cases)}…"
            )
            self._detail(story, number, batch)
        result = []
        for case in cases:
            self._fix(story, number, case)
            if case.issues:
                self.warnings.append(
                    f"{story.label} · '{case.outline.test_case_title}': " + "; ".join(case.issues)
                )
            result.append(self._test_case(story, case))
        known_titles += [c.outline.test_case_title for c in cases]
        return result

    # ------------------------------------------------------ istruzioni: aggiungi / togli casi

    def _apply_instructions(
        self, test_cases: list[dict[str, Any]], stories: Sequence[UserStory]
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Una richiesta globale: casi da aggiungere o togliere perché le istruzioni lo chiedono.

        Si fa una volta sola, dopo tutte le user story, sull'elenco completo (le istruzioni
        come "aggiungi 5 casi dummy" valgono per la test list, non per ogni user story). I casi
        aggiunti non derivano da un requisito: passano comunque dalla fase B per gli step.
        """
        actions: dict[str, Any] = {"added": [], "removed": [], "notes": []}
        number = len(stories) + 1
        self._status("Istruzioni · casi da aggiungere o togliere…")
        listing = [
            {"ref": f"T{n}", "test_case_title": c.get("test_case_title"),
             "requirement": c.get("test_case_macro_funzionalita") or c.get("requirement_use_case")}
            for n, c in enumerate(test_cases, start=1)
        ]
        prompt_file, raw_file = self._files(number, "istruzioni")
        prompt = build_instruction_actions_prompt(self.instructions, listing, output_file=prompt_file)
        parsed: list[InstructionActionsResponse] = []

        def check(data: Any) -> None:
            try:
                response = InstructionActionsResponse.model_validate(data)
            except ValidationError as exc:
                raise JsonGenerationError(f"istruzioni non valide: {exc}") from exc
            if any(not c.test_case_title.strip() for c in response.add):
                raise JsonGenerationError("caso aggiunto senza titolo")
            parsed[:] = [response]

        request_json(
            self.llm, prompt, schema=InstructionActionsResponse,
            thinking_budget=OUTLINE_THINKING_BUDGET, raw_file=raw_file, check=check,
            on_status=self.on_status,
        )
        response = parsed[0]
        actions["notes"] = [n.strip() for n in response.notes if n.strip()]

        refs = {f"T{n}": n - 1 for n in range(1, len(test_cases) + 1)}
        removed: dict[int, str] = {}
        for item in response.remove:
            index = refs.get(item.case_ref.strip())
            if index is not None and index not in removed:
                removed[index] = item.reason.strip()
        kept = [c for i, c in enumerate(test_cases) if i not in removed]
        actions["removed"] = [
            {"test_case_title": test_cases[i].get("test_case_title"), "reason": reason}
            for i, reason in sorted(removed.items())
        ]

        new_cases: list[_Case] = []
        for item in response.add:
            key = normalize_title(item.test_case_title)
            if key in self._seen_titles:
                self.duplicates += 1
                continue
            self._seen_titles.add(key)
            item.requirement_ref = "R1"
            new_cases.append(_Case(f"C{len(new_cases) + 1}", 0, item, origin="instructions"))
        if new_cases:
            first = stories[0].requirements[0] if stories and stories[0].requirements else {}
            story = UserStory(
                INSTRUCTIONS_SOURCE,
                [
                    {
                        "source_id": INSTRUCTIONS_SOURCE,
                        "title": INSTRUCTIONS_REQUIREMENT_TITLE,
                        "description": self.instructions.strip()[:2000],
                        "acceptance_criteria": [],
                        "business_rules": [],
                        "systems": [],
                        "platforms": [],
                        "iniziativa_id": first.get("iniziativa_id"),
                        "epic_id": first.get("epic_id"),
                        "user_requirement_id": first.get("user_requirement_id"),
                    }
                ],
            )
            if not self.titles_only:
                for start in range(0, len(new_cases), DETAIL_BATCH_SIZE):
                    batch = new_cases[start : start + DETAIL_BATCH_SIZE]
                    self._status(
                        f"Istruzioni · step dei casi {start + 1}-{start + len(batch)} di {len(new_cases)}…"
                    )
                    self._detail(story, number, batch)
                for case in new_cases:
                    self._fix(story, number, case)
                    if case.issues:
                        self.warnings.append(
                            f"{story.label} · '{case.outline.test_case_title}': " + "; ".join(case.issues)
                        )
            kept += [self._test_case(story, case) for case in new_cases]
            actions["added"] = [c.outline.test_case_title for c in new_cases]
        return kept, actions

    def run(
        self,
        stories: Sequence[UserStory],
        json_file: Path = TEST_CASES_JSON_FILE,
    ) -> GenerationReport:
        known_titles: list[str] = []
        test_cases: list[dict[str, Any]] = []
        failed: list[str] = []
        for number, story in enumerate(stories, start=1):
            try:
                test_cases += self._story(story, number, len(stories), known_titles)
            except Exception as exc:  # one user story must not stop the others
                failed.append(story.label)
                self.warnings.insert(
                    0,
                    f"USER STORY NON GENERATA: {story.label} ({type(exc).__name__}: {exc}). "
                    "La test list non contiene i suoi casi: rigenera.",
                )
            if self.partial_file is not None:
                save_json({"test_cases": test_cases}, self.partial_file)

        instruction_actions: dict[str, Any] = {}
        if self.instructions.strip() and test_cases:
            try:
                test_cases, instruction_actions = self._apply_instructions(test_cases, stories)
            except Exception as exc:  # the generated list must not be lost for this
                self.warnings.append(
                    "Istruzioni di aggiunta o rimozione dei casi non applicate "
                    f"({type(exc).__name__}: {exc})."
                )
            if self.partial_file is not None:
                save_json({"test_cases": test_cases}, self.partial_file)

        if self.duplicates:
            self.warnings.append(
                f"{self.duplicates} casi con titolo identico a uno già generato (stessa informazione "
                "ripetuta, anche in più documenti) non sono stati riscritti."
            )
        if not test_cases:
            raise JsonGenerationError(
                "Nessun caso di test generato. " + (self.warnings[0] if self.warnings else "")
            )
        data = {"test_cases": test_cases}
        return GenerationReport(
            data, save_json(data, json_file), len(stories), self.calls, self.warnings, failed,
            self.uncovered, instruction_actions, self.granulated,
        )


def generate_test_list(
    requirements_data: Mapping[str, Any],
    ui_spec: Mapping[str, Any] | None,
    initiative: InitiativeData,
    llm: JsonLlmClient,
    target_count: int | None,
    on_status: StatusCallback | None = None,
    json_file: Path = TEST_CASES_JSON_FILE,
    instructions: str = "",
    titles_only: bool = False,
    screen_checks: bool = False,
    **paths: Any,
) -> GenerationReport:
    """Pianifica per user story e genera la test list completa (o i soli titoli dei casi)."""
    stories = plan_user_stories(requirements_data, ui_spec)
    if not stories:
        raise JsonGenerationError("Il JSON dei requisiti non contiene requisiti.")
    allocate_targets(stories, target_count)
    generator = TestListGenerator(
        llm, initiative, on_status, instructions=instructions,
        titles_only=titles_only, screen_checks=screen_checks, **paths
    )
    return generator.run(stories, json_file)
