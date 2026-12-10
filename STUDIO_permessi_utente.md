# Piano — Permessi personali per utente

Stato: **implementato** (2026-12-10), nessun commit. Backend, admin-ui,
test e documentazione aggiornati; restano i follow-up del §6.
Riferimenti: `src/access/*`, `docs/security/groups-and-permissions.md`,
migrazioni `j8g9m0e038`, `m1j2p3h041`, `z4w5c6u054` (nuova).

---

## 1. Situazione attuale (sintesi dell'analisi)

- Le regole stanno in **`access_grants`** (`subject_type`, `subject_id`,
  `resource_type`, `resource_id`, `action` = `allow`/`deny`); i gruppi in
  `user_groups` / `user_group_members`. Nel `data/aion.db` locale la tabella
  delle regole è vuota: esiste solo il gruppo di sistema `new-users`.
- Sull'utente non è salvato nulla: i permessi effettivi sono **calcolati a
  ogni richiesta** in `src/access/principal.py::_load_from_db` (gruppi →
  regole dei gruppi → concessi − vietati) e tenuti in cache 15 s nel
  `Principal`. Tutte le decisioni passano da `src/access/policy.py`.
- `access_grants.subject_type` nasce per `user | group`: le regole personali
  esistevano e sono state tolte da `m1j2p3h041`. **Non serve nessuna nuova
  tabella né modifica di schema.**
- Oggi valgono due invarianti: "ogni utente non super-admin è in almeno un
  gruppo" e "nessuna eccezione per singolo utente".

---

## 2. Decisioni prese

| # | Tema | Decisione |
|---|---|---|
| D1 | Priorità | **La regola personale vince sempre sui gruppi** (sia Concesso sia Vietato). Tra gruppi diversi resta "il divieto vince". |
| D2 | Visibilità dell'override | Quando una regola personale contraddice l'esito dei gruppi, l'interfaccia lo **mostra in modo distinto** (vedi §3.4). |
| D3 | Divieti non sovrascrivibili | **Non ora**; da valutare in futuro. |
| D4 | Chi gestisce le regole personali | Chi ha il permesso admin **Gruppi** (o il super-admin). Nessuno può darsi regole da solo, nessuno può dare regole a un super-admin. |
| D5 | Scadenza / note | **No**: la gestione resta responsabilità dell'amministratore. |
| D6 | Profilo di riserva | Se il profilo di default non è usabile, si prendono **prima i profili concessi personalmente**, poi quelli dei gruppi. |
| D7 | Appartenenza ai gruppi | **Si toglie l'obbligo** di stare in almeno un gruppo: un utente può esistere senza gruppi e senza permessi. |
| D8 | Query | Ogni lettura di `access_grants` **filtra sempre `subject_type`**, per distinguere le regole di gruppo da quelle personali. |
| D9 | Schema | **Riuso di `access_grants`** con `subject_type = 'user'` e `subject_id = users.id`. Nessuna nuova tabella; unica colonna nuova `user_groups.is_default` (D10). |
| D10 | Gruppo predefinito (Q1) | Nessun gruppo obbligatorio. **Al massimo un gruppo predefinito** per tenant, impostabile dal modale del gruppo (stella + sfondo tinto nella lista). Ci entrano i nuovi utenti creati senza scegliere e il primo login SSO; senza predefinito non entrano in nessun gruppo. È un gruppo normale (eliminabile). "Nuovi utenti" diventa il predefinito con la migrazione. |
| D11 | Regole alla creazione (Q2) | **Sì**: la procedura Nuovo utente ha i passi Dati → Gruppi → Permessi. |
| D12 | Admin (Q3) | Esiste un solo ruolo `admin` = super-admin. Gli "admin delegati" sono utenti normali con permessi del pannello: le regole personali valgono anche per loro. |
| D13 | Promozione / declassamento (Q4) | Alla promozione si cancellano gruppi e regole personali; al declassamento l'utente **non ha nessun gruppo e nessun permesso**. |
| D14 | Service account (Q5) | **Tutto in chat-ui, niente admin-ui**: niente gruppi né regole personali, lo scope `admin:areas` viene ritirato. |
| D15 | Permesso API key (Q6) | Diventa la funzione chat `api_keys`; `users.can_create_api_keys` migrato in regola personale (colonna lasciata nel DB, non più letta). I limiti restano sull'utente. |
| D16 | Tipi di regola (Q7) | Le regole personali coprono gli stessi tipi dei gruppi (profili, skill, MCP, pannello admin, funzioni chat). |

---

## 3. Progetto

### 3.1 Regola di valutazione

Per ogni utente `u` e risorsa `r`:

```
se esiste una regola personale di u su r → vale quella
altrimenti → sì se almeno un gruppo di u concede r e nessuno lo vieta
```

| Esito dei gruppi ↓ / Regola personale → | Eredita | Concesso | Vietato |
|---|---|---|---|
| Nessun gruppo si esprime | ❌ | ✅ | ❌ |
| Concesso (nessun gruppo vieta) | ✅ | ✅ | ❌ override |
| Vietato da almeno un gruppo | ❌ | ✅ override | ❌ |

