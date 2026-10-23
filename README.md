# Crea Preventivo - EUROSAFETY

Automazione Notion: bottone su una pagina "Preventivo" → webhook → Vercel (Python) → per ogni voce collegata in **"Voci da Listino"**, crea una riga reale nel database **Prestazioni**, collegata al preventivo e alla voce di listino d'origine.

## Flusso

1. In Notion, sulla pagina Preventivo, si selezionano voci del listino nella relation **Voci da Listino**.
2. Si preme il bottone (automazione "Send webhook") → POST a `/api/crea_preventivo`.
   - Prima di tutto vengono verificati i campi obbligatori: `Azienda`, `Scadenza Offerta`, `Modalità di Pagamento` e **almeno una voce** in `Voci da Listino` (evita preventivi a zero euro). Se ne manca anche uno, il preventivo non viene creato né numerato e in `Esito PREVENTIVO` compare l'elenco di cosa manca. Ogni esecuzione aggiunge una riga in cima a `Esito PREVENTIVO` (ultime 10).
   - Se i campi ci sono, `Data Preventivo` viene portata alla data in cui è stato premuto il bottone (fuso Europe/Rome) e `Scadenza Offerta` viene spostata dello stesso numero di giorni, così la durata dell'offerta resta invariata. Se `Data Preventivo` era vuota viene impostata a oggi e `Scadenza Offerta` resta com'è.
3. L'endpoint legge il Preventivo, itera le voci di listino collegate:
   - se **questo stesso Preventivo** ha già una prestazione **non cestinata** collegata a quella voce di listino, viene **saltata** (idempotenza: rilanciare il bottone non duplica righe già create per lo stesso preventivo; se la prestazione collegata è stata cestinata, viene ricreata). La stessa voce di listino può invece essere riusata liberamente su preventivi diversi — il controllo è sempre relativo al preventivo corrente, non globale sulla voce di listino.
   - altrimenti crea una pagina in Prestazioni con:
     - `Prestazione` = titolo copiato dalla voce di listino
     - `Descrizione` = descrizione copiata
     - `Importo` = Prezzo di Riferimento del listino (valore di partenza, modificabile dopo)
     - `Tipologia` = Tipologia del listino
     - `Tipo Prestazione` = Tipo Prestazione del listino (stesse opzioni e colori della select del Listino)
     - `Preventivo` = relation verso la pagina Preventivo
     - `Listino Prestazioni` = relation verso la voce di listino (popola in automatico, essendo relation a due vie, anche "Prestazioni" lato Listino)
4. Risposta JSON con id delle pagine create e delle voci saltate.

## Automazione 2: Avvia Progetto

Bottone su una pagina "Preventivo" → webhook → Vercel (Python) → crea il Progetto e, per ogni **Prestazione reale** già collegata al Preventivo (non cestinata), crea una Task e — in base alla `Tipologia` della voce di Listino da cui deriva — un Documento, un Corso o un Incarico collegati sia al Progetto che alla Task.

### Flusso

1. In Notion, sulla pagina Preventivo, si preme il bottone **"Avvia Progetto"** (automazione "Send webhook") → POST a `/api/avvia_progetto`.
2. L'endpoint legge il Preventivo e crea una pagina in **Progetti** con:
   - `Progetto` = titolo copiato dal Preventivo
   - `Preventivi` = relation verso il Preventivo (popola in automatico anche `Progetto` lato Preventivo, essendo relation a due vie)
   - `Azienda` = copiata dal Preventivo, se presente
   - `Stato` = `In Corso`
   - `Data Inizio` = data odierna
3. Per ogni pagina in `Preventivo.Prestazioni` non cestinata, crea una pagina in **Task** con:
   - `Task` = titolo copiato dalla Prestazione
   - `Progetto` = relation verso il Progetto appena creato
   - `Data Scadenza` = data odierna + 35 giorni
   - `Stato` = `Da fare`
   - `Tipo Task` = `Documento`/`Corso`/`Incarico`/`Sopralluogo` in base alla `Tipologia` della voce di Listino collegata alla Prestazione (vuoto se la Prestazione non ha voce di Listino)
