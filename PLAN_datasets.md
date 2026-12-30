# Dataset in AION: documento di sviluppo

**Stato:** decisioni confermate (sezione 25), pronto per la fase 0
**Data:** 28 dicembre 2026
**Base di codice:** `main` remoto, commit `fff0f760` (AION Agents 2.3.0), head Alembic `c0h1a2t3s065`. Riferimenti allineati a questo commit: dalla 2.2.1, su cui è partita l'analisi, sono cambiati solo file di versione e note di rilascio
**Riferimento:** repo `AION-by-ASA-Computer/khub` (Knowledge Hub), commit `7e9df4f`

I percorsi e i numeri di riga si riferiscono a questa base. Le righe sono indicative: cercate il simbolo.

---

## 0. In breve

Sostituiamo i "documenti" degli agenti e dei progetti con i **Dataset**: raccolte di file indicizzate in un database vettoriale, interrogate dall'agente con ricerca ibrida, reranking e lettura puntuale delle pagine.

- Un admin crea un dataset, carica file e lo collega a uno o più agenti.
- Ogni progetto ha un dataset nascosto, con la stessa logica.
- Embedding, OCR e reranking si configurano nelle **Impostazioni** di AION. Senza un embedding esterno si usa un mini modello integrato.
- Ogni dataset ricorda il modello di embedding con cui è stato indicizzato. Cambiare modello richiede una reindicizzazione, che avviene senza interrompere le ricerche.
- Nuovo servizio **Qdrant**, separato dalla memoria attuale (Mnemos).
- Lo stato di ogni file e di ogni lavorazione è salvato nel DB e sopravvive ai riavvii.

---

## 1. Obiettivi e ambito

### 1.1 Obiettivi v1

1. Caricare file di **qualsiasi tipo** (upload manuale, multiplo, anche cartelle). Gli **ZIP** vengono aperti e il contenuto indicizzato.
2. Indicizzare tutto ciò che contiene testo estraibile, mantenendo il **numero di pagina reale**.
3. Ricerca ibrida (densa + BM25) con reranking.
4. Tool agente per cercare, leggere pagine, elencare file e portare l'originale nel workspace.
5. Stato di indicizzazione visibile, con retry, errori leggibili e avanzamento.
6. Reindicizzazione quando cambiano modello o parametri.
7. Migrazione automatica dei documenti esistenti, senza perdite.

### 1.2 Fuori ambito v1 (ma il modello dati li prevede)

