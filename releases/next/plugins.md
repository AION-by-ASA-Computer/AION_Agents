type: added
highlight: true
it: Nuova pagina Plugin nel pannello admin: connettori e skill si installano insieme, da un marketplace con le integrazioni verificate da AION e i plugin pubblici in formato Claude.
en: New Plugins page in the admin panel: connectors and skills are installed together, from a marketplace with the integrations verified by AION and the public plugins in Claude format.
---
type: added
it: Prima di installare un plugin vedi che cosa contiene: skill, programmi che avvia, indirizzi che contatta e dati da inserire.
en: Before installing a plugin you see what it contains: skills, programs it runs, addresses it contacts and settings to fill in.
---
type: added
it: Potete creare i vostri plugin unendo skill e server MCP già installati, e aggiungere skill e server dentro un plugin esistente. Lo stesso server può stare in più plugin.
en: You can create your own plugins by combining installed skills and MCP servers, and add skills and servers inside an existing plugin. The same server can be in several plugins.
---
type: changed
it: I permessi di gruppi e utenti si danno sull'intero plugin, non più su skill e server MCP separati. Quelli già impostati restano validi.
en: Group and user permissions are given on the whole plugin, no longer on separate skills and MCP servers. The ones already set stay valid.
---
type: changed
it: Negli editor degli agenti una sola scheda Plugin sostituisce Skill e Strumenti.
en: In the agent editors a single Plugins tab replaces Skills and Tools.
---
type: upgrade
it: Non c'è nulla da fare a mano: skill e server MCP già installati continuano a funzionare con gli stessi nomi e permessi. Al primo avvio le vostre skill e i server MCP scritti da voi diventano plugin; gli originali delle skill restano in data/retired.
en: There is nothing to do by hand: the skills and MCP servers already installed keep working with the same names and permissions. At the first start your skills and the MCP servers you wrote become plugins; the original skills stay in data/retired.
---
type: added
it: Prima di aggiornare potete vedere che cosa cambierà per agenti, skill e server, senza modificare nulla: install.sh upgrade --preview.
en: Before updating you can see what will change for agents, skills and servers, without changing anything: install.sh upgrade --preview.
---
type: upgrade
it: Per tornare alla versione 2.3.0 o precedente ripristinate il backup fatto prima dell'aggiornamento, oppure eseguite prima scripts/skills_to_plugins.py --undo.
en: To go back to version 2.3.0 or older, restore the backup made before the update, or first run scripts/skills_to_plugins.py --undo.
---
type: changed
it: Le skill incluse in AION sono in sola lettura nel pannello: si aggiornano con AION. Per adattarne una, createne una nuova con il vostro testo.
en: The skills included in AION are read-only in the panel: they are updated with AION. To adapt one, create a new skill with your text.
---
type: fixed
it: Una skill imparata dalle chat e non ancora approvata non prende più il posto di quella approvata con lo stesso nome.
en: A skill learned from chats and not approved yet no longer replaces the approved one with the same name.
---
type: changed
it: I componenti inclusi sono ora pochi plugin chiari: AION (file, documenti, grafici, memoria e automazioni) e Ricerca web, già attivi nei nuovi agenti; memoria delle query SQL, Gmail, Microsoft 365, trascrizione, geocoding e gli altri si attivano a parte.
en: The included components are now a few clear plugins: AION (files, documents, charts, memory and automations) and Web search, already on in new agents; SQL query memory, Gmail, Microsoft 365, transcription, geocoding and the others are turned on separately.
---
type: changed
it: Nuove skill di AION per creare e modificare documenti Word, Excel, PowerPoint e PDF. Sostituiscono quelle precedenti con lo stesso nome.
en: New AION skills to create and edit Word, Excel, PowerPoint and PDF documents. They replace the previous ones with the same names.
---
type: changed
it: I grafici in chat si creano da qualsiasi dato a disposizione dell'agente, senza bisogno di Prometheus.
en: Charts in the chat are made from any data the agent has, with no need for Prometheus.
---
type: upgrade
it: Prometheus, Grafana, SQL Server (mssql) e l'esecuzione di codice "code" non sono più inclusi. Dove sono in uso restano attivi, insieme all'agente che li usa; dove nessuno li usa vengono tolti e archiviati in data/retired. Per SQL Server c'è il plugin nel marketplace. L'esportazione di grafiche promozionali è stata rimossa.
en: Prometheus, Grafana, SQL Server (mssql) and the "code" execution server are no longer included. Where they are in use they stay active, together with the agent that uses them; where nobody uses them they are removed and archived in data/retired. For SQL Server there is a plugin in the marketplace. The export of promotional graphics was removed.
---
type: changed
it: La memoria delle query SQL è più semplice: l'agente cerca tra le query che hai salvato, riusa quella giusta e salva quelle che hanno funzionato. Gli agenti non cercano più nelle conversazioni passate.
en: The SQL query memory is simpler: the agent searches the queries you saved, reuses the right one and saves those that worked. Agents no longer search past conversations.

---
type: changed
it: Il codice dei vostri server MCP sta nel plugin insieme alle skill, in config/plugins, quindi entra nei backup. Potete continuare a modificarlo in mcp_servers.
en: The code of your own MCP servers is in the plugin together with the skills, in config/plugins, so it is part of the backups. You can keep editing it in mcp_servers.
---
type: upgrade
it: Il connettore Odoo, il vecchio server RAG e la skill llm_wiki non sono più inclusi. I server già installati restano al loro posto e continuano a funzionare.
en: The Odoo connector, the old RAG server and the llm_wiki skill are no longer included. The servers already installed stay in place and keep working.

---
type: upgrade
it: Il connettore Email (IMAP e SMTP) non è più incluso; per la posta ci sono i plugin Gmail e Microsoft 365. Un server email già installato resta e continua a funzionare.
en: The Email connector (IMAP and SMTP) is no longer included; for mail there are the Gmail and Microsoft 365 plugins. An email server already installed stays and keeps working.
---
type: upgrade
it: L'agente e il connettore Plane non sono più inclusi. Dove sono in uso o configurati restano e continuano a funzionare.
en: The Plane agent and connector are no longer included. Where they are in use or set up they stay and keep working.
