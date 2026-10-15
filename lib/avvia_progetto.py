import calendar
import os
from datetime import date, timedelta

from lib import esito, notifiche, notion_client, notion_props, numerazione
from lib.logging_utils import get_logger
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

logger = get_logger(__name__)

PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
AZIENDA_PROPERTY = "Azienda"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"
PROGETTO_DEL_PREVENTIVO_PROPERTY = "Progetto"
TASK_PROGETTO_PROPERTY = "Progetto"
PRESTAZIONE_TASK_PROPERTY = "Task"
TASK_PRESTAZIONI_PROPERTY = "Prestazioni attive"
PROGETTO_TITOLO_PROPERTY = "Progetto"
ESITO_PROPERTY = "Esito PROGETTO"
TASK_DUE_DAYS = 35
SOPRALLUOGO_DUE_MONTHS = 6
TIPOLOGIA_SOPRALLUOGO = "Sopralluogo"
# Proprietà select che eredita il "Tipo Prestazione" della voce di Listino,
# per ciascuna entità collegata (resta modificabile a mano in Notion).
TIPO_PRESTAZIONE_TARGET_PROPERTY = {
    "Documento": "Tipo Documento",
    "Corso": "Tipo Corso",
    "Incarico": "Tipo Incarico",
}
TIPO_SOPRALLUOGO_PROPERTY = "Tipo Sopralluogo"

# La Tipologia della voce di Listino ("Documento"/"Corso"/"Incarico"/"Sopralluogo")
# decide sia il Tipo Task della Task sia quale entità collegata creare.
TIPOLOGIA_TO_TIPO_ATTIVITA = {
    "Documento": "Documento",
    "Corso": "Corso",
    "Incarico": "Incarico",
    TIPOLOGIA_SOPRALLUOGO: "Sopralluogo",
}


def _add_months(base_date, months):
    month_index = base_date.month - 1 + months
    year = base_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return base_date.replace(year=year, month=month, day=day)


def _relation_property(ids):
    return {"relation": [{"id": rid} for rid in ids]}


def _build_progetto_properties(preventivo_page, preventivo_page_id):
    props = preventivo_page.get("properties", {})
    nome = notion_props.property_value(props.get("Preventivo")) or "Progetto"
    azienda_ids = notion_client.relation_ids(preventivo_page, AZIENDA_PROPERTY)

    properties = {
        "Progetto": {"title": [{"text": {"content": nome}}]},
        "Preventivi": _relation_property([preventivo_page_id]),
        "Stato": {"status": {"name": "In Corso"}},
        "Data Inizio": {"date": {"start": date.today().isoformat()}},
    }
    if azienda_ids:
        properties["Azienda"] = _relation_property(azienda_ids)
    return properties


def _build_task_properties(prestazione_id, prestazione_title, progetto_page_id, scadenza_iso, tipologia, importo):
    properties = {
        "Task": {"title": [{"text": {"content": prestazione_title}}]},
        "Progetto": _relation_property([progetto_page_id]),
        TASK_PRESTAZIONI_PROPERTY: _relation_property([prestazione_id]),
        "Data Scadenza": {"date": {"start": scadenza_iso}},
        "Stato": {"status": {"name": "Da fare"}},
    }
    tipo_attivita = TIPOLOGIA_TO_TIPO_ATTIVITA.get(tipologia)
    if tipo_attivita:
        properties["Tipo Task"] = {"select": {"name": tipo_attivita}}
    if importo is not None:
        properties["Importo"] = {"number": importo}
    return properties


def _prestazione_gia_processata(prestazione_page, progetto_page_id):
    """True se questa Prestazione ha già una Task collegata (non nel cestino) al
    Progetto corrente: se il vecchio Progetto è stato cancellato e se ne è
    creato uno nuovo, le vecchie Task restano ma non contano più come 'già
    processate' per il nuovo Progetto (Notion non le cancella a cascata)."""
    task_ids = notion_client.relation_ids(prestazione_page, PRESTAZIONE_TASK_PROPERTY)
    for task_id in task_ids:
        if notion_client.is_page_trashed(task_id):
            continue
        task_page = notion_client.get_page(task_id)
        if progetto_page_id in notion_client.relation_ids(task_page, TASK_PROGETTO_PROPERTY):
            return True
    return False


def _progetto_esistente(preventivo_page):
    """Id del primo Progetto non cestinato già collegato a questo Preventivo,
    se esiste (per riusarlo invece di crearne uno nuovo ad ogni click)."""
    for progetto_id in notion_client.relation_ids(preventivo_page, PROGETTO_DEL_PREVENTIVO_PROPERTY):
        if not notion_client.is_page_trashed(progetto_id):
            return progetto_id
    return None