- Connettori OneDrive / SharePoint / Google Drive / SMB.
- ACL per singolo file (in v1 il permesso è sull'intero dataset).
- Dataset sugli agenti privati degli utenti.
- Embedding visivi di pagine o immagini.
- Archivi diversi da ZIP (7z, RAR, TAR).
- Editor o versioni storiche dei file.

---

## 2. Decisioni di progetto

| # | Decisione | Motivo |
|---|---|---|
| D1 | **Qdrant** come servizio sidecar | È quello di Knowledge Hub: ibrido nativo (denso + sparso), filtri sul payload, nessuna estensione di SQLite da mantenere |
| D2 | Usiamo `qdrant-client` direttamente, non `qdrant-haystack` | Servono vettori nominati, Query API con fusione, generazioni di indice. Di KHub copiamo la logica, non il codice |
| D3 | Dataset ↔ agente è **molti-a-molti** | Lo stesso dataset (es. "Procedure HR") serve a più agenti senza indicizzare due volte |
| D4 | Il dataset di progetto è `kind='project'`, nascosto, non collegabile ad altro | Isolamento tra progetti |
| D5 | Il modello di embedding è fissato **per generazione di indice** | Query e documenti usano sempre lo stesso modello |
| D6 | Reindicizzazione **blue/green** | Si costruisce la nuova generazione mentre la vecchia risponde, poi si scambia |
| D7 | Tool **nativi** nel backend, non MCP e non mount del filesystem | L'agente non dipende più da `session_sandbox` per leggere i documenti |
| D8 | Coda **persistente in DB**, eseguita nel processo backend | `--workers 1` resta valido; in futuro si può estrarre un worker senza cambiare il modello |
| D9 | DOCX, PPTX, DOC, PPT, ODT, ODP convertiti in PDF e poi trattati come PDF | Pagine reali e citazioni coerenti per tutti i formati impaginati |
| D10 | Originali e testo estratto su disco in `data/datasets/`; Qdrant è **ricostruibile** | Il backup attuale copre già `data/`; il ripristino ricalcola gli embedding senza rifare l'OCR |
| D11 | Embedding, OCR e reranking si prendono dalle **Impostazioni** di AION, senza configurazioni separate per i dataset | Un solo posto per l'admin |
| D12 | Senza embedding esterno si usa un **mini modello integrato** (solo embedding) | Funziona subito, anche offline e dopo l'aggiornamento |
| D13 | Reranker opzionale, nessun modello integrato (`/v1/rerank`) | Senza reranker si usa l'ordine RRF |
| D14 | Nuovo ruolo di progetto **maintainer**: carica e gestisce i file | Si delega la documentazione senza dare la gestione del progetto |
| D15 | Vecchie API, UI e logica documenti rimosse, con migrazione automatica | Nessuna doppia implementazione |

---

## 3. Situazione attuale

### 3.1 Cosa esiste

Due implementazioni gemelle:

| | Agenti | Progetti |
|---|---|---|
| Logica | `src/agent_documents.py` | `src/projects/documents.py` |
| Tabella | `agent_documents` (migrazione `b6d7c8a055`) | `project_documents` (migrazione `s7p8v9n047`) |
| File | `config/profiles/<slug>/docs` e `derived/docs` | `data/projects/<slug>/context/docs` e `derived/docs` |
| API admin | `src/api/admin_agent_documents.py` | `src/api/admin_projects.py` (solo conteggi) |
| API utente | `src/api/v1/agent_documents.py` | `src/api/v1/projects.py` (circa 439-586) |

L'estrazione è condivisa (`src/projects/extraction.py`, processo figlio con protocollo JSON a righe). I limiti stanno in `project_settings`: 50 MB per file, 200 documenti, 1024 MB, 1000 pagine.

### 3.2 Perché va sostituito

1. Nessuna ricerca semantica: l'agente fa grep sui file di testo.
2. L'elenco completo dei documenti finisce nel system prompt, e ogni cambio di stato ricostruisce l'agente in cache.
3. Senza il server `session_sandbox` l'agente vede l'elenco ma non può aprire nulla.
4. Un solo lock di estrazione per tutto il backend: un PDF scansionato lungo blocca tutti.
5. Nessun tentativo automatico, nessuna fase distinta, stato ripreso solo all'avvio.
6. Upload tenuti interamente in memoria.
7. Lista chiusa di formati; per i formati non PDF le "pagine" sono blocchi di 8000 caratteri.
8. L'OCR sui PDF parte solo sotto i 60 caratteri: le pagine miste perdono contenuto.
9. Documenti "ready" anche quando l'estrazione è parziale o troncata.
10. Codice, tabelle, API e UI duplicati.

---

## 4. Cosa prendiamo da Knowledge Hub

### 4.1 Da copiare

| Logica KHub | File di riferimento (in `backend/app/`) | Uso in AION |
|---|---|---|
| Classificazione pagina PDF: nativa, scansionata, scansionata con OCR, mista | `components/ai_subcomponents/pymupdf4llm_AION_HS.py` (`classify_page`) | Parser PDF |
| Testo nativo in markdown con `pymupdf4llm`, OCR con GLM-OCR per le altre pagine | stesso file e `ocr_extractor.py` (render a 150 DPI) | Parser PDF |
| Chunk da 190 parole, overlap 80, soglia minima 50 | `components/AIONIndexingPipeline.py` | Default del chunker |
| Nome e percorso del file inclusi nel testo da embeddare | `vllm_document_embedder.py` (`meta_fields_to_embed`) | Testo di embedding |
| Denso + BM25 (`Qdrant/bm25` di fastembed) | `AIONIndexingPipeline.py` | Vettori del punto |
| Array di 3-5 query in una sola chiamata, deduplica | `MultiQuery_Hybrid_Retriever_AION_NO_DEPTH.py` | `dataset_search` |
| Reranking via `/v1/rerank`, soglia 0.30 | `vllm_reranker.py`, `AIONRetrievePipeline.py` | Retrieval |
| Lettura di intervalli di pagine `[[inizio, fine]]` | `aion_pdf_page_extractor.py`, `server_mcp.py` (`extract_pages`) | `dataset_read_pages` |
| Office convertito in PDF con LibreOffice, un profilo utente per conversione | `services/local_file_converter.py` | Normalizzazione |
| Coda con tentativi (max 5) e backoff esponenziale | `models/source_sync.py`, `services/onedrive/worker.py` | `dataset_jobs` |

### 4.2 Da correggere mentre copiamo

| Limite in KHub | In AION |
|---|---|
| Il chunking attraversa le pagine e solo il primo chunk di ogni blocco porta il tag: la pagina citata può essere sbagliata | Chunking **dentro la pagina**, con `page_start` e `page_end` |
| Modello di embedding preso da variabili d'ambiente, dimensione 1024 fissa nel codice | Modello e dimensione salvati per generazione |
| Excel non indicizzato | Parser tabellare con intestazione ripetuta |
| Gli errori OCR ("ERRORE OCR: ...") vengono indicizzati come testo | La pagina va in stato `failed`, nulla viene indicizzato |
| Un embedding fallito lascia `None` e il documento viene comunque scritto | Il job fallisce e viene ritentato |
| Se il reranker fallisce assegna punteggio 0.5 a tutti | Si usa l'ordine RRF e lo si segnala |
| Il reranking usa la concatenazione delle query | Parametro `question` dedicato |
| Stato salvato come tag sugli oggetti | Stato relazionale |
| Cancellazioni e rinomine scorrono l'intera collection | Cancellazione per filtro su `document_id` indicizzato |
| Chiamate HTTP sincrone e log dei payload completi | Client asincrono, a batch, senza contenuti né chiavi nei log |
| PDF e OCR ricalcolati a ogni lettura di pagina | Pagine estratte una volta e salvate |

---

## 5. Architettura

```mermaid
flowchart LR
  subgraph UI
    A[admin-ui: Dataset]
    C[chat-ui: File di progetto]
  end
  A --> API
  C --> API
  API[FastAPI /admin/datasets e /v1] --> DB[(aion.db: stato)]
  API --> FS[(data/datasets: originali e pagine)]
  DB --> W[Indexer: coda persistente]
  W --> P[Parser in processo figlio]
  P --> OCR[GLM-OCR]
  P --> FS
  W --> E[Embedding endpoint]
  W --> Q[(Qdrant)]
  AG[Agente] --> T[Tool nativi dataset_*]
  T --> Q
  T --> RR[Reranker]
  T --> FS
```

### 5.1 Nuovo package `src/datasets/`

| Modulo | Responsabilità |
|---|---|
| `service.py` | CRUD di dataset e documenti, collegamenti agli agenti, dataset di progetto |
| `access.py` | **Unico punto** che risponde a "quali dataset può usare questa sessione" e "chi può gestire questo dataset" |
| `storage.py` | Percorsi, nomi sicuri, scrittura in streaming, sha256, cancellazioni |
| `queue.py` | Creazione, presa in carico (lease), heartbeat, retry dei job |
| `worker.py` | Loop asincrono, avvio e arresto dal lifespan |
| `parsers/` | `base.py`, `archive.py`, `pdf.py`, `office.py`, `tabular.py`, `text.py`, `html.py`, `email.py`, `image.py`, `audio.py` |
| `parse_child.py` | Processo figlio con protocollo JSON a righe (evoluzione di `src/projects/extraction.py`) |
| `chunking.py` | Da pagine a chunk |
| `embeddings.py` | Client asincrono a batch verso l'endpoint delle Impostazioni, oppure modello integrato; sonda della dimensione |
| `sparse.py` | BM25 con fastembed |
| `rerank.py` | Client `/v1/rerank` |
| `vector_store.py` | Unico punto che parla con Qdrant |
| `indexes.py` | Generazioni, reindicizzazione, riconciliazione |
| `retrieval.py` | Pipeline di ricerca |

Da riusare senza riscrivere: `src/tools/ocr_client.py`, `src/tools/office_convert.py`, `src/tools/doc_ingest.py` (resta in uso anche per gli allegati di chat: **non cancellarlo**) e il driver del processo figlio di `src/projects/documents.py` (avanzamento, annullamento, timeout).

---

## 6. Modello dati

Convenzioni: modelli in `src/data/models.py`, `tenant_id String(64)`, ID con `new_uuid7_str()`. La migrazione deve essere **idempotente** (`create_all` gira prima di Alembic), sul modello di `b6d7c8a055`. Eventuali colonne aggiunte dopo vanno anche in `_patch_sqlite_columns` di `src/data/bootstrap.py`.

### 6.1 Impostazioni dei modelli (nessuna tabella nuova)

Si usano le impostazioni di AION (`/admin/settings`, `data/runtime.env`):

| Modello | Chiavi | Stato oggi | Se manca |
|---|---|---|---|
| Embedding | `AION_EMBEDDINGS_PROVIDER`, `AION_EMBEDDING_URL`, `AION_EMBEDDING_MODEL`, `AION_EMBEDDINGS_API_KEY` | già presenti (`MemorySection.tsx`) | mini modello integrato |
| OCR | `AION_OCR_*` | già presenti (`OcrSection.tsx`), con scelta "Integrato" | Tesseract integrato |
| Reranking | `AION_RERANK_BASE_URL`, `AION_RERANK_MODEL`, `AION_RERANK_API_KEY` | **da aggiungere**: nel codice non esiste | ordine RRF |

- Le chiavi del reranker vanno in `PANEL_SETTING_KEYS` (`src/access/admin_areas.py`), in `.env.example` e nel primo avvio (passo facoltativo), con pulsante di test come per gli altri.
- Embedding e reranking stanno in una sezione "Modelli di ricerca": l'embedding serve sia alla memoria sia ai dataset, e la UI deve dirlo quando si cambia.
- Le impostazioni si leggono **a ogni chiamata**, non all'import come in `src/query_memory.py`.
- Il client dei dataset supporta i provider già offerti: OpenAI compatibile, vLLM, Ollama, Google.

**Mini modello integrato.** Candidato: `paraphrase-multilingual-MiniLM-L12-v2` (384 dimensioni) via `fastembed`, la stessa libreria del BM25, incluso nell'immagine backend. Accetta input brevi (circa 128 token), quindi usa chunk più piccoli. Scelta, qualità in italiano e consumo di RAM si confermano nello spike.

### 6.2 `dataset_settings` (una riga per tenant)

`score_threshold` (0.30), `candidates_per_query` (20), `results_top_k` (8), limiti (`max_file_mb` 200, `max_documents_per_dataset` 5000, `max_dataset_mb` 10240, `max_pages_per_document` 3000, `max_archive_files` 2000, `max_archive_unpacked_mb` 2048), `parse_concurrency` (2). I limiti di documento oggi in `project_settings` si spostano qui; `max_members` e `max_soul_chars` restano dove sono.

### 6.3 `datasets`

| Colonna | Note |
|---|---|
| `id`, `tenant_id` | |
| `kind` | `library` \| `project` |
| `project_id` | FK `projects.id`, unico, valorizzato solo se `kind='project'` |
| `name`, `slug`, `description` | `slug` unico per tenant; la descrizione va nel prompt, quindi è importante |
| `chunk_size`, `chunk_overlap` | null = automatico: 190/80 con modello esterno, 80/20 con quello integrato |
| `language` | default `it` |
| `active_generation` | int, null finché non c'è un indice |
| `users_can_download` | bool, default true |
| `created_by`, `created_at`, `updated_at`, `deleted_at` | |

### 6.4 `dataset_documents`

| Colonna | Note |
|---|---|
| `id`, `tenant_id`, `dataset_id` | |
| `folder_path` | percorso virtuale, `""` = radice |
| `original_name`, `stored_name` | |
| `mime`, `size_bytes`, `sha256` | |
| `version` | incrementa quando il file viene sostituito |
| `status` | vedi 8.1 |
| `parser`, `parser_version` | permette di riestrarre solo ciò che serve |
| `page_count`, `pages_done`, `pages_failed` | |
| `error_code`, `error_message`, `warning` | codici stabili, tradotti dalla UI |
| `source_type` | `upload` in v1; poi `onedrive`, `sharepoint`, `gdrive`, `smb` |
| `external_id`, `external_version`, `external_url` | per i connettori |
| `uploaded_by`, `uploaded_at`, `parsed_at` | |

Unicità: (`dataset_id`, `folder_path`, `original_name`). Indice su (`dataset_id`, `sha256`) per segnalare i duplicati.

### 6.5 `dataset_pages`

`document_id`, `page_no`, `kind` (`native`, `ocr`, `sheet`, `text`, `transcript`), `status` (`ok`, `failed`, `empty`), `char_count`, `section` (nome del foglio o titolo). Il testo sta su disco, non nel DB.

### 6.6 `dataset_index_generations`

`id`, `dataset_id`, `generation`, copia delle impostazioni usate (`provider` o `builtin`, `base_url`, `model`, `dimension`, `api_key_encrypted` con `encrypt_value`, `probe_vector`), `collection`, `chunk_size`, `chunk_overlap`, `language`, `status` (`building`, `active`, `retired`, `failed`), `documents_total`, `documents_done`, `documents_failed`, `created_by`, `created_at`, `activated_at`.

### 6.7 `dataset_document_index`

PK (`document_id`, `generation`): `status` (`pending`, `indexed`, `failed`), `chunk_count`, `indexed_version`, `indexed_at`, `error`.

### 6.8 `dataset_jobs`

| Colonna | Note |
|---|---|
| `id`, `tenant_id`, `dataset_id`, `document_id`, `generation` | |
| `type` | `extract_archive`, `parse`, `index`, `delete_document`, `delete_dataset`, `reindex`, `reconcile` |
| `status` | `queued`, `running`, `succeeded`, `failed`, `cancelled` |
| `priority` | upload interattivi prima delle reindicizzazioni |
| `attempts`, `max_attempts` (5), `next_run_at` | backoff `2^tentativi` minuti |
| `lease_until`, `heartbeat_at` | un job `running` con lease scaduto torna `queued` |
| `progress_done`, `progress_total`, `stage` | |
| `error_code`, `error_message`, `created_at`, `finished_at` | |

### 6.9 `agent_datasets`

`tenant_id`, `profile_slug`, `dataset_id`, `position`, `created_by`, `created_at`. PK (`tenant_id`, `profile_slug`, `dataset_id`). `profile_slug` non ha FK perché gli agenti sono file YAML: la cancellazione di un agente (`src/api/admin.py`, circa riga 999) deve eliminare i collegamenti, **non** i dataset.

---

## 7. Archiviazione su disco

```
data/datasets/<dataset_id>/
  files/<document_id>/<stored_name>          originale
  derived/<document_id>/v<version>/
    normalized.pdf                           solo per i formati convertiti
    pages/p0001.md
    manifest.json
  tmp/                                       upload in corso
```

- Il percorso usa gli ID, mai i nomi scelti dall'utente. Rinominare o spostare non tocca il disco.
- Upload scritto a blocchi in `tmp/`, con calcolo di sha256 e controllo dei limiti, poi `rename` atomico.
- Nessuna di queste cartelle viene montata nel sandbox.
- Una riconciliazione all'avvio rimuove i file orfani e segnala le righe senza file.

---

## 8. Ciclo di vita

### 8.1 Stati di un documento

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> parsing
  parsing --> indexing
  parsing --> stored_only: nessun testo estraibile
  parsing --> failed
  indexing --> ready
  indexing --> partial: alcune pagine fallite
  indexing --> failed
  failed --> queued: retry
  ready --> queued: nuova versione
  ready --> deleting
  deleting --> [*]
```

- `ready`: tutto indicizzato.
- `partial`: cercabile, ma con pagine mancanti; la UI dice quante e perché.
- `stored_only`: formato senza testo (binario, archivio di un formato diverso da ZIP). È elencabile, cercabile per nome e scaricabile.

### 8.2 Regole della coda

1. Il worker prende i job con un `UPDATE ... WHERE status='queued'` in transazione breve (SQLite).
2. Mai tenere una transazione aperta durante parsing, OCR o chiamate di rete.
3. Parsing in processo figlio, concorrenza configurabile; embedding a batch.
4. Round-robin tra dataset, così un caricamento massivo non blocca gli altri.
5. Errori permanenti (file corrotto, password, formato) non si ritentano; errori di rete, 429 e 5xx sì.
6. All'avvio i job `running` tornano `queued` e il parsing riprende dalle pagine già scritte.
7. All'arresto si terminano i processi figli (sostituisce `shutdown_ingestions` in `src/api/main.py`, circa riga 543).
8. ID dei punti deterministici, `uuid5(document_id, generation, chunk_index)`: rieseguire un job non duplica nulla.

### 8.3 Archivi ZIP

Lo ZIP si apre al caricamento: ogni file contenuto diventa un documento normale, dentro una cartella con il nome dell'archivio e con la struttura interna conservata. L'archivio originale non viene conservato dopo l'estrazione.

- Job `extract_archive`, eseguito nel processo figlio. La UI mostra quanti file sono stati estratti, saltati e perché.
- Ogni file estratto passa per gli stessi controlli di un upload (dimensione, numero di documenti, spazio, magic bytes) e ha il suo stato, retry e cancellazione.
- I limiti si controllano **durante** la decompressione, senza fidarsi delle dimensioni dichiarate: `max_archive_files` (2000), `max_archive_unpacked_mb` (2048), rapporto massimo di compressione (100).
- Archivi annidati aperti fino a 2 livelli; oltre restano `stored_only`.
- Percorsi con `..`, assoluti o link simbolici vengono scartati.
- ZIP protetti da password o corrotti: `failed` con codice dedicato, nessun file estratto.
- Se si supera un limite l'estrazione si annulla per intero: niente archivi a metà.
- File di sistema ignorati (`__MACOSX/`, `.DS_Store`, `Thumbs.db`).
- Ricaricare lo stesso ZIP segue `on_conflict` per ogni file; i file spariti dalla nuova versione **non** vengono cancellati.
- DOCX, XLSX, PPTX e ODF sono tecnicamente ZIP ma **non** vanno aperti come archivi.

### 8.4 Sostituzione e cancellazione

- Stesso nome nella stessa cartella: la UI chiede **sostituisci** o **mantieni entrambi** (`on_conflict=replace|rename`).
- In sostituzione la vecchia versione resta cercabile finché la nuova non è indicizzata.
- In cancellazione il documento passa subito a `deleting` e la ricerca lo scarta (filtro sui risultati), poi il job rimuove punti, file e righe.

---

## 9. Parsing

| Formato | Trattamento | Unità citata |
|---|---|---|
| PDF | Classificazione per pagina; `pymupdf4llm` o OCR | pagina |
| DOC, DOCX, PPT, PPTX, ODT, ODP, RTF | LibreOffice verso PDF, poi come PDF; le note dei relatori PPTX vengono aggiunte alla pagina | pagina o slide |
| XLSX, XLS, ODS, CSV, TSV | `openpyxl` o `pandas`; blocchi di righe con **intestazione ripetuta**, markdown | foglio e righe |
| TXT, MD, JSON, YAML, XML, sorgenti | decodifica con rilevamento della codifica; sezioni per titolo o dimensione | parte |
| HTML | estrazione del testo principale, tabelle incluse | parte |
| EML, MSG | intestazioni e corpo; gli allegati diventano documenti figli (sotto-cartella) | parte |
| P7M | estrazione del contenuto firmato, poi il parser del formato interno | secondo il contenuto |
| PNG, JPG, JPEG, TIFF, WEBP, BMP | OCR; senza OCR `stored_only` | immagine |
| Audio e video | trascrizione se STT è configurato, altrimenti `stored_only` | intervallo di tempo |
| ZIP | aperto, un documento per file contenuto (8.3) | secondo il file |
| Tutto il resto | prova come testo se il contenuto è testuale, altrimenti `stored_only` | |

Regole:

- Il tipo si determina da **magic bytes** (libmagic è già nell'immagine), non dall'estensione.
- Il PDF parte dalla regola di KHub: immagine che copre almeno l'80% senza testo, oppure mista, va in OCR. In fase di spike va misurata la quota di pagine "miste" sui PDF dei clienti: con l'OCR su tutte, il costo può crescere molto. Se l'OCR restituisce meno testo di quello nativo, si tiene il nativo.
- OCR remoto non configurato: si usa **Tesseract** integrato (già nell'immagine, con l'italiano; oggi lo usa solo `ocr_mcp`). Qualità inferiore sulle scansioni: la UI lo segnala e "Riestrai" rifà l'OCR dopo aver configurato l'endpoint.
- `Dockerfile.backend` va esteso con `libreoffice-impress-nogui` (oggi ci sono solo Writer e Calc).
- Timeout per file e limiti di risorse sul processo figlio; per i formati compressi controllo del rapporto di decompressione.

---

## 10. Chunking

1. Si lavora **pagina per pagina**.
2. Pagine lunghe: finestre di `chunk_size` parole con `chunk_overlap`, rispettando paragrafi e righe di tabella quando possibile.
3. Code sotto le 50 parole unite al chunk precedente.
4. L'overlap tra pagine consecutive è ammesso; in quel caso `page_end > page_start`.
5. Fogli di calcolo: mai spezzare una riga; l'intestazione apre ogni chunk.
6. Testo da embeddare: `document_prefix` + percorso e nome del file + sezione + contenuto. Nel payload si salva il contenuto pulito.
7. Il conteggio resta entro `max_input_tokens` del profilo.

---

## 11. Modelli di embedding e reindicizzazione

### 11.1 Regola

La query viene embeddata con il modello salvato nella **generazione attiva** del dataset, non con quello delle Impostazioni al momento.

- Se il modello nelle Impostazioni coincide con quello della generazione, si usano URL e chiave correnti (così un endpoint spostato continua a funzionare). La frase di prova deve dare similarità coseno di almeno 0.999.
- Se è cambiato, si usano URL e chiave salvati nella generazione. La UI mostra "modello non aggiornato" con **Reindicizza** (e **Reindicizza tutti**).
- Se il vecchio endpoint non esiste più, la ricerca su quel dataset usa solo BM25, con avviso, fino alla reindicizzazione.
- Prima di salvare un nuovo modello di embedding, la UI dice quanti dataset andranno reindicizzati.

### 11.2 Quando serve reindicizzare

- Cambio del modello di embedding (anche dal modello integrato a uno esterno, o viceversa).
- Cambio di `chunk_size`, `chunk_overlap` o `language`.
- Indice mancante in Qdrant (ripristino da backup).

### 11.3 Sequenza

1. Creazione della generazione `n+1` in `building`.
2. Job `index` per tutti i documenti, leggendo le pagine già estratte (**nessun nuovo OCR**).
3. I file caricati nel frattempo vengono indicizzati in entrambe le generazioni.
4. A completamento: `active_generation = n+1` in una transazione.
5. Cancellazione dei punti della generazione `n`.
6. Se ci sono documenti falliti, lo scambio richiede conferma dell'admin ("attiva comunque"). L'annullamento elimina `n+1` e non tocca `n`.

---

## 12. Qdrant

- Una collection per **impronta** (modello + dimensione): `aion_ds_<hash8>`.
- Vettori nominati: `dense` (coseno, dimensione del profilo) e `bm25` (sparso con `modifier: idf`).
- Indici sul payload: `dataset_id` (con `is_tenant`), `generation`, `document_id`.

Payload di un punto:

```json
{
  "tenant_id": "default",
  "dataset_id": "0192...",
  "generation": 3,
  "document_id": "0192...",
  "version": 2,
  "chunk_index": 14,
  "page_start": 7,
  "page_end": 7,
  "file_name": "Manuale ferie.pdf",
  "folder_path": "HR/Procedure",
  "section": "",
  "text": "..."
}
```

Operazioni:

- Il servizio sta solo sulla rete interna, senza porte pubblicate, con API key (`AION_QDRANT_API_KEY`).
- Immagine con versione fissata (KHub usa `v1.16.3`; al momento dello spike scegliere la stabile corrente e allineare il client).
- Modello BM25 di fastembed **incluso nell'immagine** backend al build: le installazioni offline non possono scaricarlo. La lingua del BM25 segue `datasets.language`.
- Nei test unitari: `QdrantClient(":memory:")`.

---

## 13. Retrieval

```mermaid
sequenceDiagram
  participant A as Agente
  participant T as dataset_search
  participant Q as Qdrant
  participant R as Reranker
  A->>T: question, queries
  T->>T: risolve i dataset permessi alla sessione
  loop per query e per generazione
    T->>Q: prefetch denso + BM25, fusione RRF
  end
  T->>T: deduplica, scarta documenti non validi
  T->>R: question + candidati
  R-->>T: punteggi
  T-->>A: passaggi con documento e pagina
```

1. Da 1 a 7 query; 20 candidati per query.
2. Il filtro `dataset_id` + `generation` è **obbligatorio** in `vector_store.search`: la funzione solleva un errore se manca (stesso principio "fail closed" di KHub).
3. Dataset con modelli diversi: la query si embedda una volta per modello; il reranker dà la scala comune.
4. Deduplica per punto, massimo 3 chunk per pagina, al più 60 candidati al reranker.
5. Soglia 0.30 (configurabile e da tarare con il set di valutazione), top 8.
6. Senza reranker, o se non risponde: fusione per posizione, nessuna soglia, avviso nell'output.
7. Se l'embedding non risponde: solo BM25, con avviso.
8. Se nulla supera la soglia, il tool lo dice chiaramente. Non restituisce risultati deboli come se fossero buoni.

---

## 14. Integrazione con l'agente

### 14.1 Tool nativi (`src/runtime/dataset_tools.py`)

| Tool | Parametri | Restituisce |
|---|---|---|
| `dataset_search` | `question`, `queries[]`, `datasets[]?`, `folder?`, `document_ids[]?`, `top_k?` | passaggi con `document_id`, nome, percorso, pagine, punteggio |
| `dataset_read_pages` | `document_id`, `pages: [[da, a]]` | testo delle pagine; massimo 20 pagine e circa 60.000 caratteri per chiamata, con indicazione di come continuare |
| `dataset_list_documents` | `dataset?`, `folder?`, `name_contains?`, `offset`, `limit` | elenco paginato con stato e numero di pagine |
| `dataset_grep` | `pattern`, `document_ids[]?` | corrispondenze esatte nelle pagine (codici, numeri d'ordine): copre ciò che oggi fa il grep |
| `dataset_fetch_file` | `document_id` | copia l'originale nel workspace della sessione, per analisi con il codice (soprattutto Excel e CSV) |
| `dataset_view_page` | `document_id`, `page` | immagine della pagina per modelli con visione (**fase 6**) |

Modello di riferimento: la chiusura `(session_id, user_id, profile) -> Tool` di `src/runtime/mnemos_tools.py`, inclusi `emit_tool_start/end/error` e `_run_async`.

### 14.2 Aggancio

- Aggiunta condizionale in `build_all_tools` (`src/main.py`, circa 1025-1148): i tool esistono solo se la sessione ha almeno un dataset.
- Residenti, non differiti dietro `tool_search` (`src/runtime/tool_exposure.py`).
- Registrazione anche in `plan_mode.py` (sono di sola lettura, tranne `fetch_file`), `mcp_tool_result.py`, `mcp_tool_args.py`, `tool_offload.py`.
- Funzionano anche per sub-agent (con i dataset del proprio agente), automazioni, API key, WhatsApp e Telegram.

### 14.3 Prompt e cache

Nel system prompt entra un blocco breve: per ogni dataset nome, descrizione e numero di file, più le istruzioni d'uso (cercare prima di rispondere, approfondire con le pagine, citare nome e pagina). **Niente elenco dei file.**

La chiave di cache di `get_agent` (circa riga 1394) sostituisce `adocs:{...}` con la firma dei collegamenti (ID, nome, descrizione). Caricare un file non ricostruisce l'agente: i tool leggono lo stato al momento della chiamata.

### 14.4 Sicurezza nei tool

- I dataset permessi si calcolano **lato server** a ogni chiamata: agente della sessione più, se la chat è di progetto, il dataset di quel progetto (da `conversations.project_id`, mai da un parametro).
- Ogni `dataset_id` e `document_id` passato dal modello viene validato contro quell'insieme. Fuori dall'insieme la risposta è "non trovato".
- Il contenuto dei file è **non fidato**: va incapsulato e marcato come dato, mai come istruzione.

### 14.5 Citazioni

Formato stabile `[nome file, p. N]`, con `document_id` e pagina nei metadati dell'evento del tool. chat-ui rende la citazione cliccabile e apre il file alla pagina.

---

## 15. API

Errori con codici stabili (`dataset_not_found`, `file_too_large`, `embedding_not_configured`, `reindex_in_progress`, ...). Aggiornare l'OpenAPI e i test di contratto.

### 15.1 Admin

| Metodo e percorso | Scopo |
|---|---|
| `GET, POST /admin/datasets` | elenco, creazione |
| `GET, PATCH, DELETE /admin/datasets/{id}` | dettaglio con contatori, modifica, cancellazione |
| `GET, POST /admin/datasets/{id}/documents` | elenco paginato e filtrabile, upload (un file per richiesta, `folder_path`, `on_conflict`) |
| `GET, PATCH, DELETE /admin/datasets/{id}/documents/{doc}` | dettaglio, spostamento, cancellazione |
| `GET .../documents/{doc}/download` e `.../pages/{n}` | originale, testo estratto |
| `POST .../documents/{doc}/retry` e `.../documents/bulk` | retry, azioni multiple |
| `POST /admin/datasets/{id}/reindex` e `.../reindex/{gen}/cancel`, `.../activate` | generazioni |
| `GET /admin/datasets/{id}/jobs` | stato della coda |
| `POST /admin/datasets/{id}/search` | prova di ricerca, con punteggi per fase |
| `GET, PUT /admin/profiles/{slug}/datasets` | collegamenti di un agente |
| `GET, PUT /admin/dataset-settings` | limiti e parametri di ricerca |
| `GET, POST /admin/settings` (esistenti) più un test del reranker | modelli |

Per l'avanzamento basta il polling ogni 3 secondi, come oggi.

### 15.2 Utente

- Progetto: `/v1/projects/{slug}/files*` (elenco, upload, download, retry, cancellazione, pagine). Leggono tutti i membri; scrivono proprietario, admin, **maintainer** e super-admin (nuovo `service.can_manage_files`).
- Agente: `/v1/agents/{slug}/datasets` e `.../documents/{id}/download` (sola lettura, se `users_can_download`), con il controllo `resolve_profile_for` di oggi.
- Le vecchie `/v1/.../documents*` e `/admin/profiles/{slug}/documents*` vengono rimosse nella stessa release, senza alias. La rimozione va scritta nelle note di rilascio.

---

## 16. Permessi e audit

- Nuova area admin `datasets` in `src/access/admin_areas.py`, con le regole per `/admin/datasets*`; `/admin/dataset-settings*` sotto `settings`. `test_admin_rbac.py` fallisce se una route resta non mappata.
- Nuovo tipo di risorsa `dataset` in `src/access/catalog.py` e `manage.py`: un amministratore delegato gestisce solo i dataset creati da lui o autorizzati.
- Collegare un dataset a un agente richiede di poter gestire **entrambi**.
- Chi può usare l'agente può cercare nei suoi dataset. La UI lo dice al momento del collegamento.
- I dataset di progetto non compaiono in `/admin/datasets`; la pagina Progetti mostra solo contatori.
- Audit con `record_admin_action`: `dataset.create/update/delete`, `dataset.document_add/delete/replace`, `dataset.attach/detach`, `dataset.reindex`, `dataset_settings.update`, `project.member_role`.
- `src/audit_chain/middleware.py` (righe 47-48) mappa `project.document_add/delete` su funzioni che rimuoveremo: rimappare, o l'audit sparisce senza errori.

---

### 16.1 Ruolo maintainer nei progetti

| Azione | Proprietario | Admin | Maintainer | Membro |
|---|---|---|---|---|
| Leggere e scaricare i file | sì | sì | sì | sì |
| Caricare, sostituire, spostare, eliminare, riprovare | sì | sì | **sì** | no |
| Membri, ruoli, impostazioni, SOUL | sì | sì | no | no |
| Eliminare o trasferire il progetto | sì | no | no | no |

- `src/projects/service.py`: `ROLE_MAINTAINER = "maintainer"` in `ROLES` e `ASSIGNABLE_ROLES`, **non** in `MANAGER_ROLES`; nuova funzione `can_manage_files`.
- La colonna `project_members.role` è `String(16)` senza vincoli: non serve migrazione.
- `src/api/v1/projects.py`: nuovo controllo per le route dei file, `can_manage_files` nella risposta del progetto. `src/api/admin_projects.py` (righe 69 e 75): aggiungere il valore ai `Literal`.
- UI: `MembersSection.tsx`, `InviteMembersMenu.tsx`, `admin-ui/app/projects/page.tsx`, stringhe nelle 5 lingue.
- I permessi sulla memoria di progetto non cambiano.

---

## 17. Interfacce

Prima di scrivere codice leggere `admin-ui/AGENTS.md`. Tutte le stringhe nelle 5 lingue (it, en, de, es, fr).

### 17.1 admin-ui

- **Nuova voce "Dataset"** (`lib/admin-nav.ts`, gruppo agenti; `lib/auth/permissions.ts`).
- **Elenco**: nome, file, dimensione, stato dell'indice, modello, agenti collegati.
- **Dettaglio**, con schede:
  - *File*: drag and drop multiplo e di cartelle, albero cartelle, coda di upload, stato per file con pagine lette, errore leggibile, retry singolo e multiplo, anteprima delle pagine estratte.
  - *Prova ricerca*: query libera, risultati con pagina e punteggi. Serve per capire se un dataset funziona.
  - *Agenti*: collegamenti.
  - *Impostazioni*: descrizione (con spiegazione che la legge l'agente), lingua, chunking, modello, reindicizzazione, download utenti, cancellazione.
- **Impostazioni → Modelli di ricerca**: l'embedding esistente, il nuovo reranker con test, l'indicazione del modello integrato quando non c'è un endpoint.
- **Editor agente**: la scheda "Documenti" diventa "Dataset" (selezione, "crea nuovo"). Rimuovere `components/profiles/ProfileDocumentsSection.tsx`.
- **Progetti**: colonne e limiti adattati.

### 17.2 chat-ui

- Pannello "File" del progetto: stessa esperienza, sopra il dataset nascosto. La parola "dataset" non compare. `components/projects/DocumentsSection.tsx` si riscrive sulle nuove API; `ProjectSidePanel`, `ProjectWorkspace`, `ProjectPageSummary`, `dock/ProjectFilesSection`, `dock/ArtifactsPanel` si adattano.
- File dell'agente: elenco in sola lettura con ricerca per nome (sostituisce `dock/AgentFilesSection.tsx` e `lib/api/agent-documents.ts`).
- Card dei tool `dataset_*` e citazioni cliccabili.

---

## 18. Migrazione dei dati esistenti

La esegue il **backend all'avvio**, non `scripts/upgrade_runner.py`: il container di upgrade non vede il volume `aion_data`.

1. Migrazione Alembic: solo creazione delle nuove tabelle.
2. Task idempotente con stato salvato (riprendibile):
   - per ogni agente con documenti: dataset `Documenti di <agente>`, collegato a quell'agente;
   - per ogni progetto con documenti: dataset `kind='project'`;
   - **copia** degli originali con verifica sha256;
   - PDF e immagini: si riusano le pagine già estratte (nessun nuovo OCR);
   - formati non PDF: nuova estrazione, per ottenere pagine reali.
3. Indicizzazione in coda con l'embedding delle Impostazioni, se risponde, altrimenti con il modello integrato.
4. Se l'embedding esterno è configurato ma non risponde, i job restano in attesa e l'admin vede l'errore: non si ripiega in silenzio sul modello integrato.
5. Tutta la logica vecchia è rimossa; tabelle e file vecchi restano, non più letti, **per una release** per poter tornare indietro. La release successiva li elimina.
6. Banner per l'admin: documenti migrati, falliti, configurazione mancante.

Criterio di accettazione: partendo da una copia di un'installazione reale, ogni documento precedente è presente, apribile e cercabile.

---

## 19. Codice da rimuovere o modificare

| Cosa | Azione |
|---|---|
| `src/agent_documents.py`, `src/api/admin_agent_documents.py`, `src/api/v1/agent_documents.py` | rimuovere (e i mount in `src/api/admin.py`, `src/api/v1/__init__.py`) |
| `src/projects/documents.py`, `src/projects/extraction.py` | spostare la parte riusabile in `src/datasets/`, rimuovere il resto |
| `src/api/v1/projects.py` (endpoint documenti), `src/api/admin_projects.py` (conteggi) | riscrivere sul dataset |
| `src/projects/service.py` (circa 658-688) | la cancellazione del progetto elimina dataset, punti e file |
| `src/projects/workspace.py` (`build_project_prompt`) | togliere l'elenco documenti; **SOUL resta** |
| `src/main.py` (circa 1292-1334, 1394, 1448) | nuovo blocco prompt e nuova firma |
| `src/api/main.py` (327-338, 543) | avvio e arresto del worker |
| `src/session_workspace.py` | via tutti i rami `agent/`; `project/` ridotto a `SOUL.md` |
| `src/security/session_env.py`, `session_runner.py`, `container_policy.py`, `container_runtime.py`, `src/projects/sessions.py` | via `AION_AGENT_ROOT`, mount `/agent` e percorsi Landlock |
| `mcp_servers_std/session_sandbox/server.py`, `src/runtime/mcp_tool_args.py` | via la gestione di `agent/` e di `project/docs` |
| `src/runtime/profile_layout.py` | la cartella per agente resta (YAML e `SOUL.md`); via `docs/` e `derived/` dopo la migrazione |
| `src/data/bootstrap.py` (circa 110) | via la patch di `project_documents` con la tabella |
| Test | vedi 22 |

---

## 20. Deploy, operazioni, backup

- **Compose**: servizio `qdrant` e volume `qdrant_data` in `docker-compose.yml`, `docker-compose.ghcr.yml`, `docker-compose.dev.yml` (porta solo su 127.0.0.1); eventuale `docker-compose.vector.yml` per lo sviluppo senza stack completo.
- **Variabili**: `AION_QDRANT_URL` (default `http://qdrant:6333`), `AION_QDRANT_API_KEY`, `AION_DATASETS_ENABLED`, `AION_DATASET_PARSE_CONCURRENCY`; aggiornare `.env.example` e `.env.docker.example`.
- **Immagine backend**: include il mini modello di embedding, il BM25 e `fastembed`.
- **Upgrade**: script in `scripts/upgrades/<versione>.py` che genera la API key con `ctx.ensure_env_key`. `install.sh` scarica il compose a ogni passo, quindi il nuovo servizio parte: va **provato** su un'installazione reale, anche con il pulsante di aggiornamento (`docker/updater`).
- **Qdrant irraggiungibile**: il backend parte comunque; i job restano in coda; `dataset_read_pages`, `list` e `grep` funzionano; `/health` segnala il problema.
- **Backup**: `data/datasets/` è già incluso da `src/backup/inventory.py`. L'indice Qdrant non si salva: la riconciliazione all'avvio confronta conteggi e collection e, se mancano, reindicizza. Documentare il tempo di ricostruzione in `docs/deployment/backup.md`.
- **Spazio disco**: i dataset aumentano molto i backup e l'archivio pre-upgrade di `install.sh`. Aggiungere il controllo di spazio e mostrare la dimensione nella UI.
- **Risorse**: indicare nella guida RAM e disco per Qdrant e i requisiti dei modelli di embedding e reranking, misurati nello spike.
- **Osservabilità**: lunghezza della coda, durata per fase, errori per codice, latenza di ricerca. Nei log mai contenuti, query complete o chiavi.

---

## 21. Sicurezza

1. Isolamento tra dataset e progetti verificato da test dedicati (il rischio più grave).
2. Upload: nomi sanificati, percorsi basati su ID, limiti controllati durante lo streaming, magic bytes.
3. Parser in processo separato con timeout e limiti; LibreOffice senza macro e senza rete, profilo temporaneo per conversione.
4. HTML e SVG mai serviti inline con contenuto attivo: download come allegato con `nosniff`.
5. Prompt injection dai documenti: marcatura del contenuto e revisione dei tool che scrivono o inviano.
6. Verificare che i sandbox e i server MCP custom con rete non raggiungano Qdrant; l'API key è la seconda difesa.
7. **Correzione indipendente, da fare subito:** `src/query_memory.py` (circa righe 58-61) scrive nei log a livello INFO gli header delle richieste di embedding, chiave API compresa. Va rimosso senza aspettare questo progetto, e le chiavi finite nei log vanno ruotate.

---

## 22. Test e qualità

**Unitari e di integrazione** (`src/test/datasets/`):

- coda: retry, backoff, lease scaduto, ripresa dopo riavvio, idempotenza, cancellazione durante il parsing;
- parser: un file di prova per formato, PDF misto e scansionato, OCR assente, file corrotto o protetto;
- ZIP: cartelle conservate, limiti, zip bomb, percorsi con `..`, password, annidamento, ricaricamento;
- chunking: pagine corrette, tabelle, limiti di token;
- generazioni: scambio, annullamento, upload durante la reindicizzazione;
- retrieval: filtro obbligatorio, reranker giù, embedding giù, più modelli;
- isolamento: utente senza agente, progetto altrui, `document_id` di un altro dataset;
- permessi admin e audit;
- migrazione: eseguita due volte, interrotta a metà.

Portare i test del driver da `test_project_documents.py`; rimuovere `test_agent_documents.py` (conservando `test_flat_profiles_move_into_agent_folders`); adattare `test_project_folders.py`, `test_mcp_tool_args.py`, `test_projects_api.py`; mantenere `test_doc_ingest.py`.

**Valutazione del retrieval** (`evals/datasets/`): un corpus in italiano e inglese con almeno 50 domande con documento e pagina attesi. Metriche: recall@8, MRR, pagina corretta. Si esegue a ogni modifica di chunking, soglia o modello. Le soglie di accettazione si fissano dopo la prima misura dello spike.

**E2E manuale**: crea dataset, carica PDF nativo, scansione, DOCX, PPTX, XLSX; collega; chiedi in chat; apri la citazione; reindicizza mentre chiedi; cancella un file e verifica che sparisca.

---

## 23. Piano di lavoro

Taglie relative: **S** piccola, **M** media, **L** grande. Le funzioni restano dietro `AION_DATASETS_ENABLED=0` fino alla fase 5.

### Fase 0: fondamenta (sblocca tutto)

| ID | Attività | Taglia | Fatto quando |
|---|---|---|---|
| F0.1 | Spike: Qdrant + BGE-M3 + reranker + BM25 italiano su un corpus reale; quota di pagine miste; misure di RAM e tempi | M | rapporto con numeri e default confermati |
| F0.2 | Modelli SQLAlchemy e migrazione | M | idempotente su DB nuovo ed esistente |
| F0.3 | Qdrant nei compose, variabili, `vector_store.py` | M | stack dev e ghcr partono; test in memoria |
| F0.4 | **Contratti**: schemi API, firme dei tool, payload, codici errore | S | approvati da backend e frontend |
| F0.5 | Impostazioni del reranker, `dataset_settings`, client embedding con modello integrato | M | con e senza endpoint esterno si ottiene un vettore; test del reranker |
| F0.6 | Correzione del log in `query_memory.py` | S | rilasciabile da sola |

### Fase 1: ingestione

| ID | Attività | Taglia | Dipende da |
|---|---|---|---|
| F1.1 | `storage.py` e upload in streaming | M | F0.2 |
| F1.2 | Coda e worker con avvio e arresto | L | F0.2 |
| F1.3 | Processo di parsing, PDF, immagini, OCR | L | F1.2 |
| F1.4 | Office verso PDF, fogli di calcolo, testo, HTML, email, P7M, audio | L | F1.3 |
| F1.7 | Apertura degli ZIP con limiti e controlli | M | F1.1, F1.2 |
| F1.5 | Chunking, embedding, BM25, scrittura su Qdrant | L | F0.3, F0.5, F1.3 |
| F1.6 | API admin di dataset e documenti, permessi, audit | L | F0.4, F1.1 |

**Traguardo:** via API si carica una cartella mista e ogni file arriva a `ready`, `partial` o `stored_only` con motivo, anche riavviando il backend a metà.

### Fase 2: retrieval e agente

| ID | Attività | Taglia | Dipende da |
|---|---|---|---|
| F2.1 | `retrieval.py` con reranker e degradazioni | L | F1.5 |
| F2.2 | `access.py` e test di isolamento | M | F0.2 |
| F2.3 | Tool `search`, `read_pages`, `list`, `grep`, `fetch_file` | L | F2.1, F2.2 |
| F2.4 | Prompt, cache, registrazioni runtime, canali | M | F2.3 |
| F2.5 | Set di valutazione | M | F0.1 |

**Traguardo:** un agente con dataset risponde citando file e pagina corretti; recall sopra la soglia concordata.

### Fase 3: admin-ui

| ID | Attività | Taglia | Dipende da |
|---|---|---|---|
| F3.1 | Nav, area, elenco dataset | M | F0.4 |
| F3.2 | Dettaglio File con upload e stati | L | F1.6 |
| F3.3 | Sezione Modelli di ricerca e avviso di reindicizzazione | M | F0.5 |
| F3.4 | Scheda Dataset nell'editor agente | S | F1.6 |
| F3.5 | Prova ricerca | M | F2.1 |

### Fase 4: progetti e chat-ui

| ID | Attività | Taglia | Dipende da |
|---|---|---|---|
| F4.1 | Dataset nascosto di progetto (creato al primo upload) e API `/v1` | M | F1.6, F2.2 |
| F4.2 | Pannello File del progetto | L | F4.1 |
| F4.3 | File dell'agente in sola lettura | S | F4.1 |
| F4.4 | Card dei tool e citazioni con apertura alla pagina | M | F2.3 |
| F4.5 | Ruolo maintainer (backend, chat-ui, admin-ui, test) | M | F4.1 |

### Fase 5: migrazione, rimozione, rilascio

| ID | Attività | Taglia | Dipende da |
|---|---|---|---|
| F5.1 | Migrazione automatica e banner | L | F1, F4.1 |
| F5.2 | Rimozione del vecchio codice (sezione 19) | M | F5.1 |
| F5.3 | Reindicizzazione blue/green completa in UI, riconciliazione | L | F1.5, F3.2 |
| F5.4 | Upgrade, updater, backup e ripristino provati | M | F0.3 |
| F5.5 | Documentazione (`docs/`, `CLAUDE.md`) e note in `releases/next/` (it, en) | M | tutto |
| F5.6 | Flag attivo di default | S | criteri di rilascio |

### Fase 6: dopo il rilascio

Vista immagine delle pagine, connettori (a partire da SharePoint/OneDrive, riusando la logica di sync di KHub), altri formati di archivio, dataset per agenti privati, ACL per cartella, worker separato.

### Suddivisione suggerita

| Filone | Attività |
|---|---|
| Backend ingestione | F0.2, F1.1-F1.4, F1.7 |
| Backend ricerca e agente | F0.1, F0.3, F0.5, F1.5, F2 |
| Frontend admin | F3 |
| Frontend chat e API progetto | F4 |
| Piattaforma e rilascio | F0.3, F5 |

Dopo F0.4 i frontend lavorano su risposte simulate, in parallelo al backend.

### Criteri di rilascio

- Test verdi, compresi isolamento e migrazione.
- Migrazione provata su una copia di un'installazione reale.
- Upgrade, rollback e ripristino da backup provati.
- Valutazione del retrieval sopra soglia.
- Commenti nel codice come richiesto da `CLAUDE.md`.

---

## 24. Rischi

| Rischio | Mitigazione |
|---|---|
| Il cliente non ha endpoint di embedding o reranking | Mini modello integrato, ricerca ibrida con BM25, guida per passare a un modello migliore |
| Il modello integrato è debole sull'italiano o pesa sulla CPU | Misurarlo nello spike e nel set di valutazione |
| OCR lento su archivi grandi | Priorità in coda, concorrenza configurabile, avanzamento visibile |
| SQLite in contesa con molte scritture di stato | Transazioni brevi, avanzamento aggiornato a intervalli |
| Indicizzazione che rallenta la chat (processo unico) | Parsing in processi figli, concorrenza bassa, misure nello spike |
| Fuga di dati tra dataset | Un solo punto di accesso, filtro obbligatorio, test dedicati |
| Migrazione parziale | Copia e non spostamento, task riprendibile, vecchi dati per una release |
| Disco pieno | Limiti, controllo dello spazio prima di accettare upload |
| Licenza di PyMuPDF (AGPL), già dipendenza | Segnalare a chi segue le licenze, dato che il suo uso cresce |

---

## 25. Decisioni confermate

| # | Decisione |
|---|---|
| Q1 | Modelli dalle Impostazioni di AION; se manca l'embedding, mini modello integrato (solo embedding) |
| Q2 | Download dei file degli agenti attivo di default, disattivabile per dataset |
| Q3 | Dataset solo sugli agenti creati dall'admin; non sugli agenti privati degli utenti nella v1 |
| Q4 | Nuovo ruolo maintainer per caricare e gestire i file di progetto |
| Q5 | In una chat di progetto l'agente cerca sia nei file del progetto sia nei dataset dell'agente, indicando la provenienza |
| Q6 | Gli ZIP si aprono subito, già nella v1, con limiti di dimensione e numero di file |
| Q7 | Audio e video solo se STT è già configurato |
| Q8 | Migrazione automatica e deprecazione di tutta la logica precedente |
