# TLGEN – Piano di evoluzione (analisi, nessuna modifica applicata)

Stato: **solo analisi**, redatta il 2026-12-04. Nessun file di codice è stato toccato.
Metodo di lavoro: un punto alla volta. Per ogni punto: cosa cambia, perché, file coinvolti, impatti → **conferma esplicita** → solo dopo si modifica il codice di quel punto.
Vincoli trasversali: tutta la UI e i testi utente **solo in italiano** (i18n/inglese in seguito); **non** implementare il sistema plugin, ma non aumentare l'accoppiamento tra core e funzioni Poste Italiane (codice e prompt).

---

## 1. Fotografia dell'esistente (rilevante per le modifiche)

| Area | Dove | Osservazioni |
|---|---|---|
| Config UI e testi | `frontend/config.py` | Mescola core e Poste: `INITIATIVE_LABELS`, `TEST_BOOST_HELP`, stage `boost`, `export` "Excel/XLSM", `TEST_COUNT_MODES` (Indicativo/Preciso). Molti testi sono in inglese. |
| Pagina Test Data | `frontend/components/test_data_step.py` | Test Data, modalità Indicativo/Preciso, solo titoli, screen checks **e Test Boost** nello stesso box. Istruzioni in `render_test_instructions_card`. |
| Dati iniziativa | `frontend/components/initiative_step.py`, `ui.initiative_grid` | Oggi 4 campi senza distinzione obbligatorio/facoltativo; è una funzione Poste. |
| Caricamento fonti | `frontend/components/documents_step.py`, `frontend/documents.py`, `frontend/validation.py`, `services/document_inspection.py` | Un solo canale per md/pdf/docx/xlsx + UI (png/pdf). |
| Modello requisito | `models/requirements.py` | Ha già `jira_id`, `confluence_id`, `iniziativa_id`, `epic_id`. `SourceType` = PDF/DOCX/MD (**manca XLSX** e non distingue Jira/Confluence). |
| Consolidamento | `services/requirements_consolidation.py`, `parser/prompt/consolidation.md` | Regola attuale: ".md ha sempre priorità" (`conflitto_fonti`); conflitti tra non-md → non si sceglie (`conflitto_secondari`). Con tre canali di upload il criterio "è un md" non basta più: serve "è una User Story". |
| Generazione | `services/test_case_generation.py` (831 righe), `prompt_builder.py` | Fase A (lista casi) + fase B (step a batch). `TEST_INSTRUCTIONS_HELP` dice oggi che le istruzioni **non cambiano il numero di test**: spiega perché "5 casi dummy" viene ignorato. |
| Test Boost | `services/test_boost.py` (605 righe), `parser/boost/boostSteps.json` | Quote per **fasce esclusive** (15/40/25/20%), arrotondamento per eccesso, riempimento con step di libreria. Funzione Poste. |
| Export | `services/test_list_export.py`, `main.py` | Esporta su template Poste (XLSM). Funzione cliente. |
| Report/alert | `services/processing_report.py`, `frontend/components/progress_step.py` | Report a lista di item con `category`; rendering a elenco; box risultato separato per ogni stage. |

## 2. Classificazione core vs futuro plugin

**Core (resta nel prodotto)**
- Caricamento fonti (3 modalità), validazione file, lettura PDF/Word/Excel/MD.
- Estrazione, consolidamento, analisi UI, generazione casi.
- Test Data: numero test desiderati (con toggle), istruzioni, solo titoli, screen checks.
- Report finale (tabelle alert / non coperti / conflitti), export `.json`, report testuale.

**🧩 OneApp – Poste Italiane (futuro plugin, oggi solo isolato logicamente)**
- Dati iniziativa (nome, ID, Application Module, ID requisito utente, EPICA).
- Test Boost (+ `boostSteps.json`, soglie, grafico di distribuzione, alert Boost).
- Export su template Poste XLSM (`test_list_export.py`).
- Parti dei prompt che citano Poste/OneApp (`finalTestCases.md`, `finalUi.md`, `testCaseGenerator.md`, ecc.): da censire prima di toccarle.

**Regola pratica per ora:** ogni nuova funzione Poste vive in un box con 🧩, con costanti/testi separati da quelli core in `config.py`, senza nuove condizioni `if poste` sparse nel core. Nessun package plugin per ora.