def _create_entita_collegata(tipologia, tipo_prestazione, titolo, progetto_page_id, task_page_id, scadenza_iso):
    """Crea il Documento/Corso/Incarico che deriva dalla Prestazione, collegato sia
    al Progetto che alla Task appena creata (relation a due vie su ciascun database:
    Documenti.Task / Corsi.Task / Incarichi.Task popolano in automatico la Task)."""
    if tipologia == "Documento":
        database_id = os.environ["DOCUMENTI_DATABASE_ID"]
        properties = {
            "Documento": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
        }
    elif tipologia == "Corso":
        database_id = os.environ["CORSI_DATABASE_ID"]
        properties = {
            "Corso": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
        }
    elif tipologia == "Incarico":
        database_id = os.environ["INCARICHI_DATABASE_ID"]
        properties = {
            "Incarico": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
            "Data Scadenza": {"date": {"start": scadenza_iso}},
        }
    else:
        return None

    tipo_property = TIPO_PRESTAZIONE_TARGET_PROPERTY.get(tipologia)
    if tipo_property and tipo_prestazione:
        properties[tipo_property] = {"select": {"name": tipo_prestazione}}

    new_page = notion_client.create_page(database_id, properties)
    return new_page["id"]


def _create_sopralluogo(titolo, tipo_prestazione, progetto_page_id, data_sopralluogo_iso):
    """Crea il Sopralluogo che deriva da una Prestazione la cui voce di Listino
    ha Tipologia = 'Sopralluogo', con data fissata a SOPRALLUOGO_DUE_MONTHS mesi
    dopo la generazione del progetto."""
    database_id = os.environ["SOPRALLUOGHI_DATABASE_ID"]
    properties = {
        "Sopralluogo": {"title": [{"text": {"content": titolo}}]},
        "Progetto": _relation_property([progetto_page_id]),
        "Data Sopralluogo": {"date": {"start": data_sopralluogo_iso}},
        "Stato": {"select": {"name": "Programmato"}},
    }
    if tipo_prestazione:
        properties[TIPO_SOPRALLUOGO_PROPERTY] = {"select": {"name": tipo_prestazione}}

    new_page = notion_client.create_page(database_id, properties)
    return new_page["id"]


def _esegui_avvio(page_id, preventivo_page):
    progetti_db_id = os.environ["PROGETTI_DATABASE_ID"]
    task_db_id = os.environ["TASK_DATABASE_ID"]

    azienda_ids = notion_client.relation_ids(preventivo_page, AZIENDA_PROPERTY)

    progetto_page_id = _progetto_esistente(preventivo_page)
    progetto_nuovo = not progetto_page_id
    if progetto_page_id:
        logger.info("preventivo %s: riuso progetto esistente %s", page_id, progetto_page_id)
    else:
        progetto_properties = _build_progetto_properties(preventivo_page, page_id)
        progetto_page = notion_client.create_page(progetti_db_id, progetto_properties)
        progetto_page_id = progetto_page["id"]
        numerazione.assegna_numero(progetto_page_id, PROGETTO_TITOLO_PROPERTY, "PRG")
        logger.info("preventivo %s: creato progetto %s", page_id, progetto_page_id)

    scadenza_iso = (date.today() + timedelta(days=TASK_DUE_DAYS)).isoformat()
    sopralluogo_iso = _add_months(date.today(), SOPRALLUOGO_DUE_MONTHS).isoformat()
    prestazione_ids = notion_client.relation_ids(preventivo_page, PRESTAZIONI_DEL_PREVENTIVO_PROPERTY)
    logger.info("preventivo %s: %d prestazioni da processare", page_id, len(prestazione_ids))

    tasks_created = []
    entita_create = []
    sopralluoghi_create = []
    prestazioni_saltate = []
    prestazioni_gia_processate = []

    for prestazione_id in prestazione_ids:
        if notion_client.is_page_trashed(prestazione_id):
            logger.info("prestazione %s è nel cestino, saltata", prestazione_id)
            prestazioni_saltate.append(prestazione_id)
            continue

        prestazione_page = notion_client.get_page(prestazione_id)

        if _prestazione_gia_processata(prestazione_page, progetto_page_id):
            logger.info("prestazione %s già processata per questo progetto, saltata", prestazione_id)
            prestazioni_gia_processate.append(prestazione_id)
            continue

        prestazione_props = prestazione_page.get("properties", {})
        prestazione_title = notion_props.property_value(prestazione_props.get("Prestazione")) or "Prestazione"
        prestazione_importo = notion_props.property_value(prestazione_props.get("Importo"))

        listino_ids = notion_client.relation_ids(prestazione_page, LISTINO_PRESTAZIONI_PROPERTY)
        tipologia = None
        tipo_prestazione = None
        if listino_ids:
            listino_props = notion_client.get_page(listino_ids[0]).get("properties", {})
            tipologia = notion_props.property_value(listino_props.get("Tipologia"))
            tipo_prestazione = notion_props.property_value(listino_props.get("Tipo Prestazione"))
        is_sopralluogo = tipologia == TIPOLOGIA_SOPRALLUOGO

        task_properties = _build_task_properties(
            prestazione_id,
            prestazione_title,
            progetto_page_id,
            scadenza_iso,
            tipologia,
            prestazione_importo,
        )
        task_page = notion_client.create_page(task_db_id, task_properties)
        tasks_created.append(task_page["id"])

        entita_id = _create_entita_collegata(
            tipologia, tipo_prestazione, prestazione_title, progetto_page_id, task_page["id"], scadenza_iso
        )
        if entita_id:
            entita_create.append(entita_id)

        sopralluogo_id = None
        if is_sopralluogo:
            sopralluogo_id = _create_sopralluogo(prestazione_title, tipo_prestazione, progetto_page_id, sopralluogo_iso)
            sopralluoghi_create.append(sopralluogo_id)

        logger.info(
            "prestazione %s (%s): creata task %s, entità collegata %s, sopralluogo %s",
            prestazione_id,
            tipologia,
            task_page["id"],
            entita_id,
            sopralluogo_id,
        )

    logger.info(
        "preventivo %s: completato, %d task create, %d entità create, %d sopralluoghi creati, "
        "%d prestazioni già processate, %d prestazioni saltate",
        page_id,
        len(tasks_created),
        len(entita_create),
        len(sopralluoghi_create),
        len(prestazioni_gia_processate),
        len(prestazioni_saltate),
    )

    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "progetto_page_id": progetto_page_id,
        "progetto_nuovo": progetto_nuovo,
        "progetto_titolo": notion_props.property_value(
            notion_client.get_page(progetto_page_id).get("properties", {}).get(PROGETTO_TITOLO_PROPERTY)
        )
        or "Progetto",
        "tasks_created": tasks_created,
        "entita_create": entita_create,
        "sopralluoghi_create": sopralluoghi_create,
        "prestazioni_gia_processate": prestazioni_gia_processate,
        "prestazioni_saltate": prestazioni_saltate,
    }


