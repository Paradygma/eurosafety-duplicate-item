# Duplica Prestazioni - EUROSAFETY

Automazione Notion: bottone su una pagina "Preventivo" → webhook → Vercel (Python) → per ogni voce collegata in **"Voci da Listino (Bozza)"**, crea una riga reale nel database **Prestazioni**, collegata al preventivo e alla voce di listino d'origine.

## Flusso

1. In Notion, sulla pagina Preventivo, si selezionano voci del listino nella relation **Voci da Listino (Bozza)**.
2. Si preme il bottone (automazione "Send webhook") → POST a `/api/duplica_prestazioni`.
3. L'endpoint legge il Preventivo, itera le voci di listino collegate:
   - se **questo stesso Preventivo** ha già una prestazione **non cestinata** collegata a quella voce di listino, viene **saltata** (idempotenza: rilanciare il bottone non duplica righe già create per lo stesso preventivo; se la prestazione collegata è stata cestinata, viene ricreata). La stessa voce di listino può invece essere riusata liberamente su preventivi diversi — il controllo è sempre relativo al preventivo corrente, non globale sulla voce di listino.
   - altrimenti crea una pagina in Prestazioni con:
     - `Prestazione` = titolo copiato dalla voce di listino
     - `Descrizione` = descrizione copiata
     - `Importo` = Prezzo di Riferimento del listino (valore di partenza, modificabile dopo)
     - `Tipo Prestazione` = Tipo del listino
     - `Stato` = `Bozza`
     - `Preventivo` = relation verso la pagina Preventivo
     - `Listino Prestazioni` = relation verso la voce di listino (popola in automatico, essendo relation a due vie, anche "Prestazioni" lato Listino)
4. Risposta JSON con id delle pagine create e delle voci saltate.

## Setup

### 1. Notion

- Crea (o riusa) una **internal integration** → copia il token come `NOTION_TOKEN`.
- Condividi con l'integrazione sia il database **"📋 Listino Prestazioni Standard - EUROSAFETY"** che **"🧾 Prestazioni - EUROSAFETY"** che **"📄 Preventivi - EUROSAFETY"**.
- Sul database Preventivi, aggiungi un bottone (property di tipo Button) — es. **"Trasforma in Prestazioni"** — con azione **Send webhook**:
  - URL: `https://<progetto>.vercel.app/api/duplica_prestazioni`
  - Body JSON: `{"page_id": "{{Page ID}}", "secret": "<WEBHOOK_SHARED_SECRET>"}`

### 2. Vercel

```
vercel link
vercel env add NOTION_TOKEN
vercel env add PRESTAZIONI_DATABASE_ID
vercel env add WEBHOOK_SHARED_SECRET   # opzionale
vercel deploy
```

## Note

- L'endpoint usa l'API REST di Notion (`requests`), versione `2022-06-28`, stesso approccio del webhook "genera preventivo" esistente nel progetto `generaPreventivoITE` (non toccato da questo repo).
- `WEBHOOK_SHARED_SECRET` viene verificato sia da header `X-Webhook-Secret` sia dal campo `secret` nel body JSON (Notion non permette header custom sui bottoni "Send webhook", solo body).
- Nessun limite sul numero di prestazioni collegabili a un preventivo.
- Il bottone può essere premuto più volte in sicurezza: le voci già trasformate vengono saltate.
