# Piano: registro a prova di manomissione e accettazione del rischio per MCP custom

Obiettivo: quando un cliente installa un proprio server MCP, AION deve poter
dimostrare **chi** l'ha installato, **quando**, **con quali vulnerabilità note** e
che ha **accettato esplicitamente** la responsabilità. La prova non deve poter
essere cancellata o riscritta senza che ce ne si accorga.

Tre parti:

1. scansione delle vulnerabilità delle dipendenze Python nella verifica dell'upload;
2. scarico di responsabilità con casella obbligatoria, registrato;
3. registro di audit a catena (hash chain, "blockchain") per tutte le modifiche
   dell'agente, con pagina admin di verifica.

## Punti di partenza nel codice

- `audit_log` (`src/data/models.py`) + `record_admin_action` (`src/data/audit.py`):
  scrittura best-effort, nessuna catena, nessuna pagina di consultazione.
- 38 chiamate in 17 file, concentrate su service account, SMB, app, branding,
  auth. Molte modifiche **non** sono registrate oggi (profili/agenti, skill, utenti,
  gruppi in gran parte, MCP non custom, impostazioni): "tutto l'agente" richiede
  una copertura nuova, non solo la catena.
- DB di default SQLite (`AION_DB_URL`), migrazioni Alembic in `migrations/`,
  backend a un solo worker.
- Build delle dipendenze custom: `verify._build_deps` (container di build), stato
  in `upload.json` (`StagedUpload.build`), attivazione in `install.activate`.

## Chiarimento tecnico: "cifrare con il precedente"

L'idea va realizzata come **catena di hash**, non come cifratura:

```
entry_hash[n] = HMAC-SHA256(chiave, entry_hash[n-1] || forma_canonica(evento[n]))
```

- Cambiare, togliere o inserire un evento cambia tutti gli hash successivi: la
  verifica trova il primo punto rotto.
- La cifratura renderebbe i log illeggibili all'admin e da sola non prova
  l'integrità; se servisse riservatezza si aggiunge dopo, sul solo payload.

**Limite da conoscere:** il cliente ospita AION sul proprio server, quindi ha DB,
file e chiave. Chi ha accesso root può cancellare righe e **ricalcolare tutta la
catena**: la verifica locale risulterebbe "ok". La catena da sola protegge da
modifiche parziali o maldestre, non da un cliente determinato.
Per lo scenario "dicono di non aver installato nulla" serve un **ancoraggio
esterno**: l'hash di testa della catena va depositato periodicamente fuori dalla
loro macchina (vedi Fase 6). Questa è la decisione più importante del piano.

## Fase 1: nucleo della catena

**Modello** (migrazione Alembic su `audit_log`, niente tabella nuova):

| Colonna | Contenuto |
|---------|-----------|
| `seq` | intero progressivo per tenant, univoco (`UNIQUE(tenant_id, seq)`) |
| `prev_hash` | `entry_hash` dell'evento precedente (genesi: 64 zeri) |
| `entry_hash` | HMAC-SHA256, hex |
| `key_id` | quale chiave HMAC (rotazione) |
| `chain_version` | versione della forma canonica |
| `occurred_at` | timestamp UTC deciso dall'applicazione (non `server_default`, che non è riproducibile) |
| `actor_user_id`, `actor_roles`, `client_ip`, `user_agent` | chi, da dove |

**Forma canonica:** JSON con chiavi ordinate, UTF-8, senza spazi, campi fissi
(`seq`, `tenant_id`, `occurred_at`, `actor*`, `operation`, `resource_*`,
`payload`, `trace_id`, `prev_hash`, `chain_version`). Testata con vettori fissi.

**Scrittura** (`src/audit_chain/append.py`, usato da `record_admin_action`):
- serializzata: `asyncio.Lock` + transazione (SQLite `BEGIN IMMEDIATE`, Postgres
  `SELECT … FOR UPDATE` su una riga "testa" `audit_chain_head`);
- legge la testa, calcola l'hash, inserisce, aggiorna la testa, commit.

**Chiave evolutiva** (scelta dopo lo studio, vedi `STUDY_audit_chain.md`): `K0`
custodita da AION, consegnata alla registrazione dell'istanza; dopo ogni evento il
server calcola `K[i+1] = SHA256("evolve" ‖ K[i])` e cancella la precedente. Ogni
evento ha `entry_hash` (catena SHA-256, verificabile in locale) e
`tag = HMAC(K[i], entry_hash)` (verificabile solo da AION). La chiave corrente sta
in `audit_chain_head` e si aggiorna nella stessa transazione dell'evento.
Una chiave fissa, anche generata da AION, non basta: il prototipo mostra che
equivale a una catena senza chiave.

**Protezione contro modifiche "normali":** trigger SQLite/Postgres che bloccano
`UPDATE` e `DELETE` su `audit_log`. Root può toglierli, ma la catena e
l'ancoraggio lo rilevano.