## 3. Ambiguità e decisioni da prendere insieme (le più importanti prima)

1. **Soglie Test Boost – interpretazione cumulativa o per fascia?** Scritte come ">25 ≥15%, >20 ≥40%, >10 ≥25%, >5 ≥20%". Se sono *cumulative* (">20" include i ">25"), le ultime due sono **implicate** dalla seconda (chi ha >20 step ha anche >10 e >5): restano di fatto solo 15% e 40%. Se sono *per fascia esclusiva* con minimi, la somma è 100%, quindi non c'è margine per "superare" senza togliere a un'altra fascia. Serve scegliere la semantica (proposta: **cumulativa**, con soglie effettive 15% oltre 25 step e 40% oltre 20; le altre due restano come informazione/controllo). Impatta `compute_quotas`/`assign_buckets`, test, grafico, testi.
2. **Istruzioni utente "rispettate/non rispettate":** come verificare (vedi §5.4) e se le istruzioni che aggiungono casi (es. "5 casi dummy") devono poter **alterare il numero di test** anche a toggle attivo.
3. **Toggle "Numero di test desiderati" attivo:** il numero è un target morbido; la copertura dei requisiti prevale. Conferma che "Preciso" sparisce del tutto (nessun uso residuo).
4. **Priorità nei conflitti:** User Story (Jira *e* Confluence) > documenti generali. Se Jira e Confluence confliggono tra loro? Proposta: nessuna scelta automatica, segnalazione `conflitto` tra pari livello (come `conflitto_secondari` oggi).
5. **Documenti generali:** `source` = nome/tipo documento; niente `jira_id`/`confluence_id`. `SourceType` va esteso (XLSX) e va aggiunto il concetto di "origine" (generale / Jira / Confluence) distinto dal formato.
6. **Validazione PDF UI:** i PDF Figma possono essere **vettoriali** (nessuna immagine raster): controllare solo le immagini darebbe falsi positivi.
7. **Dati iniziativa:** cosa succede se obbligatori mancanti (blocco avanzamento?) e come si mappano `Application Module`/`Nome EPICA` sul modello e sull'export.
8. **Report testuale finale:** formato (`.txt` o `.md`) e contenuto minimo.

## 4. Ordine di lavoro proposto

Criterio: prima i dati e i modelli da cui dipendono i report, poi le UI che li mostrano; le modifiche di testo italiano si fanno pagina per pagina e si chiude con una passata finale.

0. **Decisioni di §3** (soprattutto punti 1, 4, 5, 6) – nessun codice.
1. **Fondamenta dati sulle fonti** – origine per documento (generale/Jira/Confluence), `SourceType` + XLSX, popolamento `jira_id`/`confluence_id`/`source`. *File:* `models/requirements.py`, `models/llm_schemas.py`, `services/requirements_extraction.py`, `parser/prompt/parser.md`, `frontend/state.py`.
2. **Pagina 1 – UI fonti**: tre canali di upload con label distinte, banner rosso smorzato per assenza file, errori per file più visibili, validazione PDF UI. *File:* `documents_step.py`, `documents.py`, `validation.py`, `document_inspection.py`, `styles.css`, `config.py`.
3. **Consolidamento a tre casi** (uguale / complementare / contrastante con priorità User Story) + **schema strutturato dei dati di report** (conflitti, requisiti non coperti: requisito, fonte, motivo, info utili). *File:* `consolidation.md`, `requirements_consolidation.py`, `processing_report.py`, `llm_schemas.py`.
4. **Pagina 2 core** – toggle "Numero di test desiderati" (due messaggi informativi), rinomina box istruzioni, istruzioni con peso reale. *File:* `test_data_step.py`, `config.py`, `state.py`, `prompt_builder.py`, `testCaseOutline.md`, `test_case_generation.py`.
5. **Verifica delle istruzioni utente** (vedi §5.4) – dopo il punto 4 perché dipende da come le istruzioni entrano nel prompt.
6. **Pagina 2 – box 🧩 OneApp – Poste Italiane**: Dati iniziativa sotto Test Data (obbligatori/facoltativi) e Test Boost separato da Test Data. Solo riorganizzazione UI/config, nessun plugin. *File:* `initiative_step.py`, `test_data_step.py`, `config.py`, `ui.py`.
7. **Test Boost: nuova semantica delle soglie** (minimi, non massimi, libertà oltre soglia). *File:* `services/test_boost.py`, `boostSteps.json` (se serve), `tests/test_test_boost.py`. Dipende dalla decisione §3.1.
8. **Pagina 4 – report compatto**: un blocco espandibile per step (risultato dentro), tabelle alert/non coperti/conflitti, riepilogo + dettaglio espandibile per gli alert Boost, grafico distribuzione Boost, box Boost più piccolo. *File:* `progress_step.py`, `styles.css`, `processing_report.py`.
9. **Download/export**: CTA primaria grande e centrata, export `.json`, report testuale finale, sezione finale più compatta; export XLSM marcato 🧩 come funzione cliente. *File:* `progress_step.py`, `actions.py`, `test_list_export.py`, nuovo modulo per report testuale.
10. **Passata finale sui testi**: tutto in italiano (stage `PIPELINE_STAGES`, help, toggle, messaggi di errore, label inglesi residue come "Only titles", "Documents", "Generation").