4. In base alla stessa `Tipologia` (letta da `Prestazione.Listino Prestazioni → Tipologia`), crea una pagina collegata sia al Progetto che alla Task appena creata:
   - `Documento` → nuova pagina in **Documenti** (`Documento`, `Progetto`, `Task`, `Tipo Documento` = `Tipo Prestazione` della voce di Listino)
   - `Corso` → nuova pagina in **Corsi** (`Corso`, `Progetto`, `Task`, `Tipo Corso` = `Tipo Prestazione` della voce di Listino)
   - `Incarico` → nuova pagina in **Incarichi** (`Incarico`, `Progetto`, `Task`, `Data Scadenza` = stessa data di scadenza della Task, `Tipo Incarico` = `Tipo Prestazione` della voce di Listino)
   - `Sopralluogo` → nuova pagina in **Sopralluoghi** (`Sopralluogo`, `Progetto`, `Data Sopralluogo` = oggi + 6 mesi, `Stato` = `Programmato`, `Tipo Sopralluogo` = `Tipo Prestazione` della voce di Listino)
   - `Tipo Documento`/`Tipo Corso`/`Tipo Incarico`/`Tipo Sopralluogo` restano select modificabili a mano: il valore del Listino viene copiato 1:1 (se l'opzione non esiste, Notion la aggiunge); vuoto se il Listino non ha `Tipo Prestazione`
   - se la Prestazione non ha una voce di Listino collegata (o senza Tipologia), viene creata solo la Task, senza entità aggiuntiva.
5. Risposta JSON con id del Progetto, delle Task/entità create e delle Prestazioni saltate (cestinate).

**Doppio click:** il bottone si può premere più volte senza duplicare nulla. Se il Preventivo ha già un Progetto (non cestinato) viene riusato, e le Prestazioni che hanno già una Task in quel Progetto vengono saltate: si creano solo le Prestazioni aggiunte dopo.

**Esito PROGETTO:** ogni esecuzione aggiunge una riga in cima al campo `Esito PROGETTO` del Preventivo (ultime 10), con lo stesso testo del commento di notifica:
- `✅ … Progetto PRG - N/YY avviato: create …` alla prima creazione
- `ℹ️ … Progetto già creato per questo preventivo: PRG - N/YY. Nessuna nuova prestazione da avviare.` se non c'è nulla di nuovo
- `✅ … Progetto già esistente PRG - N/YY: aggiunte …` se sono state aggiunte Prestazioni nuove
- `❌ … Progetto non avviato: errore: …` in caso di errore

## Notifiche

Alla fine di ogni automazione (Crea Preventivo e Avvia Progetto), sia in caso di successo che di errore, il backend aggiunge un **commento sulla pagina del Preventivo** che menziona chi ha premuto il bottone: Notion gli invia la notifica. L'utente è letto da `source.user_id` del webhook; se manca, viene menzionato chi ha creato la pagina. La notifica è best effort: se il commento non può essere scritto, l'automazione non fallisce (l'errore finisce solo nei log). Richiede la capability **Insert comments** sull'integrazione Notion.

## Setup

### 1. Notion

- Crea (o riusa) una **internal integration** → copia il token come `NOTION_TOKEN`. Capabilities: Read/Update/Insert content e **Insert comments** (per le notifiche).
- Condividi con l'integrazione i database: **Listino Prestazioni Standard**, **Prestazioni**, **Preventivi**, **Progetti**, **Task**, **Documenti**, **Corsi**, **Incarichi** — tutti EUROSAFETY.
- Sul database Preventivi:
  - bottone **"Crea / Aggiorna Preventivo"** (Send webhook) → `https://<progetto>.vercel.app/api/crea_preventivo`, body `{"page_id": "{{Page ID}}", "secret": "<WEBHOOK_SHARED_SECRET>"}`
  - bottone **"Avvia Progetto"** (già presente come property Button sul database, azione da configurare) → **Send webhook** verso `https://<progetto>.vercel.app/api/avvia_progetto`, stesso body JSON

### 2. Vercel

```
vercel link
vercel env add NOTION_TOKEN
vercel env add PRESTAZIONI_DATABASE_ID
vercel env add PROGETTI_DATABASE_ID
vercel env add TASK_DATABASE_ID
vercel env add DOCUMENTI_DATABASE_ID
vercel env add CORSI_DATABASE_ID
vercel env add INCARICHI_DATABASE_ID
vercel env add WEBHOOK_SHARED_SECRET   # opzionale
vercel deploy
```

## Note

- Il runtime Python di Vercel usato da questo progetto espone **un solo entrypoint per l'intero progetto** ([tool.vercel] in `pyproject.toml`, attualmente `api.index:handler`), non un file = una function come in Node. Entrambi gli endpoint sono quindi serviti da un unico handler in `api/index.py` che smista in base a `self.path` verso `lib/crea_preventivo.py` e `lib/avvia_progetto.py`. Se in futuro serve un terzo endpoint, va aggiunta la logica in `lib/` e una nuova voce in `ROUTES` dentro `api/index.py` — **non** un nuovo file in `api/` con la sua classe `handler`, altrimenti il build fallisce ("No python entrypoint found... found potential entrypoints").
- Gli endpoint usano l'API REST di Notion (`requests`), versione `2022-06-28`, stesso approccio del webhook "genera preventivo" esistente nel progetto `generaPreventivoITE` (non toccato da questo repo).
- `WEBHOOK_SHARED_SECRET` viene verificato sia da header `X-Webhook-Secret` sia dal campo `secret` nel body JSON (Notion non permette header custom sui bottoni "Send webhook", solo body).
- Nessun limite sul numero di prestazioni collegabili a un preventivo.
- Il bottone "Crea / Aggiorna Preventivo" può essere premuto più volte in sicurezza: le voci già trasformate vengono saltate. Il bottone "Avvia Progetto" no (vedi sopra).
