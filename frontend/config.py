"""Frontend configuration."""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

APP_TITLE = "TLGEN"
APP_SUBTITLE = "La tua Test List pronta in pochi minuti"

# Requirements documents by upload box: general documents, Jira and Confluence User Stories.
GENERAL_EXTENSIONS: tuple[str, ...] = ("pdf", "docx", "xlsx")
STORY_EXTENSIONS: tuple[str, ...] = ("md", "pdf")
SUPPORTED_EXTENSIONS: tuple[str, ...] = ("md", "pdf", "docx", "xlsx")

UI_EXTENSIONS: tuple[str, ...] = ("png", "pdf")

STEPS: tuple[str, ...] = ("Inserimento Documenti", "Iniziativa e test", "Revisione", "Generazione")

REVIEW_STEP = 2
PROGRESS_STEP = 3

# Free-text box "how to set up the tests": maximum length (also applied in the prompt builder).
TEST_INSTRUCTIONS_MAX_CHARS = 2000
TEST_INSTRUCTIONS_TITLE = "Istruzioni per la generazione delle casistiche di test"
TEST_INSTRUCTIONS_HELP = (
    "Facoltativo. Le istruzioni sono vincolanti: l'agente le applica ai casi di test (titoli, "
    "priorità, scenari da privilegiare, stile) e può aggiungere o togliere casi se lo chiedi "
    "(es. casi dummy), quindi il numero di test può variare leggermente. Non possono invece "
    "far inventare requisiti, step o dati né cambiare il formato."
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
    "Es.: dai priorità ai casi negativi; titoli di almeno 60 caratteri; "
    "aggiungi 5 casi dummy sull'argomento X; togli i casi sul pagamento con bonifico."
)

# Backend pipeline stages shown in the progress screen: (key, label, description)
PIPELINE_STAGES: tuple[tuple[str, str, str], ...] = (
    ("inputs", "Preparazione input", "Documenti (PDF e immagini letti da Gemini) e dati dell'utente"),
    ("prompt1", "Scrittura prompt 1", "Prompt di estrazione dei requisiti"),
    ("requirements", "Generazione requisiti", "Una richiesta per documento, in parallelo"),
    (
        "consolidate",
        "Consolidamento requisiti",
        "Unione dei requisiti simili di documenti diversi (con due o più documenti)",
    ),
    ("ui", "Analisi design UI", "Schermate Figma → JSON della specifica UI"),
    ("prompt2", "Pianificazione casi di test", "Suddivisione per User Story"),
    ("test_cases", "Generazione casi di test", "Elenco dei casi e step per User Story, con controllo"),
    ("boost", "Test Boost", "Soglie minime di step 15/40/25/20% (solo se attivo)"),
    ("export", "Creazione Test List", "Python → Excel/XLSM"),
)

# Test Boost: completes the short cases with the steps of parser/boost/boostSteps.json.
TEST_BOOST_HELP = (
    "Soglie minime di step sull'intera test list: almeno il 15% dei casi con più di 25 step, "
    "il 40% con più di 20, il 25% con più di 10 e il 20% con più di 5. Superarle va bene: "
    "gli step mancanti vengono aggiunti solo ai casi che servono a raggiungerle"
)

# "Numero di test desiderati": toggle + number. On: a target the agent tries to respect (the
# coverage of the requirements always comes first). Off: the agent decides the number.
TEST_COUNT_TITLE = "Numero di test desiderati"
TEST_COUNT_TOGGLE_LABEL = "Indica un numero di test desiderato"
TEST_COUNT_ON_HELP = (
    "Attivo: il numero è un obiettivo che l'agente cerca di rispettare il più possibile. "
    "Tutti i requisiti devono comunque essere coperti, quindi può generare più o meno test."
)
TEST_COUNT_OFF_HELP = (
    "Disattivo: nessun numero. L'agente decide quanti test generare in base ai requisiti "
    "e alla copertura necessaria."
)

# ------------------------------------------------------------------------------------------
# 🧩 OneApp - Poste Italiane: client-specific features (future plugin). Everything the client
# plugin owns on the generation screen lives here and in components/poste_plugin.py: the
# initiative data and Test Boost. Do not add client logic to the core code.
# ------------------------------------------------------------------------------------------
POSTE_PLUGIN_TITLE = "🧩 OneApp - Poste Italiane"
POSTE_PLUGIN_CAPTION = "Funzionalità specifiche del cliente: i dati dell'iniziativa e il Test Boost."

# Initiative form fields: state key -> label (the required ones are in INITIATIVE_REQUIRED).
INITIATIVE_LABELS: dict[str, str] = {
    "name": "Nome iniziativa",
    "id": "ID iniziativa",
    "application_module": "Application Module",
    "requirement_id": "ID Requisito Utente",
    "epic": "Nome EPICA",
}
INITIATIVE_REQUIRED: tuple[str, ...] = ("name", "id")
INITIATIVE_REQUIRED_NOTE = "I campi contrassegnati con * sono obbligatori."