Pagina 3: nessuna modifica.

## 5. Note di analisi per i punti più delicati

### 5.1 Validazione PDF UI (punto 2)
- Costo: leggere solo i metadati/oggetti per pagina (non fare rendering) è O(pagine), trascurabile.
- Controllo minimo proposto: per ogni PDF UI verificare che **almeno una pagina** contenga immagini incorporate **oppure** operatori di disegno vettoriale significativi **oppure** poco testo rispetto all'area; altrimenti avviso "PDF senza contenuto grafico: sembra un documento testuale". Rendering a bassa risoluzione solo come fallback eventuale, non di default.
- Tenere l'esito come avviso per file (non blocco assoluto) finché non misuriamo i falsi positivi su PDF Figma reali.

### 5.2 Consolidamento (punto 3)
- Oggi il prompt tratta "md" come fonte prioritaria; va sostituito con "fonte di tipo User Story" derivata dal canale di upload, non dall'estensione.
- Il caso "contrastante" deve produrre una voce strutturata: requisito, valore scelto (User Story), valore scartato, fonte di entrambi, decisione. Questa è la base della tabella conflitti in pagina 4.
- Requisiti non coperti/poco chiari: schema fisso (requisito, fonte, motivo, suggerimento) già dal backend, non ricostruito dalla UI.

### 5.3 Numero di test desiderati (punto 4)
- Toggle **attivo**: numero = target da rispettare il più possibile; la copertura completa dei requisiti ha priorità e può far scostare.
- Toggle **disattivato**: nessun numero nel prompt; il modello decide in base ai requisiti.
- Rimozione di `TEST_COUNT_MODES`/`TEST_COUNT_MODE_HELP`, della chiave di stato `test_count_mode` e dei riferimenti in `prompt_builder.py`/test.

### 5.4 Verifica delle istruzioni utente (punto 5) – opzioni
1. **Checklist da LLM in due passi** (consigliata): una chiamata scompone le istruzioni in voci atomiche; dopo la generazione una chiamata "giudice" valuta ogni voce sul risultato → tabella *istruzione / esito (rispettata, parziale, non rispettata) / evidenza*. Costo: 2 chiamate extra, copre anche istruzioni semantiche.
2. **Controlli deterministici** per le voci misurabili (lunghezza titolo, numero di casi con un certo tema, presenza di una stringa). Zero costo, ma copre poco.
3. **Ibrido**: scomposizione LLM + check Python dove la voce è misurabile + giudice LLM per il resto.
- Prerequisito: le istruzioni devono poter modificare la lista casi (fase A) e non solo "impostare" i test.

### 5.5 Test Boost – grafico (punto 8)
- Raccomandazione: **barre orizzontali per fascia con marcatore della soglia** (target vs reale, colore per soglia raggiunta/non raggiunta) accanto a un riepilogo piccolo; uno strip plot per singolo caso è utile solo con pochi test. Da validare insieme prima di implementare.

## 6. Rischi e dipendenze

- `test_case_generation.py` e `test_boost.py` sono i file più grandi: ogni modifica va accompagnata dai test esistenti (`tests/test_test_boost.py`, `test_test_case_generation.py`, `test_prompt_builder.py`, `test_frontend_flow.py`).
- I tre canali di upload toccano stato, validazione, cache documenti e pipeline: fare il punto 1 prima della UI per non rifare due volte.
- Cambiare la semantica delle soglie Boost cambia i numeri attesi nei test e nel confronto con le run reali precedenti (baseline del 2026-11-24).
- Run reale Gemini necessaria per validare consolidamento, istruzioni e Boost; non modificare file durante le run.