**Righe esistenti:** la migrazione le incatena in ordine di `id` con
`payload.legacy=true` e scrive un evento di genesi `audit.chain_started`.

**Fallimento della scrittura:**
- eventi critici (accettazione del rischio, attivazione/eliminazione MCP custom,
  cambio permessi, rotazione chiave): **fail closed**, l'operazione fallisce se
  l'evento non è scritto;
- altri eventi: best-effort come oggi, ma contatore di errori esposto in
  `/admin/audit-chain/status` e mostrato nella pagina.

**Conservazione:** nessuna API di cancellazione. Per sfoltire: "segmento
archiviato" esportato (JSONL + hash finale) e evento `audit.segment_archived` con
l'hash; la verifica riparte da quel punto.

**Test:** vettori canonici, append concorrenti (nessun `seq` duplicato o saltato),
rilevamento di modifica / cancellazione / inserimento / riordino, rotazione chiave.

## Fase 2: copertura di "tutto l'agente"

Due livelli:

1. **Middleware** su tutte le richieste che modificano (`POST`/`PUT`/`PATCH`/`DELETE`)
   sotto `/admin/*`, `/v1/*` e `/auth/*` riuscite (2xx): evento generico
   `http.<metodo>` con route (template, non il path con id in chiaro), utente,
   ruoli, IP, user agent, stato. Garantisce che nulla sfugga.
2. **Eventi espliciti** dove serve il dettaglio (cosa è cambiato): le 38 chiamate
   esistenti più profili/agenti, skill, MCP (tutti), utenti, gruppi e regole,
   impostazioni, progetti, automazioni, canali, login/2FA/cambi password (senza
   segreti).

Escluso: contenuto delle chat e dei messaggi (privacy e volume). Si registrano
creazione ed eliminazione delle conversazioni, non il testo.
Regola invariata: mai segreti nel payload (test che fallisce se compaiono chiavi
tipo `password`, `token`, `secret`).

## Fase 3: API e pagina di verifica (solo super-admin)

**API** (`src/api/admin_audit_chain.py`, area `_SUPER` in `admin_areas.py`):
- `GET /admin/audit-chain/events`: lista paginata con filtri (operazione, attore,
  risorsa, intervallo date);
- `GET /admin/audit-chain/events/{seq}`: dettaglio con hash;
- `POST /admin/audit-chain/verify`: verifica completa in background (task con
  avanzamento), risultato `{ok, checked, first_broken_seq, reason}` con motivi
  `hash_mismatch`, `missing_seq`, `head_mismatch`, `anchor_mismatch`;
- `GET /admin/audit-chain/status`: testa, ultima verifica, ultimo ancoraggio,
  errori di scrittura;
- `GET /admin/audit-chain/export`: JSONL + script di verifica indipendente
  (Python stdlib), da consegnare a un perito senza AION.

**Pagina admin-ui** `app/audit/page.tsx` (voce di menu visibile solo al super-admin):
tabella eventi con filtri, dettaglio evento, pulsante **"Verifica integrità"**
con barra di avanzamento e risultato (verde "Catena integra fino all'evento N",
rosso "Manomissione all'evento N: motivo"), stato dell'ancoraggio, esportazione.
Testi in 5 lingue.

## Fase 4: scansione delle vulnerabilità all'upload

**Strumento:** `pip-audit` (PyPA, Apache-2.0, database OSV/PyPI), versione
fissata nell'immagine sandbox.
- Gira nel container di build subito dopo `pip install`, sulle dipendenze
  installate in `/deps` (da prototipare l'opzione per scansionare una cartella
  target; alternativa: `osv-scanner` su un `pip freeze` dei pacchetti installati).
- Ha bisogno di rete verso il database: `pypi.org` / `api.osv.dev`.
- Rifatta a **ogni upload**, anche quando le dipendenze sono riusate dalla cache
  `.deps` (il database cambia ogni giorno).

**Risultato** in `StagedUpload.build.vulnerabilities`:
`{status: clean|vulnerable|unknown, scanned_at, database, items: [{package, version, id, aliases (CVE), fix_versions, severity, link}]}`.
La gravità viene da OSV quando disponibile, altrimenti "non classificata".

