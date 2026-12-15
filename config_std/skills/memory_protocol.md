---
name: memory_protocol
description: Come e quando l'agente usa memory_note, memory_recall, memory_forget
tags: [memory, ltm]
status: verified
source: curated
version: 1
---

# Memory Protocol (Mnemos)

## Tool disponibili

- **memory_recall(query, scope?, mode?)** — ricerca testuale su note Mnemos. Default `scope=auto`
  (memoria personale + memoria del progetto, se la chat è in un progetto). Usa per fatti/lezioni già memorizzati (es. caratteristiche prodotti).
  **Non** usare `session_search` per questo — quello cerca solo trascrizioni di chat passate
  e sta su `query_memory`. Se non è nella lista tool, prima `tool_search("session_search")`.
- **memory_note(text, scope?, category?, importance?)** — usalo quando l'utente
  chiede esplicitamente di ricordare qualcosa ORA nello stesso turno.
  Il server assegna automaticamente `seq` (ordine append-only per scope): **non**
  passare né inventare numeri di sequenza. Per più fatti, chiama `memory_note`
  più volte (anche nello stesso turno); il server serializza gli insert.
- **memory_forget(note_id)** — solo su richiesta esplicita di correzione/cancellazione.

## Scope

- **Chat classica**: c'è solo la memoria personale (`user`) dell'utente che scrive
  (più `global` per i fatti aziendali). Non esiste memoria di progetto.
- **Chat di progetto**: si leggono la memoria del progetto (condivisa da tutti i membri)
  e quella personale di chi scrive. Con `scope=auto` il server sceglie; passa
  `scope="user"` per fatti sulla persona (nome, preferenze, stile) e `scope="project"`
  per fatti sul lavoro del progetto. Nel dubbio, `user`.
- `memory_forget` su note di progetto è disponibile solo per l'owner del progetto.

## Due layer di memoria

| Layer | Tool | Contenuto |
|-------|------|-----------|
| SQL QueryMemory | `sql_memory_*` | Query SELECT validate, **personali** dell'utente, per database |
| Mnemos LTM | `memory_*` | Lezioni, pitfall, decisioni, preferenze |

## Cosa NON salvare manualmente

Query SQL (Query Memory), dump di schema, errori di tool transitori,
cronologia già coperta dal salvataggio automatico di fine turno.
