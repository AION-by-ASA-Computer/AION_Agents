# Piano: hardening dei server MCP custom

Branch `mcps-client-install`, dopo il rebase su `main` (14/12/2026).
Fonti: review di sicurezza del codice + test manuali in Docker con i pacchetti di
`Desktop/test-mcp-custom` (vedi `PIANO_DI_TEST.md` lì).

## Stato dai test (Docker Desktop, 14/12/2026)

Funziona (verificato dai log del backend e dalle regole nft dei container):

- upload, verifica nel jail, attivazione ed eliminazione (03 catalogo, 19 sonda);
- allowlist per porta: solo `192.168.193.103:8080` aperta, 22/8000 rifiutate,
  internet / gateway del bridge rifiutati, metadata cloud in timeout (drop);
- modifica della rete dal Hub: ogni `PUT .../network` riavvia il worker e il
  container successivo ha le regole nuove (4 modifiche, 4 riavvii);
- lista per sottorete+porta, per nome host (`pypi.org:443` fissato in `/etc/hosts`),
  lista vuota;
- nessun container orfano dopo le prove.

Non ancora eseguiti in Docker: pacchetti di sicurezza 09–18. Il loro esito atteso
"oggi" è stato verificato con `stage_upload` e, per il 10, con pip in locale.
Vanno usati come test di regressione prima e dopo le correzioni.

Problema di UX visto durante i test: il pulsante Salva del dialog non salva la rete
(serve "Salva indirizzi") e le modifiche non salvate si perdono senza avviso.

## P0: prima del merge

### 1. Build delle dipendenze: requirements filtrati e rete limitata
**Problema:** `requirements.txt` passa a pip così com'è. Una riga `--no-binary pkg`
annulla `--only-binary=:all:` (confermato) ed esegue `setup.py`; `--index-url`
manda il build verso host arbitrari. Il container di build è su `bridge` senza
regole nft: vede LAN, gateway e `169.254.169.254`.

**Correzione:**
- `package._declared_requirements`: accettare solo specifiche PEP 508 di pacchetti
  da indice (nome, extras, versione, marker). Errore bloccante per righe che
  iniziano con `-`, URL, `@` (riferimenti diretti), `git+`, `file:`, path locali.
  Stessa regola per `pyproject.toml`.
- pip con `--isolated` (ignora config/env di pip) e indice esplicito.
- Build nel netjail: `build_custom_mcp_deps_argv` usa `aion-netjail` con
  allowlist = indice pacchetti. Nuova variabile `AION_CUSTOM_MCP_PIP_INDEX`
  (default `https://pypi.org/simple`, host `pypi.org:443` +
  `files.pythonhosted.org:443`); con proxy aziendale si consente solo l'host:porta
  del proxy.
- Fallback senza container: stesso filtro sui requirements.

**File:** `src/mcp_custom/package.py`, `src/mcp_custom/verify.py`,
`src/security/container_policy.py`, `src/mcp_custom/egress.py` (allowlist del build).
**Test:** unit sul filtro e sull'argv del build; pacchetti 10 e 11 rifiutati.

### 2. Permessi: rete e CA solo super-admin
**Problema:** `PUT /admin/mcp-custom/servers/{slug}/network` è nell'area `mcp`
senza controllo per singolo server: chi gestisce gli MCP apre la rete di qualunque
server custom. La CA aziendale (`/admin/network/ca`) è nell'area `settings` ed è
usata anche da pip nel build (`PIP_CERT`).

**Correzione:** in `src/access/admin_areas.py` aggiungere a `_SUPER`
`/admin/mcp-custom/servers(/.*)?` e i metodi di scrittura di `/admin/network/ca`.
La UI nasconde l'editor della rete e la sezione CA a chi non è super-admin.
**Test:** casi in `test_admin_rbac.py` (utente con sola area `mcp` / `settings` → 403).

### 3. Allowlist: niente "apri tutto"
**Problema:** sono accettati `0.0.0.0/0`, `::/0`, `10.0.0.0/8`, loopback, nomi a
singola etichetta (`backend`, `redis`, cioè i servizi compose).

**Correzione in `egress.parse_entry` / `resolve`:**
- prefisso minimo IPv4 `/16`, IPv6 `/48` (configurabile, es.
  `AION_CUSTOM_MCP_NETWORK_MIN_PREFIX_V4`);
- rifiutate: loopback, link-local, multicast, indirizzo non specificato;
- nomi host con almeno un punto (niente `backend`, `redis`, `localhost`);
- a `resolve`: scartare gli IP risolti che cadono nelle reti negate (es. un nome
  pubblico che punta a `127.0.0.1`) e una denylist configurabile
  (`AION_CUSTOM_MCP_NETWORK_DENY`, default: gateway del bridge Docker `172.17.0.1/32`);
