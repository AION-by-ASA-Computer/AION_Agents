# Piano: gruppi, permessi, profili privati, MCP di self‑management, RBAC admin

Stato: **proposta** (2026‑11‑23). Si implementa una fase alla volta; ogni fase
lascia il sistema funzionante e retro‑compatibile, e prepara i ganci per la
successiva.

---

## 1. Stato attuale (sintesi dell'analisi del codice)

| Area | Oggi | Riferimenti |
|---|---|---|
| Ruoli | `users.roles` JSON libero; l'unico ruolo controllato è `admin`. Ruoli **congelati nel token** al login | `src/api/auth_login.py` (`issue_chat_token`, `require_admin_role` L851), `src/data/user_password.py` |
| Accesso profili | Allowlist per utente in `user_profile_access`; lista vuota = tutti; fallback `aion_std` → `allowed[0]`. Admin limitati come tutti | `src/api/profile_access.py`; logica **duplicata** in `src/main.py:1207-1225` e `get_allowed_profiles_for_user` (`src/main.py:624`) |
| Enforcement profili | chat v1, conversations, legacy `/chat`, a2a, cron (API + tool), telegram, whatsapp, agent factory | vedi `grep enforce_profile_access` |
| Profili | Solo YAML (`config/profiles` + overlay `AION_PROFILES_WRITE_DIR`), nessun owner/visibilità; CRUD solo `/admin/profiles` | `src/agent_profile.py`, `src/runtime/profile_schema.py` |
| Skills | Solo filesystem (`config_std/skills`, `config/skills`, `data/skills/generated`), singleton globale; `skill_view` limitato alle skill del profilo | `src/skill_registry.py`, `src/runtime/skill_profile_gate.py` |
| MCP | Registry YAML + `mcp_server_configs` (globale, flag `is_enabled_for_users`), preferenze e credenziali per utente | `src/mcp_manager.py`, `src/api/v1/mcp_integrations.py` |
| Gap MCP | Il filtro preferenze utente vale solo per i server *residenti*; il path *deferred* (`_mcp_group_tools`) non controlla `skip_slugs`/`is_enabled_for_users`; preferenze non nella cache key | `src/main.py:1070-1101`, `src/runtime/tool_exposure.py:738-765` |
| Agent cache | Chiave = session, profile slug, `profile_sig` (mcp+skills+gruppi nativi+hash registry), user, tenant, … | `src/main.py:1290-1294` |
| Admin UI | Gate binario `roles.includes("admin")`; nav in `admin-ui/lib/admin-nav.ts` con `id` stabili per sezione; nessun gating per sezione | `admin-ui/components/auth/AdminAuthGate.tsx` |
| Chat UI | Nessun contesto utente/ruoli centrale (`/auth/me` letto in `ThreadSidebar`); nessuna creazione profili | `chat-ui/components/layout/ThreadSidebar.tsx` |
| Audit | `record_admin_action` esiste ma non copre CRUD profili/skill/MCP né modifiche ruoli/accessi | `src/data/audit.py` |
| Tenant | Colonna `tenant_id` diffusa, risolta da env `AION_DEFAULT_TENANT_ID` | — |
| Tool “agente su sé stesso” già esistenti | `cron_tools` in‑process (CRUD job con check profilo e limite per utente) | `src/runtime/cron_tools.py` |
| Migrazioni | Alembic, head attuale `i7f8l9d037` | `migrations/versions/` |

**Problemi strutturali da risolvere prima di tutto:** logica di accesso
duplicata in 3 punti, `user_id` incoerente (identifier vs row id) tra le tabelle,
ruoli congelati nel token, gap di filtro sul path MCP deferred.

---

## 2. Principi di design (validi per tutte le fasi)

1. **Un solo punto di decisione**: un modulo `src/access/` con un oggetto
   `Principal` (utente + gruppi + permessi effettivi) e funzioni
   `can(principal, action, resource_type, resource_id)` /
   `allowed(principal, resource_type, action)`. Nessun endpoint, tool o canale
   interroga direttamente le tabelle di accesso.
2. **Solo allow, unione**: i permessi effettivi = unione dei grant diretti
   dell'utente e dei grant dei suoi gruppi. Niente regole *deny* nella v1
   (semplici da ragionare, nessun conflitto di precedenza). Il modello dati
   lascia spazio a un campo `effect` futuro.
3. **“Nessuna regola = nessun limite”, per tipo di risorsa** (decisione D0,
   rivista il 2026‑11‑23: niente gruppo `default`). Per ogni tipo (`profile`,
   `skill`, …) un soggetto (l'utente o uno dei suoi gruppi) può **avere una
   regola** (lista di id, `*` = tutti, lista vuota = nessuno) oppure **non
   averla**. Se nessun soggetto dell'utente ha una regola per quel tipo,
   l'utente non ha limiti su quel tipo (come oggi). Altrimenti può usare
   l'unione delle liste dei soggetti che hanno una regola; quelli senza regola
   non contano. Esempio: gruppo A “profili X, Y” + gruppo B senza regola sui
   profili → X, Y. Nessun utente nascosto in un gruppo di sistema, nessuna
   auto‑iscrizione.
4. **Permessi letti dal DB, non dal token**: il token resta identità; i permessi
   si risolvono per richiesta con cache in‑process breve (TTL ~30s) invalidata
   esplicitamente a ogni modifica di grant/gruppi/ruoli. Così revoche e nuovi
   permessi valgono subito, senza re‑login.
5. **Le API REST sono l'unica porta d'ingresso**: validazione, ownership e
   permessi stanno negli endpoint (che usano `can()`). Admin UI, chat-ui e MCP
   di self‑management (Fase 4) passano tutti dalle stesse API → nessuna logica
   duplicata e nessun bypass possibile via agente.
6. **Tutto per tenant**, FK a `users.id` (row id) sulle nuove tabelle, audit su
   ogni modifica di permessi.
7. **Invalidazione agent cache**: ogni modifica che cambia ciò che un utente può
   usare invalida le entry di `_AGENT_CACHE` di quell'utente (o di tutti i membri
   del gruppo).

---

## 3. Modello dati target

```mermaid
erDiagram
    users ||--o{ user_group_members : "membro di"
    user_groups ||--o{ user_group_members : contiene
    users ||--o{ access_grants : "subject=user"
    user_groups ||--o{ access_grants : "subject=group"
    users ||--o{ user_profiles : "owner"

    user_groups {
        string id PK
        string tenant_id
        string slug "unico per tenant"
        string name
        text description
        datetime created_at
        string created_by
    }
    user_group_members {
        string group_id FK
        string user_id FK "users.id"
        datetime added_at
        string added_by
    }
    access_grants {
        string id PK
        string tenant_id
        string subject_type "user | group"
        string subject_id
        string resource_type "profile | skill | mcp_server | native_tool_group | capability | admin_section"
        string resource_id "slug, sezione o *"
        string action "use | read | write"
        datetime created_at
        string created_by
    }
    user_profiles {
        string id PK
        string tenant_id
        string owner_user_id FK
        string slug "usr_<shortid>_<nome>"
        string name
        text description
        text instructions
        json skills
        json mcp_servers
        json native_tool_groups
        string visibility "private (futuro: group/tenant)"
        datetime updated_at
    }
```

Unico vincolo: `UNIQUE(tenant_id, subject_type, subject_id, resource_type, resource_id, action)`.

Una regola “nessuno” (lista vuota) si salva come una riga con
`resource_id = "!none"`: così “ha una regola che non concede niente” resta
distinguibile da “non ha una regola”.

### Catalogo dei permessi (`resource_type` × `action`)