- `unknown`: database non raggiungibile o scanner in errore. Per la
  responsabilità va trattato come `vulnerable` (serve comunque l'accettazione).
- Pacchetto senza dipendenze dichiarate: `clean`, ma il codice del cliente resta
  non verificato (vedi Fase 5).

**UI di upload:** sezione "Vulnerabilità note" con tabella (pacchetto, versione,
CVE, gravità, versione corretta, link) e suggerimento di aggiornare il
requirements.

**Dopo l'installazione** (fase successiva, facoltativa): riscansione giornaliera
dei server attivi, badge nel MCP Hub e evento `mcp_custom.vulns_changed`.

## Fase 5: scarico di responsabilità

**Backend** (`install.activate`, nuovo campo `risk_acceptance`):
- richiesto quando le vulnerabilità sono `vulnerable` o `unknown` (e, se si decide
  così, sempre per i server custom: vedi decisioni);
- senza → `409 risk_acceptance_required` con le vulnerabilità;
- il corpo contiene `{accepted: true, text_version, text_sha256, locale}`; il
  backend controlla che `text_sha256` sia quello del testo in vigore per quella
  versione e lingua.

**Registrazione** (evento critico, fail closed): `mcp_custom.risk_accepted` con
utente (id, identificativo, ruoli), IP, user agent, ora, versione e hash del testo,
lingua, sha256 del pacchetto, slug e versione del server, elenco delle
vulnerabilità con id, elenco congelato delle dipendenze installate (nome==versione).
Se l'ancoraggio esterno è attivo, l'hash di questo evento viene ancorato **subito**.

**UI:** riquadro con il testo completo e casella "Ho letto e accetto"; il
pulsante Attiva resta disabilitato finché non è spuntata. Nel Hub, sul server
installato: "Rischio accettato da X il …", con link all'evento nel registro.

**Testo:** versionato in `config/legal/custom_mcp_risk_<versione>.<lingua>.md`.
Il contenuto (es. "AION non si assume alcuna responsabilità…") va scritto o
approvato dall'ufficio legale: l'efficacia della clausola dipende anche dal
contratto con il cliente, a cui il testo dovrebbe rimandare.

## Fase 6: servizio AION Trust e ancoraggio (raccomandato dallo studio)

Lo studio (`STUDY_audit_chain.md`) mostra che senza ancoraggio restano due buchi:
troncatura finale e `K0` copiata all'installazione. Il servizio AION Trust fa tre
cose: registra le istanze e custodisce `K0`, riceve gli ancoraggi (sincroni per gli
eventi critici), verifica su richiesta i tag ("Verifica con AION"). Serve anche una
procedura dichiarata per il ripristino da backup (evento `audit.restored`), che
altrimenti sembra una manomissione.

Dettagli originali delle opzioni:

Senza questa fase la prova resta sulla macchina del cliente (vedi limite sopra).

**Opzione consigliata: notaio AION.** Un piccolo servizio gestito da AION riceve,
ogni N eventi o ogni ora e subito per gli eventi critici:
`{install_id, tenant, seq, entry_hash, occurred_at}`, firmato con una chiave
dell'installazione. Esce **solo l'hash**, nessun contenuto. Il servizio risponde
con una ricevuta firmata da AION, salvata nella catena (`audit.anchored`).
La verifica confronta la catena locale con le ricevute: una catena ricalcolata non
torna con gli hash depositati.

**Requisiti:**
- connessione in uscita verso AION;
- clausola nel contratto e nella documentazione (cosa viene inviato);
- installazioni offline: esportazione periodica dei checkpoint firmati da
  inviare ad AION (email o upload manuale), avviso nella pagina se l'ancoraggio è
  in ritardo;
- comportamento se il notaio non risponde all'accettazione del rischio: bloccare
  l'attivazione o accodare l'ancoraggio (decisione).

**Alternative più deboli:** marca temporale RFC 3161 di una TSA pubblica (prova
che un hash esisteva a una data, ma la ricevuta resta sul server del cliente);
invio periodico dell'hash di testa per email ad AION.

## Ordine e dimensioni

| Fase | Contenuto | Dimensione | Dipende da |
|------|-----------|------------|------------|
| 1 | Nucleo catena, migrazione, trigger, verifica, test | M | |
| 2 | Middleware + eventi espliciti mancanti | M–L | 1 |
| 3 | API e pagina di verifica | M | 1 |
| 4 | Scansione vulnerabilità nel build + UI | M | |
| 5 | Scarico di responsabilità (backend + UI + testo) | S–M | 1, 4 |
| 6 | Ancoraggio esterno (client + servizio AION) | L | 1, decisioni |

Le fasi 1 e 4 sono indipendenti e possono procedere in parallelo; la 5 le unisce.

## Decisioni aperte

1. **Ancoraggio esterno:** notaio AION, email, TSA, o nessuno (accettando che la
   prova resti in mano al cliente)?
2. **Scarico di responsabilità:** solo con vulnerabilità/scansione fallita, o
   sempre per ogni MCP custom (il codice del cliente non è comunque verificato)?
3. **Scanner offline:** se la scansione non è possibile, si richiede
   l'accettazione (proposta) o si blocca l'installazione?
4. **Perimetro "tutto l'agente":** confermare che si registrano le modifiche di
   configurazione e gli accessi, non il contenuto delle chat.
5. **Testo legale:** chi lo scrive e in quante lingue fa fede.
