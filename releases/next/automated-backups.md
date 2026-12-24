type: added
highlight: true
it: Backup automatici cifrati e incrementali, su cartella del server o su archivio compatibile S3. Sono disattivati finché un super-amministratore non li abilita da Admin → Backup.
en: Automatic encrypted, incremental backups to a folder on the server or to S3-compatible storage. They stay off until a super-admin enables them from Admin → Backup.
---
type: added
it: Ripristino da riga di comando di un backup, completo di database, configurazione e file delle chat.
en: Restore a backup from the command line, including the database, configuration and chat files.
---
type: changed
it: Prima di un aggiornamento viene creato anche un archivio cifrato dei dati; se il backup non riesce, l'aggiornamento si ferma.
en: An encrypted archive of your data is now also created before an update; if the backup fails, the update stops.
---
type: upgrade
it: Conserva fuori dal server la password dei backup e il file .env; senza la chiave un backup cifrato non si può ripristinare.
en: Keep the backup password and the .env file somewhere outside the server; without the key an encrypted backup cannot be restored.
