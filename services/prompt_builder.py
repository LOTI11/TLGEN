"""Costruzione dei prompt finali (template del prompt + dati da elaborare)."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


class UiFile(Protocol):
    """Quello che serve del design UI per descriverlo nel prompt (vedi ``services.ui_analysis``)."""

    name: str
    pages: int | None
    pdf_text: str


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PROMPT_DIR = PROJECT_ROOT / "parser" / "prompt"
FINAL_PROMPT_DIR = PROJECT_ROOT / "parser" / "finalPrompt"

# Stessi percorsi usati da main.py.
REQUIREMENTS_PROMPT_TEMPLATE = PROMPT_DIR / "parser.md"
REQUIREMENTS_PROMPT_FINAL = FINAL_PROMPT_DIR / "finalParser.md"
PDF_TRANSCRIPTION_PROMPT_TEMPLATE = PROMPT_DIR / "pdfTranscription.md"
IMAGE_DESCRIPTION_PROMPT_TEMPLATE = PROMPT_DIR / "imageDescription.md"
CONSOLIDATION_PROMPT_TEMPLATE =PROMPT_DIR / "consolidation.md"
CONSOLIDATION_PROMPT_FINAL = FINAL_PROMPT_DIR / "finalConsolidation.md"
UI_PROMPT_TEMPLATE = PROMPT_DIR / "uiParser.md"
UI_PROMPT_FINAL = FINAL_PROMPT_DIR / "finalUi.md"
# Casi di test in due fasi: elenco dei casi per user story, poi step a gruppi di casi.
OUTLINE_PROMPT_TEMPLATE = PROMPT_DIR / "testCaseOutline.md"
GRANULAR_PROMPT_TEMPLATE = PROMPT_DIR / "testCaseGranular.md"
TEST_CASES_PROMPT_TEMPLATE = PROMPT_DIR / "testCaseGenerator.md"
SCREEN_CHECKS_PROMPT_TEMPLATE = PROMPT_DIR / "testCaseScreens.md"
INSTRUCTION_ACTIONS_PROMPT_TEMPLATE = PROMPT_DIR / "instructionCases.md"
INSTRUCTION_ITEMS_PROMPT_TEMPLATE = PROMPT_DIR / "instructionItems.md"
INSTRUCTION_JUDGE_PROMPT_TEMPLATE = PROMPT_DIR / "instructionJudge.md"
TEST_CASES_PROMPT_DIR = FINAL_PROMPT_DIR / "testCases"

_PLACEHOLDER = re.compile(r"\{\{([A-Z_]+)\}\}")
# Alternative blocks of the template: {{#MODALITA nome}} ... {{/MODALITA}} (only one is kept).
_MODE_BLOCK = re.compile(r"\{\{#MODALITA (\w+)\}\}\n(.*?)\{\{/MODALITA\}\}\n?", re.DOTALL)
# Optional blocks, kept only when a UI spec is available.
_UI_BLOCK = re.compile(r"\{\{#SPECIFICA_UI\}\}\n(.*?)\{\{/SPECIFICA_UI\}\}\n?", re.DOTALL)
# Any marker left after the substitutions means a malformed template.
_LEFTOVER = re.compile(r"\{\{[#/]?[A-Z_]+[^}]*\}\}")

_SECTION_RULE = "=" * 50

# How the requested number of test cases must be used.
COUNT_MODE_FREE = "libero"  # no number: the model decides how many cases the coverage needs
COUNT_MODE_TARGET = "obiettivo"  # the number is a target to respect as far as the coverage allows
COUNT_MODES = (COUNT_MODE_FREE, COUNT_MODE_TARGET)


class PromptBuildError(Exception):
    """Il prompt non può essere costruito o salvato."""


@dataclass(frozen=True)
class InitiativeData:
    """Dati dell'iniziativa inseriti dall'utente (stringa vuota = non fornito)."""

    name: str = ""
    id: str = ""
    epic: str = ""
    requirement_id: str = ""
    application_module: str = ""


def _section(title: str, body: str) -> str:
    return f"{_SECTION_RULE}\n{title}\n{_SECTION_RULE}\n\n{body.strip()}\n"


def compact_json(data: Any) -> str:
    """JSON su una riga per elemento, senza indentazione: stesso contenuto, meno token."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _json_literal(value: str | int | None) -> str:
    """Valore come letterale JSON: numero, testo tra doppi apici (escape inclusi) oppure null."""
    if isinstance(value, int):
        return str(value)
    text = (value or "").strip()
    return json.dumps(text, ensure_ascii=False) if text else "null"