| resource_type | resource_id | action | Significato | Fase |
|---|---|---|---|---|
| `profile` | slug o `*` | `use` | può chattare/schedulare con il profilo | 1 |
| `skill` | nome o `*` | `use` | può usare la skill nei **propri** profili | 2 |
| `mcp_server` | slug o `*` | `use` | può usare l'MCP nei propri profili / attivarlo in Integrazioni | 2 |
| `native_tool_group` | nome o `*` | `use` | idem per i gruppi di tool nativi (web_research, …) | 2 |
| `capability` | es. `private_profiles.create`, `self_mgmt.use`, `cron.create`, `api_keys.create` | `use` | azioni utente finale | 3‑4 (estendibile) |
| `admin_section` | id di `ADMIN_NAV` (`profiles`, `skills`, `hub`, `users`, `settings.smtp`, …) o `*` | `read` / `write` | accesso al pannello admin | 5 |

Il ruolo `admin` in `users.roles` resta come **super‑admin** per il pannello:
ha sempre tutti i permessi `admin_section` (non revocabili tramite grant), così
non si perde mai l'accesso. **Per l'uso** (profili, skill, MCP, capability)
l'admin segue invece le stesse regole degli altri utenti, come oggi: senza
regole non ha limiti, ma se l'admin si imposta delle restrizioni (o entra in un
gruppo che le ha) queste valgono anche per lui (decisione D1).

---

## 4. Fasi

### Fase 0 — Fondamenta (nessuna feature visibile) — ✅ implementata

Obiettivo: un unico punto di decisione e i gap chiusi, senza cambiare
comportamento.

- `src/access/principal.py`: `Principal` (user row id, identifier, tenant,
  account_type, `is_superadmin`, gruppi, grant effettivi) + `load_principal()`
  con cache TTL e `invalidate_principal(user_id | group_id)`.
- `src/access/policy.py`: `can()`, `allowed_set()`, `effective_profiles()`.
  In Fase 0 è un adapter sopra `user_profile_access` (stessa semantica di oggi).
- Rifattorizzare i 3 duplicati (`profile_access.py`, `src/main.py:624`,
  `src/main.py:1207`) e tutti i call site (chat, cron, canali, a2a) per passare
  dal modulo unico.
- `require_permission(resource_type, action, resource_id=None)` FastAPI
  dependency; `require_admin_role` diventa `require_permission("admin_section", "*")`
  implementato come “è super‑admin” (identico a oggi).
- Ruoli letti dal DB in `require_chat_auth` (il token resta identità) →
  prerequisito per permessi che cambiano senza re‑login.
- Chiudere il gap MCP: filtro coerente su path residente **e** deferred
  (`_mcp_group_tools`), includere preferenze/permessi nel `profile_sig` della
  cache key. ⚠️ verificare con test che non cambi il comportamento dei profili
  admin (regola “il profilo vince”, vedi Fase 2).
- Normalizzare `user_id` nelle nuove API (sempre row id) con helper unico.
- `GET /auth/me` restituisce già `permissions` (in Fase 0: `["*"]` per admin,
  vuoto per gli altri) e `groups` → i frontend si preparano.
- chat-ui: `CurrentUserProvider` (contesto con `/auth/me`) al posto della fetch
  locale in `ThreadSidebar`; admin-ui: idem nel gate.
- Audit su modifiche ruoli/accessi profilo già esistenti.
- **Test**: matrice di regressione su `enforce_profile_access` (utente senza
  righe, con righe, fallback `aion_std`, service account, API key).

### Fase 1 — Gruppi utenti + migrazione accessi profilo — ✅ implementata

- Migrazione Alembic: `user_groups`, `user_group_members`, `access_grants`.
- **Nessun gruppo di sistema**: un utente nuovo non è in nessun gruppo e non ha
  regole, quindi non ha limiti (principio 3). Non serve toccare i punti di
  creazione utente.
- **Migrazione dati**: ogni riga di `user_profile_access` diventa una regola
  diretta dell'utente `profile:<slug>:use`. Nient'altro: chi oggi non ha righe
  resta senza regole. Fino al drop della tabella legacy, il `Principal` legge
  anche `user_profile_access` (come regole dirette), così anche un DB su cui la
  migrazione dati non è girata (`alembic stamp head` su DB legacy) resta
  corretto. Le scritture vanno solo su `access_grants` e puliscono le righe
  legacy dell'utente.
- **Come si restringe un utente**: lo si mette in un gruppo con una regola (es.
  “Commerciali” con i profili X e Y) o gli si dà una regola diretta.
- Policy: per tipo di risorsa, unione delle liste dei soggetti che hanno una
  regola; il fallback `aion_std → primo consentito` resta (ordine: regole
  dirette, poi gruppi). Nessun bypass per gli admin sull'uso (D1).
- API admin: `GET/POST/PATCH/DELETE /admin/groups`, `PUT /admin/groups/{id}/members`,
  `GET/PUT /admin/groups/{id}/grants`, `GET/PUT /admin/users/{id}/grants`
  (sostituisce `/admin/users/{id}/profiles`, che resta come shim compatibile),
  `GET /admin/users/{id}/effective-access` (mostra *da dove* arriva ogni permesso).
- Admin UI: tab **Gruppi** nella pagina Utenti, accanto ad Account e Accesso
  (lista, membri, regole); nella pagina
  Utenti colonna gruppi + dialog “Accessi” con vista effettiva (diretti vs
  ereditati). `ProfilesDialog` generalizzato in `GrantsDialog` riusabile per le
  fasi 2 e 5.
- Service account: possono stare nei gruppi (stessa logica).
- Invalidazione `Principal` + agent cache su modifica gruppi/membri/grant.
- Docs: `docs/security/groups-and-permissions.md`.

### Fase 2 — Permessi su skill, MCP e gruppi di tool nativi — ✅ implementata

**Regola di prodotto:** i permessi su skill/MCP **non** filtrano i profili
creati dall'admin. Se un utente può usare il profilo X, X funziona per intero
anche se contiene skill/MCP che l'utente non ha a livello individuale.
I permessi skill/MCP governano solo ciò che l'utente può **comporre o
attivare da sé**.

- Policy: `allowed_skills(principal)`, `allowed_mcp_servers(principal)`,
  `allowed_native_tool_groups(principal)` (wildcard + glob coerenti con
  `AgentProfile.resolved_skills`).
- Dove si applicano:
  - Integrazioni (chat‑ui `/integrations`, `/v1/integrations`): l'utente vede e
    configura gli MCP consentiti **più** quelli richiesti dai profili che può
    usare (altrimenti non potrebbe inserire le credenziali di un MCP di un
    profilo assegnato).
  - Editor dei profili privati (Fase 3) e tool di self‑management (Fase 4).
  - Picker in chat‑ui di skill/MCP (Fase 3).
- `skill_profile_gate` resta com'è (limita al profilo attivo).
- Admin UI: tab **Skill**, **MCP**, **Tool nativi** nel `GrantsDialog` di utenti
  e gruppi; nella pagina Skill/Hub badge “usata da N gruppi”.
- `GET /auth/me` / `GET /v1/me/access` restituisce i set consentiti al client.
- Test: profilo admin con skill non consentita → funziona; profilo privato con
  skill revocata → skill rimossa a runtime (vedi Fase 3).

**Come è stata implementata (2026‑11‑23):**
- `src/access/policy.py`: `filter_allowed` + `allowed_skills/mcp_servers/native_tool_groups`,
  glob nelle regole (`sql_*`), `can()` usa lo stesso matching.
