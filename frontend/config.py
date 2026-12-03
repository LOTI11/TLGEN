"""Frontend configuration."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

APP_TITLE = "TLGEN"
APP_SUBTITLE = "Your Test List ready in minutes"

SUPPORTED_EXTENSIONS: tuple[str, ...] = ("md", "pdf", "docx", "xlsx")

UI_EXTENSIONS: tuple[str, ...] = ("png", "pdf")

STEPS: tuple[str, ...] = ("Documents", "Initiative & Tests", "Review", "Generation")

REVIEW_STEP = 2
PROGRESS_STEP = 3

# Free-text box "how to set up the tests": maximum length (also applied in the prompt builder).
TEST_INSTRUCTIONS_MAX_CHARS = 2000
TEST_INSTRUCTIONS_HELP = (
    "Facoltativo. Il modello lo usa per impostare i test (priorità, copertura, scenari da "
    "privilegiare). Non cambia il numero di test né le regole di generazione."
)
TITLES_ONLY_HELP = (
    "Genera solo i titoli dei casi di test: niente step e niente descrizione (le note restano "
    "vuote). Più veloce e molto più economico. Test Boost non si applica."
)
SCREEN_CHECKS_HELP = (
    "Aggiunge un caso di verifica per ogni schermata (e variante di stato) dei design UI, "
    "oltre al numero di test indicato: Error Page, Thank You Page o schermata. "
    "Al massimo uno per schermata. Richiede i design UI."
)
TEST_INSTRUCTIONS_PLACEHOLDER = (
    "Es.: dai priorità ai casi negativi; un test per ogni stato del pagamento; "
    "verifica sempre i messaggi di errore."
)

# Backend pipeline stages shown in the progress screen: (key, label, description)
PIPELINE_STAGES: tuple[tuple[str, str, str], ...] = (
    ("inputs", "Prepare inputs", "Documents (PDFs and images read by Gemini) and user data"),
    ("prompt1", "Write prompt 1", "Requirements extraction prompt"),
    ("requirements", "Generate requirements", "One request per document, in parallel"),
    (
        "consolidate",
        "Consolidate requirements",
        "Merge similar requirements of different documents (two or more documents)",
    ),
    ("ui", "Analyze UI designs", "Figma screens → UI spec JSON"),
    ("prompt2", "Plan test cases", "Split by user story"),
    ("test_cases", "Generate test cases", "Case list and steps per user story, checked"),
    ("boost", "Test Boost", "Step distribution 15/40/25/20% (only when enabled)"),
    ("export", "Build Test List", "Python → Excel/XLSM"),
)

# Test Boost: completes the short cases with the steps of parser/boost/boostSteps.json.
TEST_BOOST_HELP = (
    "Rispetta la distribuzione obbligatoria degli step sull'intera test list: 15% dei casi "
    "oltre 25 step, 40% tra 21 e 25, 25% tra 11 e 20, 20% tra 6 e 10"
)

# How the requested number of test cases is used: label shown -> value for the prompt.
TEST_COUNT_MODES: dict[str, str] = {"Indicativo": "indicativo", "Preciso": "preciso"}
DEFAULT_TEST_COUNT_MODE = "indicativo"
TEST_COUNT_MODE_HELP: dict[str, str] = {
    "indicativo": (
        "Il modello analizza i requisiti e decide quanti test servono per la copertura "
        "completa, senza essere condizionato dal numero indicato: può generarne meno o più."
    ),
    "preciso": (
        "Il modello genera esattamente il numero indicato, accorpando le condizioni affini o "
        "dando priorità ai flussi principali. Se i requisiti supportano meno casi, ne genera "
        "meno per non inventare o duplicare test."
    ),
}

# Initiative form fields: state key -> label.
INITIATIVE_LABELS: dict[str, str] = {
    "name": "Nome iniziativa",
    "id": "ID iniziativa",
    "epic": "Epica",
    "requirement_id": "ID requisito utente",
}
