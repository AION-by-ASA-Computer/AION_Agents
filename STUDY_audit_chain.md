# Studio: registro di audit a prova di manomissione su installazioni del cliente

Domanda: se la chiave iniziale della catena la genera AION e la conosce solo AION,
il cliente può ancora cancellare o riscrivere i log senza che ce ne accorgiamo?

Risposta breve: **l'idea è giusta e funziona, a una condizione**. La chiave deve
**evolvere a ogni evento** (la vecchia viene distrutta), altrimenti chi ha il
server la legge e ricalcola tutto. Con la chiave evolutiva AION rileva modifiche e
cancellazioni dei log passati. Restano due buchi, la copia della chiave
all'installazione e la troncatura finale, che si chiudono solo depositando
periodicamente l'hash in testa presso AION (ancoraggio).

## 1. Modello di minaccia

- Il cliente ospita AION: ha root sul server, il database, i file, i backup e può
  leggere la memoria dei processi. Può anche modificare il codice di AION.
- Scenario da coprire: installa un MCP privato, accetta il rischio, poi in caso di
  problemi sostiene di non averlo fatto e cancella o altera le tracce.
- AION vuole poter dimostrare, a posteriori e davanti a terzi, che l'evento c'era.

Conseguenza: qualsiasi segreto che il server usa per scrivere un evento è, in quel
momento, nelle mani del cliente. Nessuno schema solo locale può essere a prova di
un cliente determinato; si può solo rendere la manomissione rilevabile da AION.

## 2. Schemi confrontati

| | Schema | Cosa tiene il server |
|---|--------|----------------------|
| A | catena SHA-256 semplice | niente di segreto |
| B | catena HMAC con una chiave fissa (anche se generata da AION) | la chiave, per sempre |
| C | **chiave evolutiva** (forward-secure): AION genera `K0`, il server calcola `K[i+1] = SHA256("evolve" ‖ K[i])` dopo ogni evento e cancella la precedente. Ogni evento ha l'hash della catena e un `tag = HMAC(K[i], hash)` | solo la chiave corrente |
| C+ | C più **ancoraggio**: AION riceve `(seq, hash)` della testa subito per gli eventi critici e poi periodicamente | come C |