- `src/access/catalog.py`: catalogo id per tipo (profili, skill, server MCP del
  registry, bundle di tool nativi); valida le regole (422 `unknown_resources`)
  e alimenta `GET /admin/access/catalog`.
- `store.EDITABLE_RESOURCE_TYPES` = profile, skill, mcp_server, native_tool_group.
- Integrazioni: `configurable_mcp_servers` (MCP consentiti ∪ MCP dei profili
  utilizzabili) filtra la lista e blocca attivazione, credenziali e avvio OAuth
  (403 `mcp_server_not_allowed`); disattivare resta sempre possibile; lo scope
  fa parte della chiave di cache della lista.
- `GET /v1/me/access` (vista per i client, pronta per l'editor della Fase 3).
- `get_agent` invariato: nessun filtro skill/MCP sui profili (regola di prodotto).
- Admin UI: dialog regole di gruppo e dialog “Accessi” utente con tab
  Profili · Skill · MCP · Tool nativi (`RulesTabs`, `RuleEditor` generico con
  ricerca) e accesso effettivo per tab.
- Rimandato: badge “usata da N gruppi” nelle pagine Skill/Hub; il picker
  skill/MCP in chat‑ui arriva con la Fase 3.

### Fase 3 — Profili privati per l'utente finale — ✅ implementata

- Storage: tabella **`user_profiles` nel DB** (non YAML): ownership, tenant,
  nessuna collisione di file, funziona con più container e backup DB.
- Slug namespaced `usr_<shortid>_<nome>` (rispetta `[a-z0-9_]+`), mai in
  conflitto con gli slug globali.
- `ProfileManager.resolve_profile(slug, principal)` diventa composito:
  profili file (globali) + profili DB dell'owner. Il resto della pipeline
  (`AgentProfile`, `generate_system_prompt`, cache key via `profile_sig`) non
  cambia perché lavora già su un oggetto `AgentProfile`.
- **Validazione doppia**:
  - al salvataggio: `skills ⊆ allowed_skills`, `mcp_servers ⊆ allowed_mcp`,
    `native_tool_groups ⊆ allowed_native`, limiti (n° profili per utente,
    lunghezza istruzioni, n° skill), slug valido;
  - a runtime: intersezione con i permessi **attuali** (se l'admin revoca una
    skill, il profilo privato la perde subito; differenza voluta rispetto ai
    profili admin). `critical_skills` fissate dal sistema, non modificabili.
- Accesso: un profilo privato è usabile solo dall'owner (+ super‑admin in
  lettura per supporto). `effective_profiles` = grant `profile` ∪ profili propri.
  Funziona automaticamente in chat, cron, Telegram/WhatsApp perché passano dalla
  policy unica (Fase 0).
- Capability `private_profiles.create` (grant `capability`) per abilitare la
  funzione per utente/gruppo; attiva per tutti finché non esiste una regola
  `capability` che la escluda (D2).
- API: `GET/POST/PATCH/DELETE /v1/me/profiles`, `POST /v1/me/profiles/{slug}/duplicate`
  (partire da un profilo consentito: copia solo skill/MCP consentiti),
  `GET /v1/me/profile-building-blocks` (skill/MCP/tool consentiti con descrizioni).
- chat-ui: Impostazioni → **I miei profili** (lista + editor: nome, descrizione,
  istruzioni, picker skill/MCP/tool nativi); nel selettore profilo sezione
  “Personali”. Riutilizzare `ProfileOptionGrid`.
- Admin UI: in Profili un filtro “Profili utente” (sola lettura, per supporto).
- Cancellazione di un profilo privato usato da cron/conversazioni: i job vanno
  in pausa con errore leggibile; le conversazioni tornano al profilo di default.
- Futuro già previsto dal modello: `visibility = group|tenant` per condividere.

**Come è stata implementata (2026‑11‑23):**
- Decisioni: editor in **chat‑ui** (pagina `/profiles` “I miei profili”, stesso
  schema di Automazioni, riusa `ProfileSelectorDropdown`), non nel pannello
  admin; slug generato dal backend `usr_<hash owner>_<nome>` con suffisso
  `_2`… (mai in conflitto con i globali); revoca applicata **a runtime**
  (gli elementi revocati restano salvati, vengono ignorati e tolti al
  salvataggio successivo, tornano se il permesso viene ripristinato).
- `UserProfile` + migrazione `k9h0n1f039`; logica in `src/access/private_profiles.py`.
- Overlay in `ProfileManager` (`replace/put/drop_private_profile`,
  `private_profile_owner`), caricato all'avvio: tutti i lookup per slug
  funzionano senza toccare i chiamanti; `list_profiles` resta solo globale.
- Policy: profilo privato usabile solo dall'owner (anche con regole profilo;
  nemmeno l'admin lo usa). `get_agent` applica `effective_private_profile`.
- API `/v1/me/profiles` (+ `building-blocks`, `duplicate`); `GET /profiles`
  aggiunge i profili propri con `private: true`.
- Capability `private_profiles.create` modificabile dall'admin-ui (tab
  “Funzioni” delle regole); blocca solo la creazione.
- Eliminazione: job cron in pausa (`enabled=false`); conversazioni → profilo
  di default (slug sconosciuto). Eliminazione utente → profili rimossi.
- Wizard AI anche per i profili personali (`/v1/me/profiles/wizard-generate|refine`):
  stesso `wizard_generator` dell'admin con catalogo limitato a skill/MCP
  consentiti all'utente; il profilo `aion_wizard_creator` non passa dalle
  regole profilo dell'utente; restituisce solo bozze.
- Rimandato: filtro “Profili utente” in sola lettura nell'admin‑ui.

### Fase 4 — MCP di self‑management (“aion_self”)

L'agente esegue azioni sulla piattaforma per conto dell'utente in chat.
**Approccio: wrapper sottili sopra le API REST esistenti**, nessuna logica di
business nei tool.

#### 4.1 Verifica dell'esistente (fatta il 2026‑11‑23)

| Azione | API esistente | Note |
|---|---|---|
| Cron job | `/v1/cron-jobs` (`src/api/cron_user.py`): list, get, create, patch, delete, run-now, runs | Completa |
| Cartelle chat | `/chat-ui/folders` GET/POST/PATCH/DELETE + `PUT /chat-ui/conversations/{id}/folder` (`src/api/chat_folders.py`) | Completa |
| Conversazioni | `/v1/conversations` list/get/patch (rinomina)/delete | Completa |
| Progetti memoria (SQL) | `/v1/query-memory/projects` GET/POST/PATCH + members GET/POST/DELETE (`src/api/v1/query_memory.py`) | Manca il delete progetto lato utente |
| Note memoria progetto / utente | `/v1/project-memory/notes*`, `/v1/user-memory/notes*` | Complete |
| Profili globali | `/admin/profiles` GET, POST (upsert), DELETE | Solo admin; nessun PATCH (POST sovrascrive tutto il profilo) |
| Skill | `/admin/skills` GET, POST, DELETE, rename | Solo admin; nessuna API utente |
| Profili privati | — | Arrivano con la Fase 3 (`/v1/me/profiles`) |
| Permessi dell'utente | — | Arriva con la Fase 0 (`/auth/me` con `permissions`) |
| Conferma azioni distruttive | — | La tabella `approval_rules` esiste nel modello ma **nessun codice la usa**: il meccanismo va creato |

Cosa c'è già lato tool, e perché va rifatto:

- I tool cron (`src/runtime/cron_tools.py`) **non** chiamano le API: duplicano
  la logica scrivendo direttamente con `cron_db`, e sono già divergenti
  dall'endpoint (`create_my_cron_job`): mancano `sql_query_project`,
  `agent_mode`, `enabled` e il controllo `_require_owned_session`. È
  esattamente il problema che il wrapper evita. In questa fase vengono
  riscritti come wrapper sulle API `/v1/cron-jobs`, mantenendo gli stessi nomi
  di tool per non rompere i prompt esistenti.
- Il meccanismo utile da riusare è il loro modo di eseguire codice async: i tool
  Haystack girano in un thread e schedulano la coroutine sul loop principale
  con `asyncio.run_coroutine_threadsafe(coro, _GLOBAL_LOOP)`.

#### 4.2 Architettura del wrapper

```mermaid
sequenceDiagram
    participant LLM as Agente (LLM)
    participant T as Tool aion_self (thread)
    participant C as AionApiClient
    participant API as FastAPI (stesso processo)
    LLM->>T: folder_create(name="Clienti")
    T->>C: run_coroutine_threadsafe(...)
    C->>API: POST /chat-ui/folders<br/>Authorization: Bearer agt.<token utente>
    API->>API: require_chat_auth → via="agent"<br/>route in allowlist? can()? ownership
    API-->>C: 201 {id, name}
    C-->>T: JSON
    T-->>LLM: testo sintetico per il modello
```

- **Trasporto**: `httpx.AsyncClient` con `ASGITransport(app)`, eseguito sul loop
  principale. La richiesta attraversa middleware, dependency e validazione
  esattamente come una chiamata dalla chat-ui, ma senza rete: niente porte, TLS,
  Caddy o URL da configurare, funziona uguale in locale e in Docker.
- **Identità: token “agent”** emesso per turno di chat dalla pipeline
  (`issue_agent_token(user)`, HMAC come il chat token, prefisso `agt.`, TTL
  breve, legato alla sessione). `require_chat_auth` lo riconosce e crea
  `ChatAuthIdentity(via="agent", …)` con l'utente reale e i ruoli letti dal DB
  (Fase 0). Mai `X-AION-User-Id` o variabili d'ambiente.
- **Allowlist delle route**: un token `agt.` è valido **solo** sulle route
  elencate nel catalogo dei tool. Così l'agente non può mai cambiare password,
  creare API key, toccare SSO/2FA o altro, anche se l'utente è admin.
- **Catalogo dichiarativo** (`src/runtime/self_mgmt/catalog.py`): per ogni tool
  nome, descrizione per il modello, metodo + path template, schema dei parametri
  (riusando i modelli Pydantic dell'endpoint), flag `destructive`, permesso
  necessario per mostrarlo. Un generatore crea i tool Haystack. Aggiungere un
  tool = aggiungere una riga.
- **Visibilità**: gruppo deferred `aion_self` (attivabile con
  `activate_tool_group`), registrato `type: in_process` come `cron`. Mostra solo
  i tool che l'utente può effettivamente usare (`can()` sul `Principal`), più
  `whoami_permissions` per far sapere al modello cosa può fare.
- **Errori**: 403/404/422 dell'API tradotti in messaggi brevi per il modello
  (“non hai il permesso di …”), mai stack trace.
- **Audit**: le API che scrivono registrano `via=agent` (da `ChatAuthIdentity.via`).

#### 4.3 Tool previsti

- **Profili**: `profile_list`, `profile_get`, `profile_create`,
  `profile_update`, `profile_delete`. Utente: wrapper su `/v1/me/profiles`
  (Fase 3, solo i propri). Admin o chi ha `admin_section:profiles:write`:
  anche `/admin/profiles`. `profile_update` legge il profilo, applica le
  modifiche e fa POST (l'API admin è un upsert completo); in alternativa si
  aggiunge un `PATCH /admin/profiles/{name}`.
- **Skill**: `skill_list`, `skill_get`; scrittura solo con
  `admin_section:skills:write` via `/admin/skills`. I tool di scrittura di
  `skills_hub` (`skill_save`, oggi spenti con `AION_SKILL_WRITE_ENABLED=0`) non
  vengono usati, per non avere due strade.
- **Cron**: gli 8 tool attuali riscritti sopra `/v1/cron-jobs`.
- **Cartelle e conversazioni**: `folder_list/create/rename/delete`,
  `conversation_move_to_folder`, `conversation_rename`.
- **Progetti memoria**: `memory_project_list/create/update`,
  `memory_project_member_add/remove`, note di progetto. Da aggiungere
  l'endpoint di delete progetto lato utente se lo vogliamo esporre.

#### 4.4 Conferma delle azioni distruttive

Non esiste un meccanismo riusabile, quindi lo creiamo. Proposta v1, a due
passi e senza modifiche alla UI:

1. il tool con `destructive=true` non esegue: restituisce un riepilogo
   (“Eliminerò la cartella Clienti con 12 chat”) e un `confirm_token` monouso,
   legato a utente, sessione, tool e argomenti, con scadenza breve;
2. il modello chiede conferma all'utente in chat;
3. solo un secondo turno utente seguito da `confirm_action(confirm_token)`
   esegue la chiamata API.

Il controllo “c'è stato un nuovo messaggio utente dopo l'emissione del token”
lo fa il backend, non il modello. In futuro si può sostituire con un pulsante
di approvazione nella chat‑ui tramite evento SSE, senza cambiare i tool.

#### 4.5 Altro

- Capability `self_mgmt.use` per abilitare il gruppo di tool (attiva per tutti
  finché non esiste una regola `capability` che la escluda).
- Rate limit per utente sulle chiamate di scrittura con token `agt.`.
- Se l'agente modifica il profilo **in uso**, la modifica vale dal turno
  successivo (nuova `profile_sig` nella cache key).
- Test: per ogni tool, una chiamata riuscita e una negata (utente senza
  permesso, risorsa di un altro utente); test che un token `agt.` venga
  rifiutato su una route fuori allowlist.

### Fase 5 — Permessi sul pannello admin (aree × lettura/scrittura) — ✅ implementata

Rivista il 2026‑11‑24 con le richieste di prodotto. Obiettivo: **tutti gli
utenti possono entrare nel pannello admin** e vedono/modificano solo ciò che
i loro permessi consentono; il super‑admin (ruolo `admin`) resta senza limiti.

#### 5.1 Principi

1. **Chat‑ui senza permessi.** Tutte le operazioni standard della chat restano
   libere per tutti. Gli unici limiti sono le *funzioni* (`capability`,
   tab “Funzioni” delle regole), es. profili personali; in questa fase si
   aggiungono le funzioni dei canali (§5.6).
2. **Quattro aree delegabili, ognuna con livello `read` o `write`**
   (`write` include `read`):

   | Area (`admin_section`) | Nome in UI | Cosa copre nel pannello |
   |---|---|---|
   | `access` | Gestione accessi | Tutto il menu **Accessi**: Utenti (tab Account, Accesso = SSO/2FA/nuovi account, Gruppi, Migrazione), Account di servizio, Sicurezza (scansioni MCP) |
   | `agents` | Gestione agenti | Tutto il menu **Agenti** tranne MCP Hub: Profili, Skill, Memoria, **Job pianificati** (spostati qui) |
   | `settings` | Impostazioni | La pagina **Impostazioni** (tutte le sue tab), separata da `agents` (2026‑11‑24) perché cambia tutta la piattaforma: si assegna da sola in lettura o scrittura |
   | `external` | Applicazioni esterne | Tutto il menu **Piattaforma** tranne Impostazioni: WhatsApp, Telegram + la pagina **MCP Hub** (catalogo, installazione, configurazione server). MCP Hub **resta nel menu Agenti** (decisione 4) |
| `observability` | Osservabilità | Tutto il menu **Osservabilità**: Metriche, Feedback, Diagnostica, Sistema, comprese le azioni (`write`, es. avvio test in Diagnostica) |

3. **Panoramica aperta.** La pagina iniziale *Panoramica* è visibile a chiunque
   entri nel pannello; ogni riquadro mostra solo i dati delle aree concesse
   (le chiamate rifiutate con 403 vengono ignorate, non mostrate come errori).
4. **Default = nessuna area.** Per `admin_section` *non* vale “nessuna regola =
   nessun limite”: senza regole un utente entra nel pannello e vede solo la
   Panoramica. Le aree vanno concesse esplicitamente (a utente o gruppo).
5. **“Solo chat UI”.** Funzione `admin_panel.access` (tab “Funzioni”): una
   regola che la esclude toglie l'accesso *di base* al pannello (la
   Panoramica). Per la somma dei permessi (decisione 1), se un'altra regola
   concede almeno un'area l'utente entra comunque e vede quell'area; senza
   aree concesse il login `client=admin` è rifiutato e `AdminAuthGate`
   mostra “Accesso negato”.
6. **Permessi sovrapposti = somma.** I permessi effettivi sono l'unione di
   regole dirette e di tutti i gruppi: `read` da un gruppo + `write` da un
   altro = `write`; `agents` da un gruppo + `external` da un altro = entrambe.
   La vista “Accessi effettivi” mostra ogni area con la regola che la concede.
7. **Super‑admin** (`admin` in `users.roles`): tutte le aree in scrittura,
   sempre, non revocabile con le regole; unico che crea altri super‑admin.

#### 5.2 Regole anti‑escalation (chi ha `access:write` ma non è super‑admin)

Può assegnare **qualsiasi permesso a chiunque**, comprese tutte e tre le aree
in scrittura, con queste sole eccezioni:

- **mai a se stesso**: non modifica le proprie regole, i propri gruppi, il
  proprio account (ruoli, disattivazione, eliminazione); 
- **niente scorciatoie indirette**: non modifica le regole di un gruppo di cui
  è membro e non si aggiunge a un gruppo (altrimenti potrebbe darsi permessi
  passando dal gruppo);
- **mai ai super‑admin**: non modifica account, gruppi, regole, password, 2FA
  di un utente con ruolo `admin`, non lo aggiunge né lo toglie da un gruppo;
  i gruppi che contengono un super‑admin sono per lui in sola lettura;
- **non crea super‑admin**: `POST /admin/users` crea sempre un utente normale;
  il campo ruoli è accettato solo dal super‑admin (anche in `PATCH`).

Il super‑admin può fare tutto, anche creare altri super‑admin.
Il backend applica queste regole (errore `403 permission_denied` con
`reason`: `self`, `superadmin_target`, `own_group`, `admin_role_reserved`);
l'admin‑ui nasconde o disabilita i comandi corrispondenti.

#### 5.3 Sicurezza delle API

- La dependency di router `require_admin_role` viene sostituita da
  `require_admin_area`: ogni route `/admin/*` è mappata in **una tabella**
  (prefisso di path + metodo → area, azione). Regola base: `GET`/`HEAD` =
  `read`, gli altri metodi = `write`; override espliciti dove serve.
- Route **solo super‑admin** (non delegabili): aggiornamento one‑click
  (`/admin/update/*`), primo setup, assegnazione del ruolo `admin`. La tab
  *Accesso* (login mode, provider SSO, 2FA, nuovi account) segue invece
  `access` come il resto del menu Accessi (decisione 2).
- Route di **Osservabilità** (`metrics`, `feedback`, `diagnostics`, `system`,
  `profiling`): area `observability` (`GET` = `read`, azioni = `write`).
- Route della **Panoramica** (`/admin/dashboard`, `/admin/stats`): `read` per
  chiunque entri nel pannello; i riquadri che leggono altre aree chiamano le
  route di quelle aree e ricevono 403 se l'area non è concessa.
- Letture condivise: l'editor dei profili (area `agents`) legge cataloghi
  dell'area `external` (`/admin/registry`, `/admin/native-tools`,
  `/admin/mcp-integrations`, `/admin/mcp/connector-catalog`): queste `GET`
  accettano `agents:read` **oppure** `external:read`. Le risposte non devono
  esporre segreti (verificare `env` del registry e `mcp/{name}/secret/{key}`,
  che resta `external:write`).