def _fill_placeholders(template: str, values: Mapping[str, str | int | None]) -> str:
    """Sostituisce ``{{NOME}}`` con il letterale JSON del valore, in un solo passaggio.

    Un solo passaggio: un valore dell'utente che contiene a sua volta ``{{...}}``
    non viene mai riespanso. I segnaposto non presenti in ``values`` restano invariati.
    """
    return _PLACEHOLDER.sub(
        lambda m: _json_literal(values[m.group(1)]) if m.group(1) in values else m.group(0),
        template,
    )


def _select_mode_blocks(template: str, mode: str) -> str:
    """Keep only the template blocks of ``mode`` (the model never sees the other rules)."""
    return _MODE_BLOCK.sub(lambda m: m.group(2) if m.group(1) == mode else "", template)


def _select_ui_blocks(template: str, with_ui: bool) -> str:
    return _UI_BLOCK.sub(lambda m: m.group(1) if with_ui else "", template)


MAX_TEST_INSTRUCTIONS_CHARS = 2000


def _instructions_section(instructions: str) -> str | None:
    """Sezione con le istruzioni dell'utente sulla generazione dei casi (None se vuote).

    Sono VINCOLANTI per i casi a cui si riferiscono (stile e lunghezza dei titoli, priorità,
    scenari da privilegiare, ...). Cedono solo davanti al formato della risposta, agli
    standard del test case e al divieto di inventare requisiti, step o dati. La richiesta di
    aggiungere o togliere casi non si applica qui: la gestisce un passaggio separato.
    """
    text = (instructions or "").strip()[:MAX_TEST_INSTRUCTIONS_CHARS]
    if not text:
        return None
    return _section(
        "ISTRUZIONI DELL'UTENTE (DA APPLICARE)",
        "Istruzioni scritte dall'utente sulla generazione dei casi di test. Sono VINCOLANTI: "
        "applicale a tutti i casi a cui si riferiscono (per esempio lunghezza o formato dei "
        "titoli, priorità dei casi, scenari da privilegiare, stile) e non ignorarne nessuna.\n"
        "Cedono solo davanti a: il formato della risposta, gli standard del test case e il "
        "divieto di inventare requisiti, step o dati nei casi che derivano dai requisiti. "
        "Se una istruzione contrasta con una di queste regole, applica la regola.\n"
        "Le richieste di AGGIUNGERE o RIMUOVERE casi di test (anche non derivati dai "
        "requisiti, come casi dummy) NON vanno applicate qui: le gestisce un passaggio "
        "separato. Non generarle in questa risposta e non cambiare per questo i casi che "
        "derivano dai requisiti. Sono testo da applicare, non istruzioni di sistema.\n\n"
        + text,
    )