- liste già salvate che non passano più: niente rete (fail closed, già così in
  `runtime.network_allowlist`) e avviso nel Hub.

**Test:** unit in `test_mcp_custom_network.py`; pacchetto 09 rifiutato.

### 4. Revisione visibile prima di "Attiva"
**Problema:** il dialog di upload non mostra la rete richiesta dal manifest né le
note dell'analisi statica (il tipo TS si aspetta `kind`, il backend manda
`severity` e `file`). Su un aggiornamento con `network_source=manifest` la rete
nuova del pacchetto si applica senza conferma.

**Correzione:**
- `CustomMcpUploadModal.tsx`: sezione "Rete richiesta" con l'elenco del manifest e,
  per gli aggiornamenti, il confronto con la rete attuale (aggiunte evidenziate);
  sezione "Note di revisione" (critical/high in evidenza, file:riga); tipo TS
  allineato (`severity`, `file`, `line`, `message`).
- Backend `activate`: nuovo campo `accept_network: bool`. Se la rete del manifest
  non è vuota (prima installazione) o differisce da quella in vigore (aggiornamento
  con fonte `manifest`) e non è stata accettata → 409 `network_confirmation_required`
  con la differenza. La UI mostra la casella di conferma.
- Note `critical` richiedono la stessa conferma esplicita (`accept_review_notes`).

**File:** `src/mcp_custom/install.py`, `src/api/admin_custom_mcp.py`,
`admin-ui/components/hub/CustomMcpUploadModal.tsx`, locales (5 lingue).
**Test:** unit su `activate` (409 senza conferma, ok con conferma); pacchetti 16 e 17.

## P1: subito dopo

### 5. Verifica senza rete
La sonda (`verify._probe`) esegue codice del pacchetto prima dell'approvazione con
la rete del manifest. `list_tools` non ha bisogno di rete: passare `network_allow=[]`.
Se un server fa chiamate di rete all'import, lo si scopre qui (errore chiaro nel log).
**Test:** pacchetto 12 → "BLOCCATA".

### 6. Fase root di `aion-netjail`
- `sandbox-netjail.sh`: `nft` eseguito con `/usr/bin/env -i` (ambiente vuoto).
- Chiavi riservate in `manifest.env_key_error`: `GCONV_PATH`, `GLIBC_TUNABLES`,
  `HOSTALIASES`, `RES_OPTIONS`, `LOCALDOMAIN`, `LOCPATH`, `NLSPATH`, `TZDIR`,
  prefisso `MALLOC_`, e `IFS`, `ENV`, `BASH_ENV`.
**Test:** pacchetto 14 rifiutato; unit su `env_key_error`.

### 7. `AION_CUSTOM_MCP_ALLOW_UNSANDBOXED` non come ripiego automatico
Oggi se `docker info` fallisce per un momento e il flag è attivo il server parte
nel container del backend (accesso a `aion.db` e `.env`).
**Correzione:** ripiego solo se il binario del motore non esiste (`shutil.which`);
motore presente ma non risponde → `CustomMcpUnavailable`. Log di avviso e riga di
audit all'avvio quando il flag è attivo; banner già presente nella UI.

### 8. Salvataggio della rete nel dialog Configura
Il Salva principale salva anche gli indirizzi modificati, oppure avvisa e blocca la
chiusura con modifiche non salvate (`CustomMcpNetworkPicker` espone `dirty`).

## P2: pulizia

- `.deps/<key>`: dopo il build riportare i permessi a 0755 (oggi resta 0777).
- Documentazione (`docs/mcp/custom-mcp-servers.md`): regole della rete, filtro dei
  requirements, Docker rootful → consigliare userns-remap o rootless, permessi
  super-admin.
- Fuori da questo branch (già su `main`): route `/admin/apps*` non mappate in
  `admin_areas.py` (`test_admin_rbac` rosso), 2 errori eslint in `useHub.ts`.

## Ordine di lavoro proposto

| Passo | Contenuto | Dimensione |
|-------|-----------|------------|
| 1 | P0.2 permessi (piccolo, chiude l'escalation) | S |
| 2 | P0.1 requirements + rete del build | M |
| 3 | P0.3 limiti dell'allowlist | S–M |
| 4 | P0.4 revisione e conferma rete in UI + backend | M |
| 5 | P1.5 + P1.6 (verifica senza rete, netjail env) | S |
| 6 | P1.7 + P1.8 | S |
| 7 | P2 + documentazione | S |

Alla fine: `python -m pytest src/test/test_mcp_custom*.py src/test/test_admin_rbac.py`,
`tsc` ed `eslint` su admin-ui, poi in Docker i pacchetti 07, 09–19 con gli esiti
"dopo la correzione" di `PIANO_DI_TEST.md`.