## 7. Decisioni prese (2026-12-04)

1. **Soglie Test Boost:** sono **minimi per fascia**, non obiettivi esatti. Un test con 26 step soddisfa tutte le soglie inferiori; avere il 100% dei test a 26 step è accettabile e preferibile se i requisiti lo giustificano. Quindi lettura di fatto cumulativa: il controllo è "almeno 15% >25, almeno 40% >20, almeno 25% >10, almeno 20% >5" e nessun massimo. Niente riempimento forzato per centrare le percentuali.
2. **Conflitto Jira vs Confluence:** viene segnalato nel report e, nel requisito consolidato, si usa il valore **Confluence** (priorità: Confluence > Jira > documenti generali; le User Story restano comunque sopra i documenti generali).
3. **Validazione PDF UI:** da ricontrollare al punto 2 (messaggio parzialmente poco chiaro: "anche immagini si predilige i flussi però…"). Interpretazione provvisoria: non scartare PDF solo vettoriali/di flusso; avvisare solo se non c'è contenuto grafico di alcun tipo. **Da riconfermare.**
4. **Istruzioni utente:** possono **modificare leggermente il numero di test** (aggiungere o togliere casi, es. dummy), anche a toggle attivo. Il numero desiderato resta un target morbido; copertura dei requisiti e istruzioni esplicite prevalgono.

Decisioni ancora aperte: §3 punti 7 (dati iniziativa obbligatori) e 8 (formato report testuale), da chiudere ai punti 6 e 9.

## 8. Prossimo passo

Aprire il **punto 1** dell'ordine in §4 con la scheda: cosa cambio, perché, file, impatti → attendere conferma.

## 9. Stato di avanzamento

- **Punti 1+2 (parte fonti) implementati il 2026-12-04, non ancora provati con Gemini reale ne' nell'app a video:** tre box di upload (Documenti generali pdf/docx/xlsx; User Story Jira md/pdf; User Story Confluence md/pdf), origine per documento in `state.document_origins`, `services/source_origin.py` (ID dal nome file, es. `ONP-35194`; avviso in UI e voce `avviso_fonte` nel report se manca), `source` = GENERALE/JIRA/CONFLUENCE impostato dal codice dopo l'estrazione, cache del Retry sensibile all'origine, 242 test ok.
- **Ancora da fare del punto 2:** banner rosso per assenza file, errori per file piu' visibili, validazione PDF UI.
- **Nota per il punto 3:** `requirements_consolidation._is_markdown` decide ancora la priorita' dall'estensione `.md`: va sostituita con l'origine (Confluence > Jira > generale).
- Gli ID Jira e Confluence usano la stessa regola sul nome file (lettere-numero, es. ONP-12345): se i Confluence hanno un formato diverso, va adattata.

**Aggiornamento 2026-12-04 (sera):** pagina 1 completata nel codice: banner rosso smorzato per assenza di requisiti e di design UI, note per file piu' visibili (errore rosso, avviso ambra, classi `filenote-*`/`banner-*` in `styles.css`), controllo PDF UI in `services/ui_pdf_check.py` (immagini o grafica vettoriale anche dentro i Form XObject di Figma; solo testo -> avviso non bloccante; provato sui 16 PDF Figma di esempio, tutti accettati, ~0,1 s ciascuno). Etichetta file generali = formato (PDF, Word, Excel). 246 test ok. **Da verificare a video.** Prossimo: punto 3 (consolidamento).

**Punto 3a fatto (2026-12-04):** priorita' dall'origine (Confluence > Jira > generale) in `requirements_consolidation.py` (`source_priority`, metadati del requisito unito dalla fonte prioritaria, `jira_id` e `confluence_id` conservati entrambi), prompt `consolidation.md` riscritto sui tre casi, campi di report `primary_source`, `other_source`, `suggestion` (anche in `ReportEntry` e `make_item`); categorie rinominate "Conflitti risolti per priorita'" / "Conflitti non risolti" (chiavi invariate). Conflitti tra fonti dello stesso livello: nessuna scelta, valore omesso, segnalato. Da provare con Gemini reale. **Resta il 3b:** requisiti non coperti strutturati (motivo dal modello in fase A, tabella requisito/fonte/motivo/suggerimento).