A livello utente il terzo stato si chiama **"Eredita"** (dai gruppi), non
"Nessuno".

### 3.2 Calcolo nel `Principal` (`src/access/principal.py`)

Una sola query, con `subject_type` sempre esplicito (D8):

```sql
WHERE tenant_id = :t
  AND action IN ('allow','deny')
  AND (   (subject_type = 'group' AND subject_id IN (:group_ids))
       OR (subject_type = 'user'  AND subject_id = :user_id) )
```

Poi, per ogni tipo di risorsa:

1. **esito dei gruppi** come oggi: `concessi_gruppi − vietati_gruppi`;
2. **regole personali**: `p_allow`, `p_deny`;
3. **effettivo** = `p_allow` ∪ (`esito_gruppi` − `p_deny`), con i
   `p_allow` **in testa** all'ordine (D6).

Il `Principal` guadagna un campo `personal: {resource_type: {id: "allow"|"deny"}}`
che serve solo alle viste di spiegazione; `allowed_ids`, `policy.py` e tutti i
consumer a valle (chat, cron, canali, `get_agent`, `manage.py`, progetti)
**non cambiano**. Il caso "utente senza gruppi" non deve più usare il trucco
`group_ids or [""]`: con zero gruppi si leggono solo le regole personali.

### 3.3 Persistenza e guardie (`src/access/store.py`, `src/access/escalation.py`)

- Nuove funzioni `get_user_rules(user_id)` / `set_user_rules(user_id, rules)`
  con lo stesso formato delle regole di gruppo (`{rt: {allow: [], deny: []}}`).
  `set_user_rules` sostituisce le regole dei tipi indicati, garantisce **un
  solo stato per risorsa** (il vincolo unique attuale include `action`, quindi
  lo applichiamo nello store) e invalida la cache **del solo utente**.
- Rifiuto per super-admin (`SuperadminNotAllowed`) e controllo dei tipi
  (`EDITABLE_RESOURCE_TYPES`).
- `delete_user_access` cancella anche le regole personali (le cascade non
  sono applicate su SQLite).
- Promozione a super-admin: le regole personali vengono cancellate (come oggi
  succede con i gruppi) — vedi domanda aperta Q4.
- `escalation.py`: nuova `ensure_can_set_user_rules(auth, user_id)` = permesso
  **Gruppi** + `self` + `superadmin_target` (D4).
- `rule_conflicts` resta **solo tra gruppi** (filtro `subject_type='group'`).

### 3.4 API (`src/api/admin_groups.py`)

| Metodo e path | Scopo |
|---|---|
| `GET /admin/users/{id}/rules` | Regole personali dell'utente |
| `PUT /admin/users/{id}/rules` | Sostituisce le regole personali dei tipi inviati |
| `GET /admin/users/{id}/effective-access` | **Esistente, esteso** (vedi sotto) |
| `GET /admin/access/overrides` | Elenco delle regole personali che contraddicono l'esito dei gruppi, per la tab Gruppi |

Ogni nuova rotta va nella route table di `src/access/admin_areas.py`
(altrimenti `test_admin_rbac.py` fallisce).

**Cos'è `effective-access`.** Non è una tabella: è un **endpoint** che
calcola al momento, partendo dal `Principal` e dalle regole, cosa può fare un
utente e perché. Nel DB salviamo solo le regole (input); il risultato
(output) non viene mai salvato, così non può andare fuori sincronia. Oggi lo
usa il dialog **Accessi** dell'admin-ui. Lo estendiamo così, per ogni elemento:

```json
{
  "id": "aion_std",
  "state": "allowed",            // esito finale
  "source": "personal",          // personal | groups | none
  "personal": "allow",           // allow | deny | null (= eredita)
  "groups_state": "denied",      // esito dei soli gruppi
  "allowed_by": ["Vendite"],
  "denied_by": ["Stagisti"],
  "overrides": true              // la regola personale ribalta i gruppi
}
```

Vengono elencati anche gli elementi che hanno solo una regola personale.