Lo schema C è quello di Schneier e Kelsey ("Secure audit logs to support computer
forensics", 1999) e del concetto di forward integrity di Bellare e Yee (1997).
L'ancoraggio è lo stesso principio dei registri di trasparenza: Certificate
Transparency (RFC 9162), Sigstore Rekor, Trillian.

## 3. Prototipo e risultati

Script: [`STUDY_audit_chain_poc.py`](STUDY_audit_chain_poc.py) (`python STUDY_audit_chain_poc.py`,
solo libreria standard; diventerà un test nella fase di implementazione). Scenario: 5 eventi, poi
`mcp_custom.risk_accepted` (seq 5), ancoraggio della testa a seq 5, altri 3 eventi.
Poi il cliente attacca con root e ricostruisce tutto ciò che può.

"locale" = verifica fatta dalla pagina admin sul server del cliente.
"AION" = verifica fatta da AION, che conosce `K0` e ha le ricevute di ancoraggio.

| Attacco | A loc / AION | B loc / AION | C loc / AION | C+ loc / AION |
|---------|:---:|:---:|:---:|:---:|
| cancella l'evento e ricalcola la catena | no / no | no / no | no / **sì** | no / **sì** |
| modifica l'evento (attore) e ricalcola | no / no | no / no | no / **sì** | no / **sì** |
| tronca dall'evento e continua a loggare | no / no | no / no | no / **sì** | no / **sì** |
| tronca dall'evento e si ferma | no / no | no / no | no / no | no / **sì** |
| cancella, avendo copiato `K0` all'installazione | no / no | no / no | no / no | no / **sì** |

(sì = manomissione rilevata; no = la verifica passa e la manomissione non si vede)

Letture:

1. **La pagina locale non rileva mai un attacco ben fatto**: chi ha root ricalcola
   la catena. Resta utile contro errori e modifiche maldestre, non come prova.
2. **Chiave fissa (B) = catena semplice (A)**: generarla noi non serve se poi resta
   sul server per sempre.
3. **Chiave evolutiva (C)**: AION rileva ogni modifica o cancellazione di eventi
   scritti *prima* che il cliente mettesse le mani sul server, perché per rifare i
   tag servirebbero chiavi già distrutte. È la tua idea, realizzata nel modo che
   funziona.
4. **Buchi di C**: troncatura finale (togliere gli ultimi eventi e fermarsi) e
   cliente che copia `K0` durante l'installazione. Li chiude solo l'ancoraggio (C+).
5. **Ancoraggio sincrono degli eventi critici**: l'accettazione del rischio va
   depositata presso AION nel momento stesso in cui avviene. Così nessun attacco
   successivo, nemmeno con `K0` rubata, può farla sparire.

## 4. Conseguenze pratiche

### Chi genera `K0`
È equivalente che la generi AION e la invii, o che la generi il server e la
depositi presso AION prima del primo evento: in entrambi i casi passa per la
macchina del cliente. Conta che AION la custodisca (vault/KMS) e che il server la
faccia evolvere subito, cancellandola.

### Consegna (non esiste oggi)
AION non ha un meccanismo di licenza o di registrazione delle installazioni (solo
`AION_INSTANCE_ID` per le metriche). Serve un servizio nuovo, "AION Trust":
- al primo avvio (o da `install.sh` / `setup-aion-env`) il backend chiama
  `POST https://trust.aion-asa.com/v1/instances` e riceve `instance_id`, `K0`, la
  chiave pubblica di AION per le ricevute;
- installazioni offline: `K0` generata localmente e cifrata con la chiave pubblica
  di AION ("busta sigillata") da inviare ad AION per email; il server la evolve
  subito.

### Cosa verifica la pagina admin
Con la chiave evolutiva il server **non può** verificare i tag passati (ha
distrutto le chiavi). La pagina quindi offre:
- **Verifica locale:** coerenza della catena (hash, sequenza senza buchi) e
  ricevute di ancoraggio, firmate da AION e controllabili con la sua chiave
  pubblica;
- **"Verifica con AION":** invia solo `seq`, `hash` e `tag` (nessun contenuto);
  AION ricalcola i tag con `K0`, confronta con gli ancoraggi e risponde con un
  esito firmato;
- **Esportazione** per un perito: eventi + script di verifica indipendente.

### Stato della chiave e integrità delle scritture
- La chiave corrente sta nella riga "testa" (`audit_chain_head`) e si aggiorna
  **nella stessa transazione** dell'evento. Un crash tra i due romperebbe la
  catena (falso allarme).
- **Ripristino da backup**: riporta indietro chiave e catena; i nuovi eventi
  riusano numeri già ancorati e AION vede un "fork" identico a una manomissione.
  Serve una procedura di ripristino dichiarata (evento `audit.restored` ancorato,
  con il seq da cui si riparte) e documentata per i clienti.

### Ancoraggio
- Sincrono per gli eventi critici (accettazione del rischio, attivazione o
  eliminazione di MCP custom, cambi di permessi); periodico per il resto (ogni ora
  o ogni N eventi).
- Inviati: `instance_id`, `seq`, `hash`, `tag`, ora. Nessun contenuto: va scritto
  nel contratto e nella documentazione.
- Se AION non risponde: gli eventi normali si accodano; per l'accettazione del
  rischio la decisione è tra bloccare l'attivazione e accodare (consigliato:
  bloccare, con un'eccezione esplicita per le installazioni offline).

### Cosa nessuno schema impedisce
Il cliente può modificare il codice di AION per non registrare affatto
l'installazione. In quel caso AION non riceve nessuna accettazione del rischio per
un MCP che però esiste: quell'assenza diventa a sua volta evidenza di
manomissione del software, coperta dal contratto e non dalla crittografia.

## 5. Raccomandazione

Adottare **C+**:

1. catena SHA-256 per la verifica locale e la leggibilità;
2. chiave evolutiva con `K0` custodita da AION, tag HMAC per ogni evento;
3. ancoraggio presso il servizio AION Trust: sincrono per gli eventi critici,
   periodico per gli altri, con ricevute firmate salvate nella catena;
4. pagina admin con verifica locale, "Verifica con AION" ed esportazione;
5. per i clienti offline: busta sigillata per `K0` e checkpoint esportati
   periodicamente, con il limite dichiarato che tra due checkpoint la troncatura
   non è rilevabile.

Costo aggiuntivo rispetto al piano iniziale: il servizio AION Trust (registrazione
istanze, custodia di `K0`, ancoraggi, verifica), che è un componente nuovo da
gestire e mettere in sicurezza lato AION.