**Punto 3b fatto (2026-12-04):** requisiti senza casi di test come voci strutturate (categoria `requisito_non_coperto`: requisito, fonte, motivo, suggerimento). Il modello li indica in fase A con il nuovo campo `not_covered` (`testCaseOutline.md`, `OutlineResponse`); se non da' il motivo, testo generico. Voci in `GenerationReport.uncovered` -> `state.report_items`; il report attuale mostra anche il Suggerimento. L'avviso testuale in `warnings` e' stato sostituito. Tabella grafica = punto 8. Da provare con Gemini reale.

**Punto 4a fatto (2026-12-09):** toggle "Numero di test desiderati" (spento di default; box dedicato con i due messaggi informativi, campo numerico attivo solo a toggle acceso; validazione >=1 solo se acceso). Modalita' interne rinominate `libero`/`obiettivo`; con il toggle acceso il numero e' un obiettivo e la copertura prevale (tolto `trim_to_target`, richiesta di recupero dei requisiti scoperti sempre attiva); `allocate_targets` e `generate_test_list` senza parametro `count_mode`. Riepilogo pagina 3 e box "Numero di test" di pagina 4 adattati e tradotti. Template `testCaseOutline.md` riscritto (blocchi libero/obiettivo). 251 test ok. Da provare con Gemini reale. **Resta il 4b:** istruzioni (rinomina box, prompt vincolante, chiamata globale per aggiungere/togliere casi, casi senza requisito di riferimento).

**Punto 4b fatto (2026-12-09):** box rinominato "Istruzioni per la generazione delle casistiche di test" (UI e Review) con testo di aiuto/placeholder nuovi; `_instructions_section` riscritta (istruzioni VINCOLANTI nelle fasi A e B, cedono solo a formato, standard e divieto di inventare; le richieste di aggiungere/togliere casi sono rimandate al passaggio globale); nuovo passaggio globale dopo tutte le user story (`parser/prompt/instructionCases.md`, `InstructionActionsResponse`, `TestListGenerator._apply_instructions`): una chiamata sull'elenco completo (T1..Tn) restituisce casi da aggiungere (senza requisito, origine `instructions`, requisito sintetico "Istruzioni dell'utente", poi fase B per gli step) e da togliere; se fallisce la lista generata resta e compare un avviso. `GenerationReport.instruction_actions` ({added, removed, notes}) e' pronto per il punto 5 (verifica istruzioni); il riepilogo dello stage mostra quanti casi aggiunti/tolti. 259 test ok. Da provare con Gemini reale (es. "aggiungi 5 casi dummy sull'argomento Y"). **Prossimo: punto 5** (tabella istruzioni rispettate/non rispettate).

**Punto 5 fatto (2026-12-09):** verifica ibrida delle istruzioni (`services/instructions_check.py`): una chiamata scompone le istruzioni in voci (`instructionItems.md`, tipi `titolo_lunghezza_min/max`, `casi_aggiunti`, `casi_rimossi`, `altro`); il codice controlla le voci misurabili sulla test list finale; un secondo prompt (`instructionJudge.md`) fa valutare le altre al modello su titoli, scenari e numero di step. Solo segnalazione, nessuna correzione: una voce di report per istruzione (categoria `istruzione_utente`, campo nuovo `status`: rispettata/parziale/non_rispettata/non_verificata) nel Report esistente, con evidenza e suggerimento. Parte a fine stage "test_cases" solo se ci sono istruzioni; un errore diventa un avviso e non ferma la generazione. 278 test ok. Da provare con Gemini reale. Tabella grafica = punto 8. **Prossimo: punto 6** (box Poste in pagina 2).