- **Test di copertura**: un test elenca tutte le route `/admin/*` dell'app e
  fallisce se una non è nella tabella (una route nuova senza mappatura =
  super‑admin only finché non viene mappata).
- Ruoli e permessi letti dal DB a ogni richiesta (già così dalla Fase 0);
  le API key non ereditano mai l'accesso al pannello.

#### 5.4 Modello dati e API

- Nessuna tabella nuova: righe `access_grants` con
  `resource_type="admin_section"`, `resource_id` = `access` | `agents` |
  `external` | `observability`, `action` = `read` | `write`.
- Regola per soggetto e area: nessuna / `read` / `write`. Nell'API regole:
  `{"admin_section": {"agents": "write", "external": "read"}}`
  (`null` o assente = nessuna regola).
- `Principal.admin_areas`: `{area: "read"|"write"}` effettivo (somma);
  `can(principal, "read"|"write", "admin_section", area)`.
- `GET /auth/me` → `permissions` include `admin_section:<area>:read|write` e
  `capability:admin_panel.access:use`; `admin_access: true|false`.
- Login `client=admin`: consentito a chi non è “solo chat UI” (oggi solo a chi
  ha ruolo admin). Le regole SSO esistenti restano valide.

#### 5.5 Admin UI

- **Menu** (`admin-nav.ts`): si toglie il gruppo *Operatività*, *Job
  pianificati* va sotto *Agenti*; MCP Hub resta sotto *Agenti* (area
  `external`). Ogni voce dichiara la sua area; il menu mostra solo le voci
  consentite (la Panoramica sempre).
- **Gate**: `AdminAuthGate` usa `admin_access`; una pagina di un'area non
  concessa mostra “Non hai accesso a questa sezione”.
- **Sola lettura**: hook `useCan(area)` → `read`/`write`; con solo `read` la
  pagina mostra un banner “Sola lettura” e i comandi di modifica (crea,
  salva, elimina, attiva…) sono nascosti o disabilitati. Il backend rifiuta
  comunque ogni scrittura.
- **Editor regole**: nuova tab **Pannello admin** (4 aree × Nessuno /
  Lettura / Scrittura) nei dialog regole di gruppo e “Accessi” utente;
  “Solo chat UI” nella tab Funzioni. Vista effettiva con la fonte di ogni area.
- **Utenti**: il campo “Super‑admin” nel form utente è visibile solo al
  super‑admin; righe di super‑admin e del proprio account in sola lettura
  per gli altri; idem gruppi che contengono super‑admin o se stessi.

#### 5.6 Funzioni della chat‑ui (limiti generici)

Nuove voci nella tab “Funzioni” (consentite a tutti finché nessuna regola le
esclude), controllate dalle rispettive API:

| Funzione | Cosa blocca |
|---|---|
| `admin_panel.access` | Ingresso nel pannello admin (“Solo chat UI”) |
| `telegram.use` | Creazione/collegamento dei bot Telegram personali |
| `whatsapp.use` | Collegamento del numero WhatsApp |
| `api_keys.create` | Creazione di API key personali |
| `private_profiles.create` | (già esistente) profili personali |

#### 5.7 Decisioni (2026‑11‑24)

1. “Solo chat UI” + un'area concessa da un altro gruppo → **vince la somma**:
   l'utente entra e vede l'area concessa.