def _conteggi(result):
    conteggi = [f"{len(result['tasks_created'])} task"]
    if result["entita_create"]:
        conteggi.append(f"{len(result['entita_create'])} tra documenti, corsi e incarichi")
    if result["sopralluoghi_create"]:
        conteggi.append(f"{len(result['sopralluoghi_create'])} sopralluoghi")
    return ", ".join(conteggi)


def _messaggio_successo(result):
    """(icona, testo prima del progetto, testo dopo il progetto): condiviso tra
    commento (con il progetto come menzione) ed Esito PROGETTO (con il titolo)."""
    if result["progetto_nuovo"]:
        return esito.OK, "Progetto ", f" avviato: create {_conteggi(result)}."
    if not result["tasks_created"]:
        return esito.INFO, "Progetto già creato per questo preventivo: ", ". Nessuna nuova prestazione da avviare."
    return esito.OK, "Progetto già esistente ", f": aggiunte {_conteggi(result)}."


def _notifica_successo(page_id, user_id, result, righe):
    icona, prima, dopo = _messaggio_successo(result)
    esito.scrivi(
        page_id,
        ESITO_PROPERTY,
        esito.con_nuova_riga(righe, esito.riga(icona, f"{prima}{result['progetto_titolo']}{dopo}")),
    )
    notifiche.notifica(page_id, user_id, icona, [prima, notifiche.pagina(result["progetto_page_id"]), dopo])


def avvia_progetto(payload, headers):
    check_shared_secret(headers, payload)
    page_id = extract_page_id(payload)
    logger.info("avvia_progetto avviato per preventivo %s", page_id)

    preventivo_page = find_page_object(payload) or notion_client.get_page(page_id)
    user_id = notifiche.utente_che_ha_premuto(payload, preventivo_page)
    # Lo storico si legge dalla pagina aggiornata: il payload del webhook può essere datato.
    righe = esito.righe(notion_client.get_page(page_id), ESITO_PROPERTY)
    esito.scrivi(page_id, ESITO_PROPERTY, [esito.riga(esito.IN_CORSO, "Avvio progetto in corso…")] + righe)

    try:
        result = _esegui_avvio(page_id, preventivo_page)
    except Exception as exc:
        logger.exception("avvia_progetto fallito per preventivo %s", page_id)
        messaggio = str(exc)[:300]
        esito.scrivi(
            page_id,
            ESITO_PROPERTY,
            esito.con_nuova_riga(righe, esito.riga(esito.KO, f"Progetto non avviato: errore: {messaggio}")),
        )
        notifiche.notifica(page_id, user_id, notifiche.KO, [f"Progetto non avviato per un errore imprevisto: {messaggio}"])
        raise
    _notifica_successo(page_id, user_id, result, righe)
    return result