**Audit dedicato.** Ogni modifica admin passa già da `record_admin_action`
(log di audit admin; per i gruppi l'evento è `user.groups.update`). Per le
regole personali aggiungiamo l'evento **`user.rules.update`** con:
- il diff prima/dopo per ogni elemento;
- l'elenco `overrides`: gli elementi in cui la nuova regola ribalta un
  Vietato o un Concesso di gruppo, con i nomi dei gruppi.

Così chi controlla il log trova subito chi ha aperto un'eccezione a un
divieto e per chi.

### 3.5 Rimozione dell'obbligo di gruppo (D7, D10)

| Punto | Prima | Dopo |
|---|---|---|
| `store.set_user_groups` / `set_members` / `delete_group` | `GroupRequired` | Liste vuote e cancellazioni ammesse |
| `POST /admin/users` (`src/api/admin.py`) | `group_ids` obbligatorio per chi ha **Gruppi** | `group_ids` facoltativo (assente = gruppo predefinito, `[]` = nessuno) + `rules` facoltative; entrambi richiedono **Gruppi** |
| Primo login SSO | "Nuovi utenti" | Gruppo predefinito, se c'è |
| Service account | "Nuovi utenti" | Nessun gruppo (D14) |
| Admin declassati | "Nuovi utenti" | Nessun gruppo, nessun permesso (D13) |
| `GroupRequired`, `SystemGroupProtected`, `409 group_required` / `system_group` | Esistono | Rimossi (anche dalle traduzioni admin-ui) |

### 3.6 Admin UI (implementata)

- **Dialog Accessi** (`components/groups/UserAccessDialog.tsx`): editor con il
  permesso Gruppi (sola lettura senza, o sul proprio account). Gruppi
  facoltativi a chip; per ogni elemento il controllo **Vietato / Eredita /
  Concesso**, sotto il nome l'esito dei gruppi (*Concesso da Vendite*), il
  colore della riga = esito finale ricalcolato dal vivo. Quando la regola
  ribalta i gruppi l'esito dei gruppi è barrato e compare il tag
  **"Sovrascrive i gruppi"** (tono warning); altrimenti tag "Personale".
  Super-admin e service account vedono una riga esplicativa.
- **Lista Account**: tag "N personali"; il badge API key si vede solo se
  l'utente ha chiavi; tolto il toggle "Può creare chiavi API" (restano i
  limiti).
- **Tab Gruppi**: stella e sfondo tinto per il predefinito, interruttore
  "Gruppo predefinito" nel modale (avvisa quale gruppo perde il flag),
  eliminazione sempre possibile. Conflitti tra gruppi ed eccezioni personali
  stanno dietro il pulsante **"Verifica permessi"** nella barra della tabella
  (contatori per tipo), che apre una finestra con due schede, ricerca e link
  agli accessi dell'utente (`components/groups/AccessReview.tsx`).
  Il selettore membri non offre più i service account.
- **Nuovo utente**: passi Dati → Gruppi (predefinito preselezionato + limiti
  API key) → Permessi (`RulesTabs` in modalità "Eredita").
- **Service account**: tolti gruppi, chip e dialog gruppi
  (`UserGroupsDialog.tsx` eliminato); nota "tutto in chat, niente pannello".
- Traduzioni in it/en/de/es/fr.

### 3.7 Documentazione e test

- `docs/security/groups-and-permissions.md`: riscrivere "The three states", la
  frase "There are no exceptions", la parte su "Every user belongs to at least
  one group" e la tabella sviluppatori; aggiornare il paragrafo Access control
  di `CLAUDE.md`.
- Test (`src/test/test_access_groups.py` e nuovi): tutta la tabella §3.1,
  utente senza gruppi, ordine di fallback del profilo, guardie `self` /
  `superadmin_target` / senza permesso Gruppi, rifiuto su super-admin,
  pulizia alla cancellazione dell'utente, nessuna regola personale letta come
  regola di gruppo (D8), evento di audit con `overrides`, route table.

---

## 4. Fasi

| Fase | Contenuto | Stato |
|---|---|---|
| F1 | `principal.py` (query con `subject_type`, `combine_rules`, fallback) + `store.py` (regole personali) | Fatto |
| F2 | API, guardie in `escalation.py`, route table, audit, `effective-access` esteso, `/admin/access/overrides` | Fatto |
| F3 | Rimozione dell'obbligo di gruppo, gruppo predefinito (§3.5) | Fatto |
| F4 | Admin UI (§3.6) | Fatto (verificata con `tsc` ed `eslint`, non nel browser) |
| F5 | Migrazione `z4w5c6u054`: `is_default`, `can_create_api_keys` → regola personale, service account fuori dai gruppi e senza `admin:areas`, merge delle due head Alembic (`y3v4b5t053`, `m2g3h4e045`) | Fatto |
| F6 | Documentazione (`groups-and-permissions`, `service-accounts`, `api-keys`, `extensions`, `admin-ui`, `rest-api`, `CLAUDE.md`) e test (`test_access_personal_rules.py` nuovo, altri aggiornati) | Fatto |

---

## 5. Domande chiuse

Q1–Q7 sono chiuse: le risposte sono le decisioni D10–D16 del §2. Due punti
senza risposta esplicita sono stati decisi con l'opzione consigliata:
"Nuovi utenti" diventa il gruppo predefinito (gruppo normale) e lo scope
`admin:areas` viene tolto alle chiavi dei service account.

## 6. Follow-up

- **Funzione persa**: con `admin:areas` ritirato un'integrazione (es. AION
  Apps, issue #199) non può più gestire profili/skill tramite chiave di
  servizio. Se serve ancora, va riprogettata.
- **Colonna** `users.can_create_api_keys`: resta nel DB, rimovibile in una
  migrazione futura.
- **Test già rotti prima di questo lavoro** (falliscono anche su HEAD):
  `test_admin_rbac::test_every_admin_route_is_mapped` (rotte `/admin/apps*`
  non mappate), `test_user_profile_access`, `test_profile_access_row_id::
  test_cron_tool_enforces_profile`, `test_service_accounts::
  test_ltm_extraction_gated_per_account`, `test_api_key_scope_matrix::
  test_every_operation_respects_scopes` (15 rotte `/chat-ui/conversations/*`
  segnalate come LEAK).