2. Tab *Accesso* della pagina Utenti (login mode, SSO, 2FA, nuovi account) →
   **`access:write`**, come il resto del menu Accessi (il break‑glass
   `AION_SSO_FORCE_PASSWORD` resta la rete di sicurezza).
3. Osservabilità → **nuova area `observability`** (read/write): senza area un
   utente vede solo la Panoramica.
4. MCP Hub → **resta nel menu Agenti**, governato da `external`.

#### 5.8 Organizzazione del lavoro

| Passo | Contenuto | Verifica |
|---|---|---|
| 5a | Modello `admin_section` read/write (4 aree) nel `Principal`, policy, store, catalogo aree, `/auth/me` | test policy (somma, default nessuna area, super‑admin) |
| 5b | Tabella route → area/azione, `require_admin_area`, letture condivise, test di copertura di tutte le route | test che ogni `/admin/*` sia mappata; 403 per area mancante, 200 con `read`, 403 su write con solo `read` |
| 5c | Anti‑escalation (§5.2) su utenti, gruppi, regole, service account, creazione admin | test per ogni `reason` |
| 5d | Login `client=admin` per i non‑admin, funzione `admin_panel.access`, funzioni dei canali (§5.6) | test login, 403 sui canali |
| 5e | Admin UI: menu riorganizzato e filtrato, gate, `useCan` + modalità sola lettura sulle pagine, tab “Pannello admin” nell'editor regole, form utenti | tsc + eslint |
| 5f | Documentazione (`groups-and-permissions.md`, `admin-ui.md`), CLAUDE.md | — |

Granularità per singola risorsa (“può modificare solo il profilo X”): lo
schema la supporta (`resource_id`), ma resta fuori da questa fase.

**Come è stata implementata (2026‑11‑24):**
- Regole `admin_section` salvate come id `<area>:<livello>` con `action="use"`
  (riusano il modello regole esistente); `*` e pattern rifiutati; lettura +
  scrittura sulla stessa area → resta scrittura.
- `src/access/admin_areas.py`: aree, somma dei livelli, **tabella route →
  area/azione** (override per segreti MCP e avvio diagnostica, letture
  condivise dei cataloghi `agents`/`external`, Panoramica aperta, update solo
  super‑admin). `require_admin_role` la applica a tutti i router admin senza
  modificarli; test di copertura su tutte le route.
- `policy.admin_areas`, `can_enter_admin_panel` (somma vince su “Solo chat
  UI”), `/auth/me` con `admin_access` e `admin_areas`; login `client=admin`
  rifiutato (`admin_panel_not_allowed`) per chi non può entrare.
- Anti‑escalation (`src/access/escalation.py`) su utenti (crea, modifica,
  elimina, link password, regole legacy), gruppi (modifica, elimina, membri,
  regole), gruppi di un utente, regole dirette, esenzione SSO, scollega SSO,
  reset 2FA.
- Funzioni chat‑ui: `admin_panel.access`, `telegram.use`, `whatsapp.use`,
  `api_keys.create` (controllo negli endpoint di collegamento/creazione; in
  chat‑ui le tab Telegram/WhatsApp spariscono se escluse).
- Admin UI: menu senza *Operatività* (Job pianificati sotto Agenti), voci
  filtrate per area, pagina “Non hai accesso” per aree non concesse, banner
  *Sola lettura*, aggiornamento one‑click visibile solo al super‑admin, tab
  **Pannello admin** nell'editor regole, nuove funzioni nella tab Funzioni,
  pagina Utenti e Gruppi senza comandi di modifica in sola lettura e sulle
  righe di se stessi / super‑admin, opzione super‑admin solo per i
  super‑admin.
- **Nuovo modello 2026‑11‑25 (supera i principi “nessuna regola = nessun
  limite”, le regole personali e i livelli lettura/scrittura):** permessi
  **solo dai gruppi**; per ogni singolo elemento (profilo, skill, server MCP,
  gruppo di tool nativi, area admin) un gruppo **concede** o **vieta**; un
  utente usa un elemento se un gruppo lo concede e nessuno lo vieta (il
  divieto vince sempre); di base nulla. Ogni utente non super‑admin ha almeno
  un gruppo; gruppo di sistema `new-users` (“Nuovi utenti”, non eliminabile,
  non concede nulla) per account SSO, service account e admin declassati;
  super‑admin fuori dai gruppi e senza limiti. Area admin concessa = accesso
  completo. Migrazione `m1j2p3h041` (azzera le regole precedenti). Dettagli in
  `docs/security/groups-and-permissions.md`.
- **Revisione 2026‑11‑25 (supera §5.6, la decisione 1 e D2 dove in
  conflitto):** tab “Funzioni” e tipo di regola `capability` **rimossi**
  (migrazione `l0i1o2g040` cancella le regole). Nessuna area = niente
  pannello admin (solo chat UI); profili personali sempre consentiti; API
  key solo dall'impostazione dell'account (`users.can_create_api_keys`);
  Telegram e WhatsApp senza permesso per ora (da definire). Editor regole:
  tab Profili · Skill · MCP (server MCP + tool nativi) · Pannello admin;
  tab Utenti in ordine Account · Gruppi · Accesso.
- Comandi di modifica nascosti in tutte le pagine in sola lettura
  (`WriteOnly` / `useCanWrite`); `/admin/settings` controllato per chiave
  (le impostazioni di osservabilità richiedono `observability:write`).

### Fase 6 — Permessi granulari (pannello admin + chat‑ui) — ✅ implementata (2026‑11‑26)

Sostituisce le 5 aree della Fase 5 con permessi per singola funzione. Restano
invariati: solo gruppi (nessuna regola personale), tre stati
Concesso / Nessuno / Vietato, deny vince, default = niente, super‑admin
senza limiti, gruppo **Nuovi utenti** che non concede nulla.

#### 6.1 Catalogo dei permessi

Una **risorsa** può avere due permessi distinti: uno per il **pannello
admin** (`admin_section`) e uno per la **chat‑ui** (nuovo tipo
`chat_feature`). Sono la stessa risorsa vista da due pannelli diversi.

| Risorsa | Pannello admin (`admin_section`) | Chat‑ui (`chat_feature`) |
|---|---|---|
| Profili | `profiles` — crea profili e modifica quelli concessi nella tab Profili | `private_profiles` — crea/modifica i propri profili personalizzati |
| Skill | `skills` — crea skill e modifica quelle concesse nella tab Skill | — |
| MCP | `mcp` — MCP Hub: vede la tab e configura i server concessi nella tab MCP; **installare/disinstallare server resta solo super‑admin** | — |
| Job pianificati | `schedules` — pagina Job pianificati (vede/crea/modifica tutti i job, switch scheduler) | `schedules` — crea i propri job/automazioni dalla chat‑ui |
| WhatsApp | `whatsapp` — pagina WhatsApp | `whatsapp` — collega il proprio numero |
| Telegram | `telegram` — pagina Telegram | `telegram` — crea/collega i propri bot |
| Osservabilità | `observability` — metriche, feedback, diagnostica, sistema | — |
| Account | `accounts` — tab Account della pagina Utenti | — |
| Gruppi | `groups` — tab Gruppi (gruppi, membri, permessi, conflitti) e assegnazione degli utenti ai gruppi | — |
| Accesso | `signin` — tab Accesso (login mode, SSO, 2FA, nuovi account, migrazione) | — |
| Account di servizio | `service_accounts` — pagina Account di servizio | — |
| Impostazioni | `settings` — pagina Impostazioni | — |