**Punto 6 fatto (2026-12-09):** pagina 2 riordinata in core (Numero di test desiderati, Test Data, Istruzioni) e sezione 🧩 OneApp - Poste Italiane (Dati iniziativa, poi Test Boost) in basso. Tutta la UI Poste della schermata e' in `frontend/components/poste_plugin.py` (rimosso `initiative_step.py`; Test Boost tolto da Test Data); costanti Poste raggruppate in `config.py` (`POSTE_*`, `INITIATIVE_*`). Dati iniziativa: obbligatori Nome iniziativa e ID iniziativa (asterisco), facoltativi Application Module, ID Requisito Utente, Nome EPICA; `application_module` ora arriva in ogni test case (colonna dell'export) e nel fingerprint. Messaggio di validazione in italiano. Stile della sezione plugin in `styles.css` (`st-key-plugin-poste`). Testi di Test Data e Boost tradotti. 284 test ok. **Prossimo: punto 7** (soglie Test Boost come minimi).

### Punto 7 fatto — soglie Test Boost come minimi (09/12/2026)
- `services/test_boost.py`: soglie cumulative minime (>25: 15%, >20: 40%, >10: 25%, >5: 20%), senza massimo né avvisi per eccesso. `required_counts`, `compute_quotas` (differenze cumulative), `assign_buckets` (sceglie per ogni soglia i casi che possono raggiungerla con meno riempimento).
- Si riempiono solo i casi necessari, fino alla soglia esatta; gli altri restano com'erano. Etichette: Oltre 25 / Oltre 20 / Oltre 10 / Oltre 5 (aggiornati `boostSteps.json`, `TEST_BOOST_HELP`, `PIPELINE_STAGES`, tabella in `progress_step.py`).
- Test: 287 passati.

### Punto 8 fatto — pagina 4 compatta (10/12/2026)
- Report: una tabella completa per categoria (colonne specifiche per conflitti, requisiti non coperti, esito istruzioni; colonne vuote omesse), in un blocco espandibile con conteggio. Avvisi generali: riga di riepilogo + tabella espandibile.
- Riquadro Test Boost compatto: badge "Soglie rispettate/non rispettate", riga step reali/aggiunti, tabella soglie, strip plot (`frontend/components/boost_chart.py`, ECharts: un punto per caso, corsie "Generati dal modello"/"Dopo il Test Boost", linee verticali alle soglie), avvisi Boost in blocco espandibile. `BoostReport.to_json` ha ora `distribuzione` (prima/dopo per caso).
- Blocchi per step: già un blocco per stage con il risultato in un espandibile; non modificati. Da verificare a occhio con `streamlit run app.py`.

### Punto 9 fatto — download ed export (10/12/2026)
- Un solo riquadro finale: messaggio di completamento, download Excel grande e centrato (primario), nota "🧩 OneApp - Poste Italiane" sul formato `.xlsm`, e due download secondari: `test_list.json` (test list finale, con gli step del Boost) e `report_finale.md`.
- `services/final_report.py` (nuovo): report Markdown con numero di test, esito istruzioni, requisiti non coperti, conflitti, altre segnalazioni, avvisi e Test Boost. Le colonne delle tabelle sono condivise con la pagina (`report_rows` ora in `processing_report.py`).
- Non incluso: token e costi per stage (da aggiungere se serve).

### Punto 10 fatto — passata sui testi in italiano (10/12/2026)
- Passi dell'app: Inserimento Documenti / Iniziativa e test / Revisione / Generazione. Fasi della pipeline (`PIPELINE_STAGES`), stati, pulsanti (Indietro, Continua, Genera la Test List, Interrompi, Riprova), messaggi di errore/avviso, titoli dei blocchi di risultato, dettagli di stage (`actions.py`), riga dei token.
- Messaggi di avanzamento dei servizi (estrazione, consolidamento, UI, generazione, istruzioni, trascrizione PDF) e controllo dei documenti (page 1) in italiano.
- Restano in inglese per scelta: Test Boost, Test List, Figma, Prompt, log/debug. Test: 295 passati.
- Da fare a occhio: `streamlit run app.py` e una generazione reale; i prompt a Gemini non sono stati toccati.

### Sgranulatura per raggiungere il numero desiderato (10/12/2026)
- Con un numero desiderato, se una User Story ha meno casi del suo obiettivo, `_granulate` (`services/test_case_generation.py`) chiede fino a 4 giri (60 casi per giro) di casi in più spezzando quelli raggruppati (prompt `parser/prompt/testCaseGranular.md`). Titoli duplicati scartati; si ferma quando il modello non trova altro. Senza numero non si fa nulla. Dettaglio dello stage: "N casi ottenuti sgranulando". Test: 301 passati; non provato con Gemini reale.