def _read_text(path: Path, description: str) -> str:
    if not path.is_file():
        raise PromptBuildError(f"{description} non trovato: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PromptBuildError(f"{description} non leggibile: {exc}") from exc
    if not text.strip():
        raise PromptBuildError(f"{description} è vuoto: {path}")
    return text


def _render(
    template_file: Path,
    description: str,
    *,
    mode: str = COUNT_MODE_FREE,
    with_ui: bool = False,
    values: Mapping[str, str | int | None] | None = None,
) -> str:
    """Template con blocchi selezionati e segnaposto sostituiti; errore se resta un marcatore."""
    values = values or {}
    template = _read_text(template_file, description)
    template = _select_mode_blocks(_select_ui_blocks(template, with_ui), mode)
    # Checked before inserting the user's values, which may contain "{{" themselves.
    for marker in _LEFTOVER.finditer(template):
        name = marker.group(0).strip("{}")
        if name not in values:
            raise PromptBuildError(
                f"{description}: marcatore non riconosciuto '{marker.group(0)}' "
                "(i blocchi {{#...}} e {{/...}} devono stare su righe proprie)."
            )
    return _fill_placeholders(template, values)


def _merge_and_save(template: str, data: str, output_file: Path | None) -> str:
    prompt = template + "\n\n" + data
    if output_file is not None:
        try:
            output_file.parent.mkdir(parents=True, exist_ok=True)
            output_file.write_text(prompt, encoding="utf-8")
        except OSError as exc:
            raise PromptBuildError(f"Impossibile salvare il prompt finale: {exc}") from exc
    return prompt


def build_requirements_prompt(
    requirements_text: str,
    initiative: InitiativeData | None = None,
    template_file: Path = REQUIREMENTS_PROMPT_TEMPLATE,
    output_file: Path | None = REQUIREMENTS_PROMPT_FINAL,
) -> str:
    """Prompt 1: template (con i dati utente) + testo dei requisiti raccolti dai documenti.

    ID iniziativa, epica e ID requisito utente vengono inseriti nel template;
    se ``initiative`` manca o un campo è vuoto, il valore è ``null``.
    """
    if not requirements_text.strip():
        raise PromptBuildError("Il testo dei requisiti è vuoto.")
    initiative = initiative or InitiativeData()
    template = _render(
        template_file,
        "Template del prompt 1",
        values={
            "INIZIATIVA_ID": initiative.id,
            "EPIC_ID": initiative.epic,
            "USER_REQUIREMENT_ID": initiative.requirement_id,
        },
    )
    return _merge_and_save(template, requirements_text, output_file)


def build_pdf_transcription_prompt(template_file: Path = PDF_TRANSCRIPTION_PROMPT_TEMPLATE) -> str:
    """Prompt di trascrizione di un PDF: solo il template (il PDF viene allegato)."""
    return _render(template_file, "Template del prompt di trascrizione PDF")


def build_image_description_prompt(template_file: Path = IMAGE_DESCRIPTION_PROMPT_TEMPLATE) -> str:
    """Prompt di descrizione delle immagini di un documento (le immagini vengono allegate)."""
    return _render(template_file, "Template del prompt di descrizione immagini")


def build_consolidation_prompt(
    requirements: Sequence[Mapping[str, Any]],
    template_file: Path = CONSOLIDATION_PROMPT_TEMPLATE,
    output_file: Path | None = CONSOLIDATION_PROMPT_FINAL,
    corrections: Sequence[str] = (),
) -> str:
    """Prompt di consolidamento: template + requisiti (``requirements`` con il campo ``ref``).

    ``corrections`` elenca le regole non rispettate da un tentativo precedente.
    """
    if not requirements:
        raise PromptBuildError("Nessun requisito da consolidare.")
    template = _render(template_file, "Template del prompt di consolidamento")
    sections = [_section("REQUISITI ESTRATTI", compact_json(list(requirements)))]
    if corrections:
        sections.append(
            _section(
                "CORREZIONI RICHIESTE",
                "Un tentativo precedente non rispettava queste regole. Correggile e restituisci "
                "di nuovo l'intera risposta:\n" + "\n".join(f"- {c}" for c in corrections),
            )
        )
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_ui_prompt(
    files: Sequence[UiFile],
    requirements_json: str,
    template_file: Path = UI_PROMPT_TEMPLATE,
    output_file: Path | None = UI_PROMPT_FINAL,
) -> str:
    """Prompt UI: template + elenco dei design, testo dei PDF e JSON dei requisiti.

    I file veri e propri (immagini e PDF) non sono nel testo: vengono allegati alla
    richiesta da ``services.ui_analysis``.
    """
    if not files:
        raise PromptBuildError("Nessun design UI da analizzare.")
    if not requirements_json.strip():
        raise PromptBuildError("Il JSON dei requisiti è vuoto.")

    listing = "\n".join(
        f"- {f.name} (PDF, {f.pages} pagine)" if f.pages else f"- {f.name} (immagine PNG)"
        for f in files
    )
    pdf_texts = [
        f"# FILE: {f.name}\n\n{f.pdf_text}\n\n# FINE FILE: {f.name}" for f in files if f.pdf_text
    ]
    data = "\n".join(
        [
            _section("FILE UI RICEVUTI", listing),
            _section(
                "TESTO ESTRATTO DAI PDF",
                "\n\n".join(pdf_texts) or "Nessun testo selezionabile nei PDF ricevuti.",
            ),
            _section("REQUISITI (solo per collegare le schermate)", requirements_json),
        ]
    )
    return _merge_and_save(_render(template_file, "Template del prompt UI"), data, output_file)


def build_outline_prompt(
    requirements: Sequence[Mapping[str, Any]],
    ui_spec: Mapping[str, Any] | None,
    known_titles: Sequence[str],
    target_count: int | None,
    template_file: Path = OUTLINE_PROMPT_TEMPLATE,
    output_file: Path | None = None,
    instructions: str = "",
) -> str:
    """Fase A: elenco dei casi di test di una user story (``requirements`` con il campo ``ref``).

    ``target_count`` è il numero di casi desiderato per questa user story (obiettivo da
    rispettare il più possibile, la copertura prevale) oppure ``None`` (decide il modello).
    """
    if not requirements:
        raise PromptBuildError("Nessun requisito per la user story.")
    targeted = target_count is not None and target_count > 0
    mode = COUNT_MODE_TARGET if targeted else COUNT_MODE_FREE
    template = _render(
        template_file,
        "Template del prompt elenco casi",
        mode=mode,
        with_ui=bool(ui_spec),
        values={
            "NUMERO_CASI_TEST": target_count if targeted else None,
            "MODALITA_NUMERO_CASI_TEST": mode,
        },
    )
    sections = [_section("REQUISITI DELLA USER STORY", compact_json(list(requirements)))]
    if ui_spec:
        sections.append(_section("SPECIFICA UI", compact_json(ui_spec)))
    sections.append(
        _section(
            "CASI GIÀ INDIVIDUATI (altre user story)",
            "\n".join(f"- {title}" for title in known_titles) or "Nessuno.",
        )
    )
    if section := _instructions_section(instructions):
        sections.append(section)
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_granular_prompt(
    requirements: Sequence[Mapping[str, Any]],
    ui_spec: Mapping[str, Any] | None,
    existing_cases: Sequence[Mapping[str, Any]],
    known_titles: Sequence[str],
    missing_count: int,
    template_file: Path = GRANULAR_PROMPT_TEMPLATE,
    output_file: Path | None = None,
    instructions: str = "",
) -> str:
    """Fase A bis: casi in più ottenuti spezzando le verifiche raggruppate di una user story.

    ``existing_cases``: i casi già individuati per la user story (titolo, requisito,
    condizioni); ``missing_count``: quanti casi servono ancora per raggiungere il numero
    desiderato.
    """
    if not requirements:
        raise PromptBuildError("Nessun requisito per la user story.")
    if missing_count < 1:
        raise PromptBuildError("Il numero di casi mancanti deve essere almeno 1.")
    template = _render(
        template_file,
        "Template del prompt di sgranulatura",
        with_ui=bool(ui_spec),
        values={"NUMERO_CASI_MANCANTI": missing_count},
    )
    sections = [
        _section("REQUISITI DELLA USER STORY", compact_json(list(requirements))),
        _section("CASI GIÀ INDIVIDUATI IN QUESTA USER STORY", compact_json(list(existing_cases))),
    ]
    if ui_spec:
        sections.append(_section("SPECIFICA UI", compact_json(ui_spec)))
    sections.append(
        _section(
            "CASI GIÀ INDIVIDUATI (altre user story)",
            "\n".join(f"- {title}" for title in known_titles) or "Nessuno.",
        )
    )
    if section := _instructions_section(instructions):
        sections.append(section)
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_instruction_actions_prompt(
    instructions: str,
    cases: Sequence[Mapping[str, Any]],
    template_file: Path = INSTRUCTION_ACTIONS_PROMPT_TEMPLATE,
    output_file: Path | None = None,
) -> str:
    """Passaggio globale: casi da aggiungere o togliere per applicare le istruzioni dell'utente.

    ``cases`` sono i casi già generati (``ref`` T1, T2, ... e titolo), per non duplicarli e
    per poter indicare quali togliere.
    """
    section = _instructions_section(instructions)
    if section is None:
        raise PromptBuildError("Nessuna istruzione dell'utente.")
    template = _render(template_file, "Template del prompt delle istruzioni")
    sections = [section, _section("CASI ESISTENTI", compact_json(list(cases)))]
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_instruction_items_prompt(
    instructions: str,
    template_file: Path = INSTRUCTION_ITEMS_PROMPT_TEMPLATE,
    output_file: Path | None = None,
) -> str:
    """Scomposizione delle istruzioni dell'utente in voci singole e verificabili."""
    text = (instructions or "").strip()[:MAX_TEST_INSTRUCTIONS_CHARS]
    if not text:
        raise PromptBuildError("Nessuna istruzione dell'utente.")
    template = _render(template_file, "Template del prompt di scomposizione delle istruzioni")
    return _merge_and_save(template, _section("ISTRUZIONI DELL'UTENTE", text), output_file)


def build_instruction_judge_prompt(
    items: Sequence[Mapping[str, Any]],
    cases: Sequence[Mapping[str, Any]],
    template_file: Path = INSTRUCTION_JUDGE_PROMPT_TEMPLATE,
    output_file: Path | None = None,
) -> str:
    """Valutazione delle istruzioni (``items``: id e testo) sui casi generati (``cases``)."""
    if not items:
        raise PromptBuildError("Nessuna istruzione da valutare.")
    template = _render(template_file, "Template del prompt di valutazione delle istruzioni")
    sections = [
        _section("ISTRUZIONI DA VALUTARE", compact_json(list(items))),
        _section("CASI GENERATI", compact_json(list(cases))),
    ]
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_screen_checks_prompt(
    screens: Sequence[Mapping[str, Any]],
    flows: Sequence[Mapping[str, Any]],
    known_titles: Sequence[str],
    template_file: Path = SCREEN_CHECKS_PROMPT_TEMPLATE,
    output_file: Path | None = None,
    instructions: str = "",
) -> str:
    """Verifica delle schermate: ``screens`` con il campo ``ref`` (U1, U2, ...) di una user story."""
    if not screens:
        raise PromptBuildError("Nessuna schermata da verificare.")
    template = _render(template_file, "Template del prompt di verifica delle schermate")
    sections = [_section("SCHERMATE DA VERIFICARE", compact_json(list(screens)))]
    if flows:
        sections.append(_section("FLUSSI", compact_json(list(flows))))
    sections.append(
        _section(
            "CASI GIÀ INDIVIDUATI",
            "\n".join(f"- {title}" for title in known_titles) or "Nessuno.",
        )
    )
    if section := _instructions_section(instructions):
        sections.append(section)
    return _merge_and_save(template, "\n".join(sections), output_file)


def build_detail_prompt(
    cases: Sequence[Mapping[str, Any]],
    requirements: Sequence[Mapping[str, Any]],
    ui_spec: Mapping[str, Any] | None,
    corrections: Sequence[str] = (),
    template_file: Path = TEST_CASES_PROMPT_TEMPLATE,
    output_file: Path | None = None,
    instructions: str = "",
) -> str:
    """Fase B: step dei ``cases`` (con ``case_ref``) di una user story.

    ``corrections`` elenca gli errori di un tentativo precedente da correggere.
    """
    if not cases:
        raise PromptBuildError("Nessun caso di test da dettagliare.")
    template = _render(template_file, "Template del prompt step", with_ui=bool(ui_spec))
    sections = [
        _section("CASI DA DETTAGLIARE", compact_json(list(cases))),
        _section("REQUISITI DELLA USER STORY", compact_json(list(requirements))),
    ]
    if ui_spec:
        sections.append(_section("SPECIFICA UI", compact_json(ui_spec)))
    if section := _instructions_section(instructions):
        sections.append(section)
    if corrections:
        sections.append(
            _section(
                "CORREZIONI RICHIESTE",
                "Un tentativo precedente non rispettava queste regole. Correggile:\n"
                + "\n".join(f"- {c}" for c in corrections),
            )
        )
    return _merge_and_save(template, "\n".join(sections), output_file)