**Pagine comuni**: Panoramica, Memoria e Sicurezza sono visibili a chiunque
abbia almeno un permesso `admin_section` (route `KIND_PANEL`). Nuovi utenti
continua a non vedere nulla. I permessi della Memoria sono **fuori scope**:
la memoria cambierà e verrà sistemata in una fase successiva.

Il punto 11 (profili personalizzati) diventa la colonna *Chat* della riga
Profili: così è chiaro che “Profili” ha una parte admin e una parte chat.

#### 6.2 Permessi “scoped” su Profili, Skill, MCP

Il permesso admin non dà accesso a tutti gli elementi, ma solo a quelli
**gestibili**:

`gestibili(tipo) = concessi dalla tab corrispondente (profile / skill /
mcp_server) ∪ creati dall'utente` (D1, approvata: vale per profili e skill;
gli MCP non si creano, li installa solo il super‑admin).

- `src/access/policy.py`: `manageable_ids(principal, type)` e
  `can_manage(principal, type, id)`; super‑admin = tutto.
- Liste admin (`GET /admin/profiles`, `/admin/skills`, `/admin/mcp*`)
  filtrate sui gestibili; ogni scrittura per id (`PUT/DELETE
  /admin/profiles/{name}`, skill rename/promote/edit, MCP config/secret)
  controllata con `can_manage` → `403 resource_not_manageable`.
- Creazione di profili e skill: consentita a chi ha il permesso admin del
  tipo; il creatore è registrato in una nuova tabella
  `managed_resources(resource_type, resource_id, created_by, created_at)`,
  riga rimossa alla delete.
- MCP: installazione / disinstallazione / import dal market =
  `KIND_SUPERADMIN`; chi ha `mcp` vede l'Hub filtrato sui server concessi e
  ne modifica configurazione e segreti.
- **Anti‑escalation nell'editor profilo**: chi non è super‑admin può
  aggiungere a un profilo solo skill / server MCP / gruppi di tool nativi
  che lui stesso può usare; quelli già presenti restano
  (`403 resource_not_allowed` solo sugli elementi aggiunti).
  Stesso criterio di `private_profiles.py`.
- Bozze del distiller (skill `draft`): visibili e promuovibili da chi ha
  `skills`; la skill promossa è registrata come creata da lui.
- Le letture condivise oggi (lista profili per editor regole, Telegram,
  WhatsApp, Metriche; catalogo registry/tool nativi) restano letture
  condivise, ma tra le nuove chiavi.

#### 6.3 Route table (`src/access/admin_areas.py`)

| Prefisso | Permesso |
|---|---|
| `dashboard`, `stats`, `version-check`, `memory`, `ltm`, `stm`, `profile-memory`, `query-memory`, `security` (+ `mcp/scan` da Sicurezza), `GET /admin/profiles` (lista con flag `manageable`) | `KIND_PANEL` (lettura e scrittura; memoria da rivedere) |
| `profiles`, `subagents`, wizard profili | `profiles` (+ `can_manage` per id) |
| `skills`, wizard skill | `skills` (+ `can_manage`) |
| `mcp`, `mcp-integrations`, `registry` (letture e configurazione) | `mcp` (+ `can_manage`) |
| installazione/rimozione server MCP, `market`, riparazione integrità, `mcp-integrations/sync-from-registry`, `DELETE mcp-integrations/{slug}` | super‑admin |
| `cron-jobs`, chiave `AION_CRON_ENABLED` | `schedules` |
| `whatsapp` / `telegram` | `whatsapp` / `telegram` |
| `metrics`, `feedback`, `diagnostics`, `system`, `profiling`, chiavi osservabilità | `observability` |
| `users` (CRUD, password‑link, SSO identity del singolo utente, reset 2FA del singolo, `effective-access` in lettura) | `accounts` |
| `groups`, `users/{id}/groups`, `access/catalog`, `access/conflicts` | `groups` |
| `auth/*` (login mode, signup policy, 2FA policy, setup‑links), `sso`, `admin/sso` | `signin` |
| `service-accounts` | `service_accounts` |
| `settings`, `llm-providers`, `stt`, `smtp`, `smb` | `settings` |
| `update` | super‑admin |

Letture incrociate necessarie: `GET /admin/groups` anche per `accounts` e
`service_accounts` (mostrare i gruppi di un account); `GET /admin/users` anche per `groups`
(membri) e `observability` (filtro); `GET /admin/access/catalog` anche per
`accounts` (dialog Accessi); `GET /admin/smtp` anche per `accounts`.
`test_admin_rbac.py` continua a fallire per ogni route non mappata.

**Assegnazione gruppi (D5, deciso)**: dipende dal permesso `groups`, sia dal
lato gruppo (membri) sia dal lato utente (dialog Accessi, step Permessi di
“Nuovo utente”, gruppi di un service account).
- Con `accounts` + `groups`: il form “Nuovo utente” mostra il picker gruppi.
- Con solo `accounts`: picker nascosto, il nuovo utente entra in **Nuovi
  utenti** (il backend accetta `group_ids` vuoto solo in questo caso e lo
  riempie con il gruppo di sistema); i gruppi dell'utente sono visibili in
  sola lettura.
- Con solo `groups`: vede la lista utenti solo per scegliere i membri.

**Anti‑escalation (invariata nella sostanza, ricollegata ai nuovi permessi)**:
- nessuno, tranne il super‑admin, modifica il proprio account né i propri
  gruppi (`reason=self`);
- nessuno, tranne il super‑admin, modifica i **permessi** di un gruppo a cui
  appartiene (`reason=own_group`): lo switch `members_can_edit` non copre più
  i permessi, al massimo nome e membri (vedi D6);
- super‑admin intoccabili e ruolo admin riservato, come oggi.

#### 6.4 Chat‑ui: `chat_feature`

| Feature | API bloccate (`403 feature_not_allowed`) | UI chat‑ui |
|---|---|---|
| `schedules` | `/v1/me/cron*` (`cron_user.py`) + eventuali tool agente che creano job | voce/pagina `/schedules` nascosta |
| `whatsapp` | `/v1/me/whatsapp*` | tab WhatsApp delle Impostazioni nascosta |
| `telegram` | `/v1/me/telegram*` | tab Telegram nascosta |
| `private_profiles` | `POST/PATCH/DELETE /v1/me/profiles*` | pulsante “Nuovo profilo” nascosto |

Nessuna gestione speciale dei dati esistenti alla revoca (D4: non serve): si
bloccano solo le API e si nasconde la UI.

Esposte in `/auth/me` (`chat_features: [...]`) e `/v1/me/access`
(`chat_feature.allowed`). `Principal` aggiunge l'insieme usabile del nuovo
tipo; `policy.can_use_feature(principal, id)`.

#### 6.5 Admin UI — editor permessi

Tab dell'editor regole e del dialog Accessi: **Profili · Skill · MCP ·
Autorizzazioni** (sostituisce “Pannello admin”).

La tab **Autorizzazioni** è una tabella con una riga per risorsa e due colonne
fisse, ognuna con il selettore a tre stati:

```
                         [🖥 Pannello admin]        [💬 Chat]
Agenti
  Profili                 ○ Vietato ● Nessuno ○ Concesso   ○ … (profili personalizzati)
  Skill                   ○ … ● … ○ …                      —
  MCP                     ○ … ● … ○ …                      —
  Job pianificati         ○ … ● … ○ …                      ○ … ● … ○ …
Canali
  WhatsApp                …                                …
  Telegram                …                                …
Utenti
  Account / Gruppi / Accesso / Account di servizio   …     —
Piattaforma
  Impostazioni / Osservabilità                       …     —
```

