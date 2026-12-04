# Rotte Caddy dei moduli aggiuntivi

Questa cartella è montata in sola lettura nel container `caddy` come
`/etc/caddy/sites.d` e il [`Caddyfile`](../../Caddyfile) importa ogni file
`*.caddy` che contiene, dentro il blocco del sito e **prima** del catch-all
verso chat-ui.

Serve ai moduli che vivono sullo stesso dominio di AION (es. AION Meets su
`/meets` e `/meets-api`): stare sullo stesso dominio permette di condividere il
login di chat-ui. Così un modulo aggiunge le sue rotte senza modificare il
Caddyfile di AION.

## Aggiungere un modulo

1. Copiare qui lo snippet del modulo, ad esempio
   `AION_Meets/docker/caddy/aion-meets.caddy`.
2. Collegare i container del modulo alla rete `aion_net`, così Caddy li
   raggiunge per nome.
3. Ricaricare Caddy: `docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile`
   (oppure `docker compose restart caddy`).

Regole per gli snippet:

- solo direttive valide dentro un blocco del sito (`handle`, `handle_path`,
  matcher con nome, ...), senza blocco del sito proprio;
- path con un prefisso del modulo, senza sovrapporsi a `/api`, `/admin`,
  `/docs` o ad altri moduli;
- i nomi dei matcher (`@...`) devono essere unici fra tutti gli snippet.

Cartella vuota = nessun modulo: Caddy parte lo stesso. Gli aggiornamenti di
AION (`install.sh`) non toccano questa cartella. I file `*.caddy` sono ignorati
da git: appartengono all'installazione, non al repository.
