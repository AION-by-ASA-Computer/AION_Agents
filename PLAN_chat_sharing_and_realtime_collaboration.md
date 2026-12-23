# Piano: condivisione chat e collaborazione in tempo reale nei progetti

Stato: **implementato** sul branch `feat/chat-sharing-realtime` (23/12/2026),
seguendo le decisioni proposte (D1 collaborazione in scrittura, D2 link
pubblico revocabile, D3 default privato per progetto, D4 nessuna scorciatoia
super-admin, D5 workspace sessione condiviso).
Base: `main` a `9edec8a3` (2.0.0), in un worktree separato
(`../AION_Agent-chat-sharing`, branch `feat/chat-sharing-realtime`), così
nessuna modifica tocca il worktree principale né i file `PLAN_device_*.md` /
i worktree dei device.

Indice:

1. [Obiettivi](#1-obiettivi)
2. [Esperienza utente proposta](#2-esperienza-utente-proposta)
3. [Decisioni da confermare](#3-decisioni-da-confermare)
4. [Permessi e sicurezza](#4-permessi-e-sicurezza)
5. [Dati e migrazione](#5-dati-e-migrazione)
6. [Realtime: un solo posto dove nascono gli eventi](#6-realtime-un-solo-posto-dove-nascono-gli-eventi)
7. [API](#7-api)
8. [chat-ui](#8-chat-ui)
9. [Limiti, privacy, pulizia](#9-limiti-privacy-pulizia)
10. [Test](#10-test)
11. [Fasi e commit](#11-fasi-e-commit)
12. [File toccati / punti di attenzione](#12-file-toccati--punti-di-attenzione)

---

## 1. Obiettivi

1. **Spazio condiviso nelle chat di progetto**: ogni progetto ha una sezione
   "Chat condivise" con le chat che i membri decidono di mostrare a tutti i
   partecipanti del progetto (membri attuali e futuri).
2. **Visibilità per chat**: il proprietario di una chat di progetto cambia la
   visibilità tra `private` (solo lui, comportamento attuale) e `project`
   (tutta la chat, messaggi passati e futuri, visibile a tutti i partecipanti
   del progetto). Il progetto ha un **default per le nuove chat** scelto dal
   proprietario/admin del progetto.
3. **Collaborazione in tempo reale**: quando una chat è condivisa nel progetto,
   i partecipanti vedono le modifiche nello stesso istante — nuovi turni,
   token in streaming, tool/timeline, modifiche a titolo/metadata, eliminazioni,
   fork — e possono collaborare scrivendo nuovi turni nella stessa chat
   (stile Google Docs, con un solo turno attivo alla volta).
4. **Condivisione fuori dalla piattaforma**: il proprietario può creare un
   link pubblico `…/share/<token>` in sola lettura, senza login, revocabile e
   opzionalmente con scadenza, che mostra la chat (anche live) a chiunque abbia
   il link.
5. **Sicurezza**: nessun accesso implicito. Chi non è membro del progetto, chi
   è stato rimosso, chi perde il permesso `projects`, chi non ha più il link
   attivo e chi non è proprietario della chat non deve poter leggere, ricevere
   eventi SSE, scaricare file o far partire turni. I dati personali (credenziali
   MCP, memoria personale, SQL QueryMemory, allegati di altre chat) restano
   isolati per utente anche dentro una chat condivisa.

Non obiettivi della prima PR:

- condivisione selettiva chat → singolo utente (fuori dal progetto);
- commenti/thread di collaborazione su un singolo messaggio (i side thread
  restano da definire, vedi §4.4);
- editing collaborativo *dello stesso testo* di un messaggio (i messaggi sono
  immutabili nella chat; si collabora aggiungendo turni, non modificando il
  testo di un altro);
- permessi per-chat granulari oltre `private`/`project` + link pubblico.

---

## 2. Esperienza utente proposta

### Nella chat (intestazione)

- Chip di stato accanto al titolo: `Privata` / `Condivisa nel progetto` /
  `Link pubblico attivo` (con icona e, se utile, numero di partecipanti).
- Menu "Condivisione" (solo proprietario):
  - **Visibilità nel progetto** (solo per chat di un progetto):
    `Privata` / `Visibile a tutti i partecipanti del progetto`.
    Spiegazione chiara: chi è nel progetto vede la chat e può scrivere;
    rimuovendo la condivisione gli altri perdono l'accesso subito.
  - **Link pubblico**: crea/copia link, scadenza opzionale (es. 1/7/30 giorni
    o mai), revoca/ruota, avviso esplicito che chiunque abbia il link potrà
    leggere la conversazione (inclusi eventuali messaggi di altri
    collaboratori) e che i file/allegati non sono inclusi di default.
- Presenza: piccoli avatar dei partecipanti che stanno guardando la chat
  ("stile Google Docs"), aggiornati via SSE. Per il link pubblico solo un
  contatore anonimo, senza identità.
- Composer:
  - abilitato per il proprietario e per i membri del progetto quando la chat è
    `project`; disabilitato se non si ha accesso al profilo agente della chat.
  - se un altro partecipante sta generando: banner "Marco sta rispondendo…"
    e composer disabilitato finché il turno non finisce (nessuna cancellazione
    silenziosa del turno altrui).
  - "Ferma" visibile solo a chi ha avviato il turno e al proprietario della
    chat (vedi matrice §4.2).
- Messaggi: ogni messaggio `user` mostra autore (nome/avatar) quando la chat
  è condivisa; anche il messaggio `assistant` registra chi ha avviato il turno
  (utile per audit e per "AION (per Marco)").
- Se si perde l'accesso (rimozione dal progetto, visibilità tornata privata,
  link revocato) la SSE si chiude e la UI mostra "Non hai più accesso a questa
  chat" senza rivelare altro.

### Nel progetto

- **Pagina progetto**: nuova sezione **Chat condivise** (tab/scheda accanto a
  "Le tue chat") con tutte le chat condivise del progetto, di tutti i membri,
  con autore e ultima attività; il proprietario vede anche le proprie chat
  condivise (con badge "tua"), gli altri membri le vedono come chat del
  progetto. Le chat private continuano a stare solo in "Le tue chat".
- **Sidebar**: nel ramo del progetto, sotto le proprie chat, una voce
  "Condivise" con le chat condivise; click per aprirle. Le cartelle personali
  restano personali (si applicano solo alle proprie chat, non alle condivise
  altrui).
- **Impostazioni progetto** (`ProjectSettingsDialog`, già esistente): nuova
  sezione "Chat" con **visibilità predefinita delle nuove chat**:
  `Privata` (default) o `Visibile a tutti i partecipanti del progetto`.
  Modificabile da owner e admin del progetto; vale solo per le chat create
  dopo il salvataggio (nessuna modifica retroattiva). Il server applica il
  default alla creazione (non si fida del client).

### Link pubblico

- Pagina dedicata `/share/<token>`, fuori dalla shell di chat-ui (niente
  sidebar/login), branding AION / logo aziendale, messaggi in sola lettura,
  aggiornamento live via SSE (se la chat è in streaming si vede arrivare il
  testo). Stato `non trovato` / `scaduto` / `revocato` senza distinguere
  troppo i casi (evitare enumerazione). `noindex`, `Referrer-Policy:
  no-referrer`, `Cache-Control: no-store`, nessun download di allegati né
  export PDF nella prima versione.
- Il token compare solo nell'URL: hash/lookup lato server, niente log del
  token, niente terze parti nei contenuti pubblici.

---

## 3. Decisioni da confermare

Proposta (le prime due sono le più importanti):

- **D1 — Collaborazione**: nella chat `project` i partecipanti del progetto
  possono **leggere e inviare nuovi turni** (non solo guardare). Il
  proprietario conserva i poteri distruttivi/amministrativi (titolo,
  visibilità, eliminazione, fork/edit/delete messaggi, link pubblico).
  Alternativa: condivisione in sola lettura (più semplice, ma non è
  "collaborazione tra più persone").
- **D2 — Link pubblico**: link `share/<token>` in lettura, live, revocabile,
  con scadenza opzionale; niente scrittura da anonimi; allegati/file esclusi
  di default. Il proprietario può crearlo anche per una chat condivisa nel
  progetto? Sì, con avviso esplicito che espone anche i messaggi dei
  collaboratori (oppure vietarlo finché la chat è `project`).
- **D3 — Default progetto**: `private` per i progetti esistenti; il default
  vale solo per le nuove chat; owner e admin del progetto possono cambiarlo.
- **D4 — Super-admin**: resta la regola "nessun admin legge le chat altrui":
  anche il super-admin, per leggere una chat condivisa, deve essere membro
  del progetto o proprietario della chat (non basta `can_access` del progetto
  che oggi ammette il super-admin). Se invece si vuole che il super-admin
  veda le chat condivise, va deciso esplicitamente.
- **D5 — Chat condivisa e file**: la cartella sessione della chat
  (`data/projects/<slug>/sessions/<id>/`) è condivisa tra i collaboratori:
  upload, file generati e file di lavoro sono visibili a chi può vedere la
  chat. Alla rimozione dell'accesso della chat (resa privata) i file non sono
  più raggiungibili tramite API, ma restano su disco per il proprietario.
  Confermare che va bene (alternativa: workspace per-turno separato, molto
  più complesso).

---

## 4. Permessi e sicurezza

### 4.1 Regola unica di accesso

Oggi l'ownership è sparsa (`owned_by`, `Conversation.user_id == user_id`,
`assert_conversation_access`, controlli in `chat_ui.py`, `chat_folders.py`,
`orchestration.py`, ...). La prima cosa da fare è un modulo unico, es.
`src/access/conversations.py` (o `src/conversations/access.py`), usato da
TUTTI gli endpoint e dal runtime:

```python
class ConversationRole(str, Enum):
    OWNER = "owner"
    PROJECT_MEMBER = "project_member"   # può leggere/scrivere se visibility=project
    PUBLIC = "public"                   # solo via link pubblico, sola lettura
```

`resolve_conversation_access(conversation, caller, *, require_feature=True)`
ritorna un oggetto con:

- `role`: `owner | project_member | public | None`;
- `can_read`, `can_send_turn`, `can_stop_turn`, `can_manage_chat`
  (titolo/profilo/metadata), `can_share` (visibilità + link),
  `can_delete`, `can_manage_messages` (fork/edit/delete/regenerate/rate?),
  `can_read_files`, `can_write_files`, `can_approve_tools`.

Regole di base:

- **owner**: `conversation.user_id == caller.chat_identity` (stessa regola di
  oggi, chiave `effective_user_id`; per API key vale il principal
  `apikey_<id>` come oggi).
- **project_member**: `conversation.project_id` esiste,
  `conversation.visibility == 'project'`, il chiamante è membro del progetto
  (owner/admin/member) **e** ha la chat feature `projects`. Il controllo
  progetto riusa `src.projects.service.can_access` ma, per D4, senza la
  scorciatoia super-admin: si richiede appartenenza reale.
- **public**: link attivo, non scaduto, non revocato, tenant coerente.
- In ogni caso `tenant_id` deve combaciare.
- Errori: sempre `404` (non rivelare esistenza) per chi non ha accesso, come
  oggi; `403` solo per azioni negate a chi può già leggere (es.
  `project_owner_only` / `conversation_owner_only`).

Da aggiornare sistematicamente (grep di `Conversation.user_id`,
`owned_by`, `assert_conversation_access`, `_assert_session_owner`):

- `src/api/chat_ui.py` (lista, dettaglio, messaggi, metadata, fork,
  branches, delete turn, timeline, rating, steps, delete conversazione,
  export, stream-status, active streams);
- `src/api/v1/conversations.py` (CRUD + messages);
- `src/api/v1/chat.py` (prepare, stream, stream/reconnect, stop, sync);
- `src/api/v1/files.py`, `src/api/session_uploads.py` (upload/download file
  di sessione);
- `src/api/v1/steps.py`, `src/api/v1/elicitation.py`;
- `src/api/chat_folders.py` (le cartelle restano personali: un altro membro
  non deve poter spostare/vedere la chat condivisa nella propria cartella;
  per le chat condivise altrui non si applicano le cartelle personali);
- `src/api/v1/projects.py` (lista chat: propria + condivise);
- `src/api/orchestration.py` (`_assert_session_owner` oggi blocca i
  collaboratori: serve una regola per initiator/owner del turno, vedi §4.3);
- `src/api/chat_ui.py` stream-active / stream-status (oggi filtra
  `Conversation.user_id == user_id`: una chat condivisa in esecuzione deve
  essere visibile anche agli altri membri);
- `src/api/main.py` (endpoint sessione e allegati);
- `src/runtime/side_thread_context.py`, `src/runtime/conversation_purge.py`
  (un collaboratore non deve poter creare side thread su chat non sue senza
  regola esplicita; la purge solo owner);
- `src/api/cron_user.py` e channel (Telegram/WhatsApp) restano personali:
  un job/channel non deve poter diventare una chat condivisa per errore;
  `visibility` si può cambiare solo via API chat-ui dal proprietario.
- `src/api/admin.py` / export: verificare che nessun endpoint admin/export
  esca dal perimetro.

La lista `GET /chat-ui/conversations` del chiamante continua a mostrare solo
le proprie chat (le condivise altrui compaiono nella sezione progetto), a meno
di aggiungere un parametro esplicito; non mischiare chat condivise nella
sidebar globale senza badge/contesto.

### 4.2 Matrice dei permessi proposta

| Azione | Owner | Project member (visibility=project) | Public link |
|---|---|---|---|
| Leggere messaggi / timeline / SSE | Sì | Sì | Sì (se link attivo) |
| Inviare un nuovo turno | Sì | Sì (se ha accesso al profilo agente; altrimenti 403) | No |
| Fermare un turno in corso | Sì | solo il proprio (`turn_user_id == caller`) | No |
| Approvare elicitation / piano | Sì / initiator | solo il proprio turno | No |
| Cambiare titolo, profilo, metadata chat | Sì | No (403 `conversation_owner_only`) | No |
| Cambiare visibilità progetto | Sì | No | No |
| Creare/revocare link pubblico | Sì | No | No |
| Eliminare chat / messaggi / fork / edit | Sì | No | No |
| Allegati/file della sessione | Sì | Sì (lettura/scrittura se può inviare) | No (di default) |
| Fissare, cartelle personali | Sì (proprie) | No sulle chat altrui (la chat resta condivisa, non entra nelle cartelle personali) | No |
| Presence | Sì | Sì | contatore anonimo |

### 4.3 Turni concorrenti, identità e sicurezza

- **Un solo turno attivo per conversazione**: oggi `chat_stream` chiama
  `_stop_background_run` e cancella qualunque run precedente. In una chat
  condivisa NON si deve uccidere il turno di un altro utente con un semplice
  POST. Nuova regola:
  - se non c'è un run attivo: parte il turno del chiamante, con
    `run.started_by_user_id` e `run.turn_id`;
  - se c'è un run dello stesso utente (es. nuova domanda nella stessa tab):
    comportamento attuale (stop e riparte) oppure 409 con UI che chiede
    conferma — meglio 409 `turn_in_progress` per non perdere lavoro;
  - se c'è un run di un altro: `409 turn_in_progress` con
    `{started_by: {display_name}, started_at}` e nessuna modifica al run;
  - `/v1/chat/stop` accetta `turn_id`/`conversation_id` e verifica
    `can_stop_turn` (initiator o owner); gli altri 403/404.
  - Il lock è in-process (`_background_runs` + lock per conversazione): il
    backend gira obbligatoriamente con `--workers 1`. Se in futuro si
    orizzontalizza, serve un lock distribuito (Redis) — documentarlo in
    `docs/`.
  - Recupero dopo riavvio: `redis_get_stream_active` e lo stato DB dicono se
    c'era un turno; la UI fa `resync` dello snapshot e mostra "turno
    interrotto" se non c'è più un run attivo.
- **Ogni turno gira con l'identità di chi scrive**:
  - `uid` del chiamante passato a `get_agent(...)`, `AgentPipeline`,
    `history_manager.upsert_message_content`; oggi è già così per i messaggi,
    va garantito che `profile_slug` della chat sia accessibile al chiamante
    (`enforce_auth_profile_access` + `profile_access`); se il profilo non è
    permesso al membro, il turno è rifiutato con un errore leggibile
    (`profile_not_allowed`).
  - MCP pool, credenziali, memoria personale, SQL QueryMemory, `ltm` usano
    l'identità del chiamante come oggi (chiave `(session, profile, user)` per
    l'agent cache). Va verificato con test dedicati che due utenti alternati
    sulla stessa chat non condividano credenziali MCP/cache agente.
  - La **cartella sessione** è invece condivisa per progetto (D5): chi apre la
    chat vede i file prodotti da chiunque nella chat; i tool MCP scrivono lì.
    Non montare mai `data/projects/<slug>/sessions/<altre_chat>/` (già così) né
    directory di altri utenti.
  - **Memoria**: in chat di progetto il project memory è già condiviso; la
    memoria personale resta del singolo turno. `project_for_turn` continua a
    controllare l'accesso al progetto a ogni turno; aggiungere il controllo
    `visibility` (se la chat diventa `private` mentre un collaboratore sta
    per inviare, il turno non parte).
- **Autore dei messaggi**:
  - nuova colonna `messages.author_user_id` (stessa chiave di
    `conversations.user_id`, quindi il principal chat; per API key
    `apikey_*`; per assistente = chi ha avviato il turno, così si sa "per
    chi" ha risposto). Backfill: messaggi `user` esistenti =
    `conversations.user_id`; gli altri null.
  - `GET /chat-ui/conversations/{id}/messages` aggiunge
    `author: {user_id, display_name, identifier}` risolto da `users` quando
    possibile; la UI mostra il nome/avatar nei messaggi user delle chat
    condivise. Il campo non deve trapelare email o ruoli.
- **Elicitation e piani**:
  - `elicitation_wait_registry` già lega la risposta a `(session, user_id)`:
    va mantenuto, con test che un altro membro non possa rispondere alla
    card di un turno altrui (la card resta visibile in sola lettura).
  - `src/api/orchestration.py` (`approve_plan`, `reject_plan`, task
    complete, session plans) oggi richiede `_assert_session_owner`: in una
    chat condivisa deve poter approvare/rifiutare solo l'initiator del turno
    (o l'owner della chat), non qualunque membro. Salvare l'initiator sul
    record del piano/turno o derivarlo dal run attivo; per i piani vecchi
    resta l'owner.
- **Presence**: stato effimero in-process (`conversation -> {connection_id:
  {user_id, display_name, tab_id, last_seen}}`), heartbeat via SSE ping;
  cleanup su disconnect e TTL; nessun dato persistito. Redis non necessario
  con `--workers 1`, ma il modulo va progettato per essere sostituibile con
  pub/sub Redis in futuro.

### 4.4 Cosa resta privato (side thread, subagent, canali)

- **Subagent**: il transcript figlio (`spawned_by_conversation_id`) contiene
  tool/ragionamenti; resta leggibile solo da chi ha avviato il turno (come
  oggi) e non viene esposto nel link pubblico. Gli altri membri vedono il
  messaggio padre con la card riassuntiva; cliccando il transcript
  ricevono 404/403. Da decidere se in futuro condividerlo.
- **Side thread** (`parent_conversation_id`): la conversazione figlia è
  dell'autore; in chat condivisa, nella prima PR il proprietario può
  continuare a crearle come oggi, i collaboratori no (oppure ogni
  collaboratore crea thread privati ma vede il messaggio padre condiviso:
  richiede `side_thread_context.py` che oggi richiede stesso `user_id` del
  parent; rimandato). Documentare il limite nella UI.
- **Canali** (Telegram/WhatsApp) e scheduling: restano chat personali;
  non sono condivisibili (nessuna UI per farlo, API rifiuta `visibility` su
  chat senza `project_id`).
- **Dati interni**: il link pubblico e gli eventuali endpoint pubblici
  filtrano `internal`, piani grezzi, `archived` e, nella prima versione,
  reasoning/tool steps? Da decidere: mostrare solo i messaggi UI-visible con
  timeline filtrata oppure includere timeline; proposta prudente: come la
  chat UI (messaggi + timeline) ma **senza** reasoning, steps grezzi,
  allegati, metadata interni, subagent, id utente/email. Nel dubbio si
  filtra.

---

## 5. Dati e migrazione

Nuova migrazione Alembic (una sola, revisione univoca rispetto ai branch
device; al merge riallineare `down_revision` all'head corrente — vedi §11):

### `conversations`

| Colonna | Tipo | Note |
|---|---|---|
| `visibility` | `String(16)` not null default `'private'` | valori `private` / `project`; `project` valido solo con `project_id IS NOT NULL` (validato in service/API) |
| `shared_at` | `DateTime(timezone=True)` nullable | quando è stata resa condivisa l'ultima volta (opzionale, audit/UI) |
| `shared_by_user_id` | `String(256)` nullable | identità chat che ha condiviso |
| `revision` | `Integer` not null default 0 | contatore monotono degli eventi di stato della chat (usato da SSE per `resync`, incrementato a ogni mutazione) |

Indice consigliato: `(project_id, visibility, updated_at)` per la lista
condivise; `project_id` esiste già come FK (verificare indice).

### `messages`

| Colonna | Tipo | Note |
|---|---|---|
| `author_user_id` | `String(256)` nullable | identità chat del mandante del turno; per `user` il mittente, per `assistant` chi ha chiesto. Backfill `user` = `conversations.user_id` (già fatto nelle migrazioni idempotenti del repo) |

Indice opzionale su `(conversation_id, author_user_id)` non necessario.

### `conversation_share_links` (nuova)

| Colonna | Tipo | Note |
|---|---|---|
| `id` | `String(64)` PK | id pubblico opaco (base64url 18-24 byte casuali) |
| `conversation_id` | `String(64)` FK `conversations.id` ON DELETE CASCADE, indexed | |
| `tenant_id` | `String(64)` not null | controllo tenant |
| `created_by_user_id` | `String(256)` not null | identità chat owner |
| `created_at` | `DateTime` not null | |
| `expires_at` | `DateTime` nullable | `NULL` = mai |
| `revoked_at` | `DateTime` nullable | revoca immediata; righe storiche per audit, oppure una sola attiva |
| `include_files` | `Boolean` not null default false | per il futuro; prima versione sempre false |
| `last_accessed_at` | `DateTime` nullable | opzionale/throttled, utile diagnostica |

Token: `<id>.<firma HMAC-SHA256(id)>` calcolata con segreto dedicato
(`AION_SHARE_LINK_SECRET`, fallback derivato da `AION_CHAT_AUTH_SECRET` con
domain separation; in dev warning se assente). Non si salva il token in DB né
nei log: il server verifica la firma in tempo costante, carica la riga per
`id` e controlla tenant/revoca/scadenza. Rotazione = nuova riga + revoca della
precedente. Al massimo una riga attiva per conversazione (la rotazione revoca
le altre nella stessa transazione).

### `projects`

| Colonna | Tipo | Note |
|---|---|---|
| `default_chat_visibility` | `String(16)` not null default `'private'` | `private` / `project`; solo owner/admin del progetto; vale per le nuove chat |

### Bootstrap / engine

- `src/data/models.py`: aggiornare i modelli; `src/data/bootstrap.py` deve
  aggiungere idempotentemente colonne/tabelle sui DB SQLite creati con
  `create_all` e non ancora migrati (seguire i patch esistenti).
- `src/runtime/conversation_purge.py`: cancellare `conversation_share_links`
  (cascade DB + esplicito se SQLite senza FK), rimuovere eventi/presence del
  bus, e non dimenticare la rimozione della chat da eventuali cache.
- `src/projects/service.py` / `delete_project`: verificare che la delete del
  progetto cancelli anche i link/eventi delle chat come già fa per le chat.

---

## 6. Realtime: un solo posto dove nascono gli eventi

La parte difficile è tenere allineate più tab/utenti sullo stesso stato,
senza rompere l'attuale streaming SSE del turno (`/v1/chat/stream`) che
chat-ui usa in modo molto accoppiato (`ChatWorkspace`, `stream-recovery`,
`active-marker`, ecc.).

### 6.1 Event bus per conversazione

Nuovo modulo `src/runtime/conversation_events.py`:

- `ConversationEventHub` in-process (coerente con `--workers 1`):
  - `subscribe(conversation_id, after_revision: int | None)` → coda asyncio;
  - `publish(conversation_id, type, payload, *, actor, revision=None,
    ephemeral=False)`:
    - incrementa/usa `conversations.revision` per gli eventi persistenti;
    - tiene un **ring buffer** per conversazione (es. ultime 500-1000
      eventi, con revisione) per replay breve ai client riconnessi;
    - notifica tutti i subscriber attivi;
  - niente Redis obbligatorio: ring buffer + revisione DB; se in futuro
    servono più worker, il modulo potrà pubblicare su Redis pub/sub senza
    cambiare i chiamanti.
- `chunk`/token del turno sono **effimeri**: non vanno nel DB, vivono nel
  buffer del run attivo (`BackgroundChatRun.history` già esiste) e sono
  trasmessi a chi è collegato. Chi si collega a metà turno riceve:
  1. `turn_started` con gli id (`user_message_id`, `assistant_message_id`,
     `turn_id`, `actor`);
  2. la **fotografia** del run attivo (replay dei chunk già accumulati o
     contenuto parziale persistito da `TurnPersistence.flush_assistant_stream_content`);
  3. i chunk successivi live.
- Per i cambiamenti di stato (titolo, visibilità, messaggi eliminati/fork,
  rating, ecc.) si incrementa `conversations.revision` nella stessa
  transazione DB e si pubblica l'evento dopo il commit con `revision`.
- `after_revision` assente o fuori dal ring buffer → evento `resync`:
  il client rifà `GET snapshot` (messaggi + conversazione) e riapre/continua
  la SSE con la revisione dello snapshot. Questo evita di dipendere
  dalla persistenza di ogni evento e rende robusti reload/race/restart.

### 6.2 Endpoint SSE

- **Autenticato**: `GET /v1/conversations/{id}/events` (e alias
  `/chat-ui/conversations/{id}/events` se serve per il client attuale), auth
  `chat_user_id_scope(Scope.CONVERSATIONS_READ)` o `require_chat_auth`; query
  `after=<revision>`; verifica accesso all'apertura e **ricontrolla** accesso
  periodico/evento (membership/visibilità) chiudendo lo stream se perso.
  Parametri/header SSE: `Cache-Control: no-cache`, `X-Accel-Buffering: no`,
  `ping=15`, compatibile con Caddy (`flush_interval -1` già configurato).
- **Pubblico**: `GET /v1/public/shares/{token}/events` senza auth; verifica
  link attivo a ogni evento/heartbeat; chiude se revocato/scaduto; solo
  eventi pubblici filtrati (niente presence con nomi, niente internal/
  reasoning/file).
- **Streaming del turno**: `/v1/chat/stream` resta compatibile per il
  chiamante (stessa forma SSE e stessi chunk), ma il run pubblica i chunk
  anche sul bus così gli altri spettatori li ricevono. Chi inizia il turno
  può usare o il proprio stream oppure la SSE conversazione, con dedup per
  `assistant_message_id`/`message_id`.
- Eventi tipizzati (envelope uniforme):
  - `hello` / `resync` `{revision, active_turn?}`;
  - `turn_started` `{turn_id, user_message_id, assistant_message_id, actor,
    profile_slug, started_at}`;
  - `chunk` `{turn_id, assistant_message_id, chunk}` (stessi chunk del
    reducer di `/chat/stream`);
  - `turn_finished` / `turn_error` / `turn_stopped` `{turn_id, ...}`;
  - `message_created` / `message_updated` / `message_deleted` / `message_rated`;
  - `conversation_updated` `{title, profile_slug, visibility, metadata,
    updated_at, revision}`;
  - `conversation_shared` / `conversation_unshared` / `share_link_changed`;
  - `presence` `{participants: [{display_name, user_id?}], anonymous_count?}`;
  - `access_revoked`;
  - `fork_created` / `branch_updated` / `side_thread_*` (se previsti).

### 6.3 Concorrenza e riconnessione

- `BackgroundChatRun` aggiunge `turn_id`, `started_by_user_id`,
  `started_by_display_name`, `conversation_revision`; `_background_runs`
  resta la fonte del run attivo (single worker).
- `_stop_background_run` chiamato solo dal cambio legittimo (stop autorizzato
  o nuova richiesta dello stesso utente con conferma esplicita).
- `chat_stream_reconnect` verifica accesso con `resolve_conversation_access`
  (non solo owner) e restituisce lo snapshot del run attivo a chi può
  leggere.
- `stream-status` / `stream-active`: accessibili a chi può leggere la chat;
  includere `started_by` così la UI mostra "Marco sta rispondendo".
- Test di race: due POST simultanei sullo stesso turno → uno vince, l'altro
  409; apertura SSE durante turno; cancellazione durante SSE; cambio
  visibilità durante SSE → chiusura immediata.

---

## 7. API

### Visibilità e project settings

- `GET /chat-ui/conversations/{id}` (e `/v1/conversations/{id}`): aggiungere
  `visibility`, `is_owner`, `can_*` (capability per il chiamante),
  `owner: {user_id, display_name}` (per UI), `project`, `author` messaggi.
- `PATCH /chat-ui/conversations/{id}/visibility` (o `PATCH .../metadata`
  con campo dedicato, meglio endpoint esplicito):
  body `{visibility: "private" | "project"}`; solo owner; chat con
  `project_id`; valida feature `projects` e accesso al progetto; incrementa
  revision, pubblica evento, chiude SSE degli altri se `private`.
  Errori: `404` non membro/inesistente; `403 conversation_owner_only`;
  `422 invalid_visibility`; `409 not_a_project_chat` se `project` su chat
  classica.
- `PATCH /v1/projects/{slug}` (già esiste per name/description) accetta
  `default_chat_visibility`; oppure `PUT /v1/projects/{slug}/settings`.
  Solo owner/admin (`can_manage`), valida valori; restituito in
  `project_out` (`default_chat_visibility`).
- `POST /v1/projects/{slug}/conversations`: alla creazione imposta
  `visibility = project.default_chat_visibility` (server-side); il body
  può opzionalmente portare `visibility`? Meglio no: il default vale sempre,
  poi il proprietario cambia con l'endpoint dedicato.
- `GET /v1/projects/{slug}/conversations`: oggi restituisce solo le proprie
  (`Conversation.user_id == uid`). Aggiungere:
  - default attuale = proprie (retrocompatibile), campo `visibility`,
    `owner`, `is_owner` in risposta;
  - `?scope=shared` (o `include_shared=1`) = tutte le chat del progetto con
    `visibility='project'` visibili a tutti i membri; oppure un endpoint
    nuovo `GET /v1/projects/{slug}/shared-conversations` per tenere separate
    le query e non rompere i client. Proposta: nuovo endpoint + `scope`
    supportato, documentato.
  - L'owner che modifica la visibilità aggiorna la lista; eventi/refresh
    della sidebar.

### Link pubblico

- `GET /chat-ui/conversations/{id}/share-link` → stato per l'owner:
  `{active: bool, url?: string, expires_at?: string | null,
  created_at?: string}`. Strategia token firmato: l'URL si può ricalcolare
  dall'id, quindi si può mostrare al proprietario senza salvare segreti.
- `POST /chat-ui/conversations/{id}/share-link` body
  `{expires_in_days?: int | null}` (0/assente = mai; max es. 365) →
  crea/ruota link, ritorna `{url, expires_at}`; solo owner.
- `DELETE /chat-ui/conversations/{id}/share-link` → revoca immediata; solo
  owner; pubblica evento/chiude SSE pubbliche.
- Pubblici (senza bearer; montati sotto `/v1/public/shares` o `/public/shares`
  fuori dal router auth):
  - `GET /v1/public/shares/{token}` → `{conversation: {id?, title,
    updated_at, project?}, messages: [...sanitized], revision,
    active_turn?}`; niente id utente/email/metadata interni;
  - `GET /v1/public/shares/{token}/events` (SSE, live);
  - rate limit per IP+token (riusare meccanismo esistente, es.
    `src/api/v1/` rate limiter/Redis fallback), `no-store`, `noindex`.
- Token nel path della pagina chat-ui `/share/<token>`: la pagina non è
  dietro login (verificare `chat-ui/app/(shell)` vs route pubblica e
  `middleware`/layout auth); il Next.js non deve loggare l'URL con token
  nei log di accesso.

### Altro

- `POST /v1/chat/stream` / `prepare` / `stop`: aggiungere `turn_id` opzionale
  in risposta/body e controlli §4.3; `profile` access check per il chiamante.
- File sessione: endpoints download/upload/file list usano il nuovo access
  helper; per pubblico nessun accesso ai file.
- Export PDF (`src/chat_export/`): accessibile a chi può leggere la chat?
  proposta: solo owner (azione pesante, include file); pubblica esclusa.
- Non esporre il token o link in audit log: registrare solo `conversation_id`,
  `share_id`, esito.

---

## 8. chat-ui

### Stato e hook

- Nuovo hook `chat-ui/lib/collab/use-conversation-events.ts`: apre la SSE
  (`fetch` + `iterateSseJson`, già disponibile; niente `EventSource` nativo
  perché serve il token negli header, oppure `?access_token=` come già
  gestito da `require_chat_auth`), gestisce reconnect con backoff + `after`,
  `Last-Event-ID`, `resync`, cleanup su unmount, chiusura su `access_revoked`.
- Integrazione in `ChatWorkspace.tsx`:
  - alla apertura: snapshot REST (già presente) + subscribe SSE con
    `after = revision` dello snapshot;
  - eventi di turno remoto: applicare i chunk con lo stesso reducer di
    `/chat/stream` (`lib/sse/reducer`), mostrare il turno come "in arrivo"
    con autore, aggiornare/rimuovere al `turn_finished`/`resync`;
  - eventi di mutazione: `message_*`, `conversation_updated` aggiornano
    `messages`, `conversationTitle`, profilo, visibilità; `resync` → rifetch
    history + metadata;
  - dedup: mai due messaggi con lo stesso `id` (usare `mergeChatHistory` o
    mappa per id); i propri eventi locali ottimistici vengono riconciliati
    con `user_message_id`/`assistant_message_id` del turno.
  - presenza: mostrare avatar/contatore; heartbeat/ping SSE; cleanup.
  - composer: `can_send`, `remote_turn_active`, `started_by`; se arriva 409
    mostrare banner con chi sta scrivendo e aggiornare stato.
- Evitare di gonfiare ancora `ChatWorkspace.tsx` (già ~288 KB): estrarre
  hook/componenti in `chat-ui/lib/collab/` e `components/collab/`:
  `ShareDialog`, `VisibilityChip`, `PresenceAvatars`, `SharedChatBadge`.
- `ThreadSidebar` / `use-sidebar-projects.ts` / `ProjectChatTree.tsx` /
  `ProjectWorkspace.tsx`:
  - voce/sezione "Chat condivise" nel progetto, caricata tramite nuovo
    endpoint; aggiornamento quando arrivano eventi o al focus/refresh;
  - badge "condivisa" sulle chat proprie condivise; il proprietario vede il
    nome dell'autore se chat altrui;
  - apertura della chat condivisa altrui: URL `/c/<id>` funziona già, ma
    `ChatWorkspace` non deve usare `localStorage`/userId come owner per
    abilitare azioni (usare capability dal backend).
- `ProjectSettingsDialog.tsx`: select `default_chat_visibility` con
  descrizione e salvataggio via `PATCH /v1/projects/{slug}`.
- `ShareDialog`: sezione visibilità progetto (solo chat progetto) + link
  pubblico (crea/copia/ruota/revoca/scadenza, avvisi). Chiama API, mostra
  errori; copia link con clipboard.
- Pagina pubblica `chat-ui/app/share/[token]/page.tsx` (route fuori dalla
  shell protetta): layout minimale, tema/branding, rendering messaggi
  read-only riusando il renderer della chat (senza composer/sidebar), live via
  SSE, stati errore. `robots: noindex`, no login redirect.
- Messaggi: `ChatHistoryMessage`/`ChatMessage` aggiungono `author?`;
  rendering nome/avatar solo in chat condivise (o sempre se autore diverso
  dall'owner). `export`/`fork`/`delete` nascosti se non `can_*`.
- i18n: nuove stringhe in `chat-ui/lib/i18n` (seguire le chiavi esistenti,
  italiano/inglese se già previste).

---

## 9. Limiti, privacy, pulizia

- **Rate limit / abuso link pubblico**: limite per IP e per token su GET/SSE;
  token casuale non enumerabile; dimensione risposte pubblica filtrata;
  niente endpoint di scrittura pubblici.
- **Cache**: `Cache-Control: no-store` su tutte le API share; la pagina
  pubblica non deve essere indicizzata né finire in cache CDN; Caddy non
  cache già le API dinamiche, verificare.
- **Log**: mai loggare token/url completo; loggare `share_id` abbreviato,
  esito, conversazione; audit chain per creazione/revoca/rotazione link e
  cambio visibilità (eventi `conversation.visibility.change`,
  `conversation.share_link.create/revoke`, senza segreti).
- **Revoca**: membro rimosso / feature `projects` revocata / chat resa
  privata / link revocato → tutte le SSE aperte vengono chiuse entro il
  prossimo controllo (al più un heartbeat, 15 s; per le mutazioni più
  frequenti si può notificare subito il bus). Il POST turno successivo
  risponde 404/403.
- **Purge**: `conversation_purge` rimuove link, eventi in memoria, presence;
  progetto eliminato → chat e link eliminati come oggi.
- **Limiti configurabili**: eventualmente env `AION_SHARED_CHAT_*` (es. TTL
  default link, rate limit), documentati in `.env.example` e docs.

---

## 10. Test

- **Access matrix unit/integration** (pytest, `src/test/`):
  - chat privata: owner Sì, altro membro progetto No 404;
  - chat `project`: owner Sì, membro Sì, non membro No 404,
    membro rimosso No 404 immediato, feature `projects` revocata No;
  - super-admin non membro No (D4);
  - visibilità non valida / chat non di progetto → 422/409;
  - default progetto applicato alla creazione e non retroattivo;
  - link pubblico: creazione, lettura anonima, scadenza, revoca, rotazione,
    token manomesso, tenant diverso, filtro contenuti interni/subagent/
    allegati;
  - API key scope `conversations:*` / `chat`: stessa matrice;
  - `GET /v1/projects/{slug}/conversations` vs shared endpoint.
- **Turni e sicurezza**:
  - due utenti alternati nella stessa chat: `messages.author_user_id`
    corretto, memoria personale/SQL QueryMemory/credenziali separate,
    project memory condivisa;
  - profile non permesso al membro → 403 leggibile;
  - concorrenza: secondo POST durante run attivo → 409, run intatto;
    stop da initiator/owner Sì, da altro membro No;
  - elicitation: solo initiator risolve; piano: solo initiator/owner approva;
  - upload/file di sessione: accesso condiviso consentito, dopo unshare No.
- **Realtime**:
  - due client SSE (owner + membro) sulla stessa chat: turno inviato da uno
    arriva all'altro con `turn_started`, chunk, `message_*`, `turn_finished`;
  - join a metà turno riceve snapshot/replay e poi i chunk;
  - reconnect con `after` → replay dal ring; revision vecchia/assente →
    `resync`;
  - cambio visibilità a private / revoca link chiude SSE;
  - presence: join/leave, cleanup al disconnect;
  - nessun evento su chat non autorizzata (404 e nessuna coda).
- **Migrazione**:
  - upgrade da DB con chat/messaggi esistenti: colonne aggiunte, backfill
    `author_user_id`, default `private`; migrazione idempotente come da
    convenzione repo; downgrade testato dove possibile.
- **Frontend**: typecheck/build chat-ui (`pnpm --dir chat-ui build`/lint),
  test di reducer per eventi remoti se esistono test frontend; verifica
  manuale con due browser/profili (login diversi) e pagina pubblica in
  incognito.
- **Regressioni**: test esistenti su ownership/chat-ui/projects/telegram/
  whatsapp devono passare invariati per le chat private.

---

## 11. Fasi e commit

Approccio incrementale, ogni fase rilasciabile e testata (PR unica o stacked
PR da decidere):

1. **Fondamenta e accesso** (nessun cambio UX):
   - modulo `src/access/conversations.py` + sostituzione di tutti i controlli
     sparsi, test matrice (comportamento identico per chat private + regole
     `project` pronte ma non ancora esposte);
   - colonne `visibility`/`author_user_id`/`revision`, tabella
     `conversation_share_links`, `projects.default_chat_visibility`,
     bootstrap/purge;
   - event bus `conversation_events.py` + test isolati.
2. **Condivisione nel progetto**:
   - API visibilità/default/lista condivise;
   - UI chip, ShareDialog (parte progetto), ProjectSettingsDialog, sezione
     "Chat condivise" nella pagina progetto e sidebar.
3. **Collaborazione realtime**:
   - SSE conversazione, broadcast chunk, lock turni, autore messaggi,
     presence, capability in risposta;
   - integrazione ChatWorkspace (turni remoti, sync stato, composer/presence)
     + UI autore;
   - chiusura SSE su revoca/rimozione.
4. **Link pubblico**:
   - API create/read/revoke/rotate, token HMAC, rate limit, audit;
   - pagina `/share/[token]`, SSE pubblica filtrata, test sicurezza/filtri.
5. **Rifiniture**:
   - docs (`docs/clients/chat-sharing.md`, aggiornare
     `docs/clients/projects.md`, `docs/clients/chat-folders.md` se cambia la
     UI, `docs/security/session-isolation.md` per workspace condiviso,
     `.env.example`), i18n, export/purge, test end-to-end, screenshot.

---

## 12. File toccati / punti di attenzione

Backend principali:

- `src/access/conversations.py` (nuovo, unico punto permessi);
- `src/runtime/conversation_events.py` (nuovo, bus + presence);
- `src/runtime/presence.py` (nuovo, se separato);
- `src/data/models.py`, migrazione `migrations/versions/<rev>_chat_sharing.py`,
  `src/data/bootstrap.py`;
- `src/projects/service.py` (`delete_project`, membership removal → eventi
  revoca), `src/projects/settings.py` o models;
- `src/api/chat_ui.py`, `src/api/v1/conversations.py`, `src/api/v1/chat.py`,
  `src/api/v1/projects.py`, `src/api/v1/files.py`,
  `src/api/session_uploads.py`, `src/api/v1/steps.py`,
  `src/api/v1/elicitation.py`, `src/api/orchestration.py`,
  `src/api/chat_folders.py`, `src/api/main.py`;
- `src/api/v1/public_shares.py` (nuovo) o `src/api/public_shares.py`;
- `src/api/chat_ui.py`/`src/api/chat_folders.py`/`src/chat_export/` per
  capability;
- `src/agent_pipeline.py` (publish chunk/turn lifecycle, autore, revision),
  `src/data/history_bridge.py` (author_user_id, revision),
  `src/runtime/turn/*`, `src/runtime/conversation_purge.py`;
- `src/main.py` (`get_agent` cache key già per user; verificare),
  `src/projects/workspace.py` (`project_for_turn` + visibilità);
- `src/runtime/elicitation_wait_registry.py` / `src/runtime/plan_wait_registry.py`
  (initiator nei record, se necessario).

Frontend principali:

- `chat-ui/lib/collab/*` (nuovi hook: `use-conversation-events`,
  `use-conversation-access`, tipi eventi);
- `chat-ui/components/collab/ShareDialog.tsx`, `VisibilityChip.tsx`,
  `PresenceAvatars.tsx`;
- `chat-ui/components/chat/ChatWorkspace.tsx` (integrazione minima, il
  grosso negli hook);
- `chat-ui/components/projects/ProjectWorkspace.tsx`,
  `ProjectChatTree.tsx`, `ProjectSettingsDialog.tsx`,
  `components/projects/ProjectSidePanel.tsx`, nuovi `SharedChatsSection`;
- `chat-ui/components/layout/ThreadSidebar.tsx`, `ThreadSidebar.tsx` rows;
- `chat-ui/lib/shell/use-sidebar-projects.ts`,
  `lib/shell/use-conversation-threads.ts`;
- `chat-ui/lib/api/aion.ts`, `lib/api/projects.ts` (nuovi tipi/API);
- `chat-ui/app/share/[token]/page.tsx` (+ eventuale layout pubblico no-auth);
- `chat-ui/lib/i18n/*`, docs.

### Coordinamento con il lavoro device (nessun conflitto)

- Il lavoro avviene solo nel worktree separato
  `../AION_Agent-chat-sharing` sul branch `feat/chat-sharing-realtime`,
  creato da `main` (`9edec8a3`): il worktree principale e i file
  `PLAN_device_*.md` non vengono toccati.
- I file caldi di questo lavoro (`models.py`, `bootstrap.py`,
  `conversation_purge.py`, `projects`, `chat-ui`) sono in gran parte
  disjoint dai branch device; prima di aprire la PR fare rebase su `main` e
  controllare eventuali conflitti in `src/data/models.py`,
  `src/api/main.py`, `migrations/versions`.
- La migrazione nuova deve avere una revisione univoca (non usare `j4f`,
  `f0b`, `g1c`, `k5a` dei branch device); al merge bisogna verificare un solo
  Alembic head e riallineare `down_revision` all'head della linea device se
  fosse già mergiata.
- File condivisi da evitare di duplicare: `src/runtime/redis_client.py` non
  serve modificarlo (event bus in-process); se un branch device tocca
  `agent_pipeline.py`/`main.py`, fare merge frequente da `main` nel branch
  feature (non viceversa) per minimizzare i conflitti.