- Intestazione: “Stessa risorsa, due pannelli: **Pannello admin** abilita
  la gestione nel pannello di amministrazione, **Chat** abilita l'uso da
  parte dell'utente nella chat”.
- Ogni cella ha un tooltip/descrizione breve (i18n `admin_groups.features.<id>.admin|chat`);
  le righe Profili/Skill/MCP ricordano “solo quelli concessi nella tab X”.
- “—” dove il permesso non esiste. Bulk per colonna (“Concedi tutto admin”).
- Dialog Accessi (effective access): stessa tabella in sola lettura, con
  “concesso da / vietato da” per cella.
- Conflitti (`/admin/access/conflicts`): includono `chat_feature`.
- Nota in alto: “Panoramica, Memoria e Sicurezza sono visibili a chi ha
  almeno un permesso del pannello admin”.

Menu e pagine (`admin-nav.ts`, `permissions.ts`): `AdminArea` diventa
l'elenco dei nuovi id; Memoria/Sicurezza senza area; pagina Utenti visibile
con almeno uno tra `accounts`/`groups`/`signin`, tab filtrate; Profili,
Skill, Hub mostrano solo i gestibili; “Nuovo” su Profili e Skill, mentre
“Installa” nell'Hub compare solo ai super‑admin.

#### 6.6 Dati esistenti

Il branch non è ancora live: **nessuna migrazione di dati**. I vecchi id
d'area (`access`, `agents`, `external`) spariscono; nei DB di sviluppo le
regole `admin_section` rimaste vengono ignorate dal catalogo (si
reimpostano dall'editor). Serve solo la nuova tabella `managed_resources`,
aggiunta alle migrazioni del branch.

#### 6.7 Decisioni

- **D1 — Elementi creati** ✅: chi crea un profilo o una skill dal pannello
  admin lo può gestire anche se nessun gruppo glielo concede
  (`managed_resources`); per usarlo in chat serve comunque la tab Profili.
  Gli MCP li installa solo il super‑admin.
- **D2 — Memoria** ✅: fuori scope, verrà rivista con la nuova memoria.
  Memoria e Sicurezza restano visibili a tutti gli utenti del pannello.
- **D3 — Migrazione** ✅: non serve (branch non live).
- **D4 — Revoca con dati esistenti** ✅: nessuna gestione speciale.
- **D5 — Assegnazione gruppi** ✅: segue il permesso `groups` (§6.3).
- **D6 — `members_can_edit`** ✅: lo switch resta com'è (spento di
  default = i membri non toccano il proprio gruppo, permessi inclusi; acceso
  = i membri con `groups` possono modificarlo). Passa dall'area `access` al
  permesso `groups`.

#### 6.8 Organizzazione del lavoro

| Passo | Contenuto | Verifica |
|---|---|---|
| 6a | Nuovi id `admin_section`, tipo `chat_feature` in catalogo/store/principal/policy, `/auth/me`, `/v1/me/access` | pytest policy/principal |
| 6b | Tabella `managed_resources` (migrazione del branch) | test store |
| 6c | Route table nuova + letture incrociate + `KIND_PANEL` per Memoria/Sicurezza + MCP install solo super‑admin | `test_admin_rbac.py` aggiornato |
| 6d | Scoping Profili/Skill/MCP (`can_manage`, liste filtrate, ownership, anti‑escalation editor profilo) | test per tipo: lista, 403 su non gestibile, creazione → gestibile |
| 6e | Anti‑escalation su `groups`/`accounts` (assegnazione gruppi, self, own_group, D6), nuovo utente in Nuovi utenti senza `groups` | test per ogni `reason` |
| 6f | Gate chat‑ui: cron utente, WhatsApp, Telegram, profili personalizzati (solo API) | test 403 |
| 6g | Admin UI: tab Autorizzazioni a due colonne, dialog Accessi, menu/pagine/tab Utenti, picker gruppi condizionato, i18n 5 lingue | tsc + eslint |
| 6h | Chat‑ui: nascondere schedules / tab canali / nuovo profilo in base a `chat_features`, i18n | tsc + eslint |
| 6i | Docs (`groups-and-permissions.md`, `admin-ui.md`, `private-profiles.md`), CLAUDE.md | — |

---

## 5. Dipendenze tra fasi

```mermaid
flowchart LR
    F0[Fase 0<br/>policy unica, Principal,<br/>gap MCP] --> F1[Fase 1<br/>gruppi + grant profili]
    F1 --> F2[Fase 2<br/>grant skill/MCP/tool]
    F2 --> F3[Fase 3<br/>profili privati]
    F3 --> F4[Fase 4<br/>MCP aion_self]
    F1 --> F5[Fase 5<br/>RBAC admin]
    F5 -.->|"azioni admin via agente<br/>usano gli stessi permessi"| F4
```

La Fase 4 può partire prima della 5: le azioni “admin” dell'agente controllano
`can(admin_section:…)`, che fino alla Fase 5 equivale a “è super‑admin”.
Quando arriva la Fase 5 l'agente eredita automaticamente i permessi granulari.

---

## 6. Decisioni aperte (con proposta)

| # | Decisione | Esito |
|---|---|---|
| D1 | Il super‑admin bypassa le restrizioni sui profili? | ✅ **Deciso: no, come oggi.** Senza regole l'admin non ha limiti, ma se se li imposta valgono anche per lui. Il bypass vale solo per il pannello admin |
| D2 | Profili privati abilitati di default a tutti? | ✅ **Deciso: sì**, nessuna regola `capability` = consentito a tutti |
| D0 | Gruppo `default` | ✅ **Deciso (rivisto)**: nessun gruppo di sistema. “Nessuna regola = nessun limite”, valutato per tipo di risorsa (principio 3) |
| D3 | Limiti profili privati | 10 profili/utente, istruzioni ≤ 20k caratteri (configurabili via env) |
| D4 | Profili privati condivisibili con gruppo/tenant | Fuori scope v1, schema già pronto |
| D5 | Regole *deny* | Fuori scope v1 |
| D6 | Skill private create dall'utente | Fuori scope v1 (eventuale fase 6, stesso modello) |
| D7 | Conferma azioni distruttive dell'agente | Obbligatoria per delete e per modifiche a risorse globali, a due passi con `confirm_token` (§4.4) |
| D9 | Tool cron esistenti | Riscritti come wrapper su `/v1/cron-jobs`, stessi nomi |
| D8 | Granularità RBAC admin | ✅ **Deciso (2026‑11‑24)**: 5 aree (`access`, `agents`, `settings`, `external`, `observability`) × read/write, Panoramica aperta, “Solo chat UI” come funzione; per‑risorsa in futuro (§ Fase 5) |

---

## 7. Rischi e mitigazioni

- **Regressioni di accesso** (utenti che perdono o guadagnano profili): matrice di
  test sulla migrazione dati + endpoint `effective-access` per verificare a mano
  prima/dopo.
- **Token vecchi con ruoli congelati**: dalla Fase 0 i ruoli si leggono dal DB.
- **Cache agente stantia dopo una revoca**: invalidazione esplicita + permessi
  nella cache key.
- **Escalation via agente** (Fase 4): i tool chiamano le API REST con un token
  `agt.` valido solo su un'allowlist di route; i controlli restano negli
  endpoint; conferma esplicita lato backend; audit `via=agent`.
- **Route admin dimenticate** (Fase 5): test che fallisce su route non mappate,
  default super‑admin.
- **Performance**: `Principal` cacheato per utente, query per gruppi con indici
  su `(tenant_id, subject_type, subject_id)` e `(group_id)`, `(user_id)`.
