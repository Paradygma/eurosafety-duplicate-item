import os
from datetime import date, datetime

from lib import esito, genera_preventivo, notifiche, notion_client, notion_props, numerazione
from lib.logging_utils import get_logger
from lib.webhook_utils import check_shared_secret, extract_page_id

logger = get_logger(__name__)

VOCI_DA_LISTINO_PROPERTY = "Voci da Listino"
PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"
PRESTAZIONE_TASK_PROPERTY = "Task"
TASK_PRESTAZIONI_PROPERTY = "Prestazioni attive"
TASK_ENTITA_PROPERTIES = ("Documento", "Corsi", "Incarichi")
ESITO_PROPERTY = "Esito PREVENTIVO"
AZIENDA_PROPERTY = "Azienda"
TITOLO_PROPERTY = "Preventivo"
DATA_PREVENTIVO_PROPERTY = "Data Preventivo"
SCADENZA_OFFERTA_PROPERTY = "Scadenza Offerta"
# Data Preventivo non è obbligatoria: se manca la imposta _allinea_date_a_oggi.
CAMPI_OBBLIGATORI = (
    "Azienda",
    SCADENZA_OFFERTA_PROPERTY,
    "Modalità di Pagamento",
    VOCI_DA_LISTINO_PROPERTY,
)
CAMPI_RELAZIONE = (AZIENDA_PROPERTY, VOCI_DA_LISTINO_PROPERTY)
ETICHETTE_MANCANTI = {VOCI_DA_LISTINO_PROPERTY: f"almeno una voce in {VOCI_DA_LISTINO_PROPERTY}"}


def _build_prestazione_properties(listino_page, preventivo_page_id):
    props = listino_page.get("properties", {})
    prestazione = notion_props.property_value(props.get("Prestazione")) or "Prestazione"
    descrizione = notion_props.property_value(props.get("Descrizione")) or ""
    prezzo = notion_props.property_value(props.get("Prezzo di Riferimento"))
    tipo = notion_props.property_value(props.get("Tipologia"))
    tipo_prestazione = notion_props.property_value(props.get("Tipo Prestazione"))

    properties = {
        "Prestazione": {"title": [{"text": {"content": prestazione}}]},
        "Descrizione": {"rich_text": [{"text": {"content": descrizione}}] if descrizione else []},
        "Preventivo": {"relation": [{"id": preventivo_page_id}]},
        "Listino Prestazioni": {"relation": [{"id": listino_page["id"]}]},
    }
    if prezzo is not None:
        properties["Importo"] = {"number": prezzo}
    if tipo:
        properties["Tipologia"] = {"select": {"name": tipo}}
    if tipo_prestazione:
        properties["Tipo Prestazione"] = {"select": {"name": tipo_prestazione}}
    return properties


def _campi_mancanti(preventivo_page):
    props = preventivo_page.get("properties", {})
    mancanti = []
    for nome in CAMPI_OBBLIGATORI:
        if nome in CAMPI_RELAZIONE:
            presente = bool(notion_client.relation_ids(preventivo_page, nome))
        else:
            presente = bool(notion_props.property_value(props.get(nome)))
        if not presente:
            mancanti.append(nome)
    return mancanti


def _data(valore):
    return date.fromisoformat(valore[:10]) if valore else None


def _allinea_date_a_oggi(page_id, preventivo_page):
    """Porta Data Preventivo al giorno in cui è stato premuto il pulsante. Scadenza
    Offerta si sposta dello stesso scarto, così la durata dell'offerta resta quella
    impostata; se Data Preventivo era vuota non c'è scarto e la scadenza resta com'è."""
    props = preventivo_page.get("properties", {})
    oggi = datetime.now(numerazione.FUSO_ORARIO).date()
    data = _data(notion_props.property_value(props.get(DATA_PREVENTIVO_PROPERTY)))
    if data == oggi:
        return
    aggiornamenti = {DATA_PREVENTIVO_PROPERTY: {"date": {"start": oggi.isoformat()}}}
    scadenza = _data(notion_props.property_value(props.get(SCADENZA_OFFERTA_PROPERTY)))
    if data and scadenza:
        aggiornamenti[SCADENZA_OFFERTA_PROPERTY] = {"date": {"start": (scadenza + (oggi - data)).isoformat()}}
    notion_client.update_page(page_id, aggiornamenti)
    logger.info("preventivo %s: date allineate a oggi (%s): %s", page_id, oggi, aggiornamenti)


def _scollega_prestazione_da_task(task_id, prestazione_id):
    if notion_client.is_page_trashed(task_id):
        return
    task_page = notion_client.get_page(task_id)
    restanti = [
        id_ for id_ in notion_client.relation_ids(task_page, TASK_PRESTAZIONI_PROPERTY) if id_ != prestazione_id
    ]
    if restanti:
        notion_client.update_page(task_id, {TASK_PRESTAZIONI_PROPERTY: {"relation": [{"id": id_} for id_ in restanti]}})
        return
    for property_name in TASK_ENTITA_PROPERTIES:
        for entita_id in notion_client.relation_ids(task_page, property_name):
            if not notion_client.is_page_trashed(entita_id):
                notion_client.archive_page(entita_id)
    notion_client.archive_page(task_id)


def _archivia_prestazione(prestazione_id):
    prestazione_page = notion_client.get_page(prestazione_id)
    for task_id in notion_client.relation_ids(prestazione_page, PRESTAZIONE_TASK_PROPERTY):
        _scollega_prestazione_da_task(task_id, prestazione_id)
    notion_client.archive_page(prestazione_id)


def _sincronizza_prestazioni(preventivo_page, listino_ids):
    """Archivia solo le Prestazioni generate da voci di listino non più in bozza.
    Restituisce (ids mantenute, ids archiviate, ids listino già coperti)."""
    listino_in_bozza = set(listino_ids)
    mantenute = []
    archiviate = []
    coperte = set()
    for prestazione_id in notion_client.relation_ids(preventivo_page, PRESTAZIONI_DEL_PREVENTIVO_PROPERTY):
        if notion_client.is_page_trashed(prestazione_id):
            continue
        listino_legate = notion_client.relation_ids(
            notion_client.get_page(prestazione_id), LISTINO_PRESTAZIONI_PROPERTY
        )
        if not listino_legate or set(listino_legate) & listino_in_bozza:
            mantenute.append(prestazione_id)
            coperte.update(set(listino_legate) & listino_in_bozza)
            continue
        _archivia_prestazione(prestazione_id)
        archiviate.append(prestazione_id)
    return mantenute, archiviate, coperte


def _esegui_creazione(page_id, preventivo_page, righe):
    mancanti = _campi_mancanti(preventivo_page)
    if mancanti:
        motivo = f"campi obbligatori mancanti: {', '.join(ETICHETTE_MANCANTI.get(nome, nome) for nome in mancanti)}"
        esito.scrivi(
            page_id, ESITO_PROPERTY, esito.con_nuova_riga(righe, esito.riga(esito.KO, f"Preventivo non creato: {motivo}"))
        )
        logger.info("preventivo %s non creato: %s", page_id, motivo)
        return {"ok": False, "preventivo_page_id": page_id, "error": motivo, "mancanti": mancanti}

    _allinea_date_a_oggi(page_id, preventivo_page)
    numerazione.assegna_numero(page_id, TITOLO_PROPERTY, "PRV")
    preventivo_page = notion_client.get_page(page_id)

    listino_ids = notion_client.relation_ids(preventivo_page, VOCI_DA_LISTINO_PROPERTY)
    mantenute, archiviate, coperte = _sincronizza_prestazioni(preventivo_page, listino_ids)
    logger.info(
        "preventivo %s: %d prestazioni mantenute, %d archiviate",
        page_id,
        len(mantenute),
        len(archiviate),
    )
    if archiviate:
        notion_client.update_page(page_id, {PRESTAZIONI_DEL_PREVENTIVO_PROPERTY: {"relation": [{"id": id_} for id_ in mantenute]}})

    prestazioni_db_id = os.environ["PRESTAZIONI_DATABASE_ID"]
    created = []
    for listino_id in listino_ids:
        if listino_id in coperte:
            continue
        listino_page = notion_client.get_page(listino_id)
        properties = _build_prestazione_properties(listino_page, page_id)
        new_page = notion_client.create_page(prestazioni_db_id, properties)
        created.append(new_page["id"])
    logger.info("preventivo %s: %d prestazioni create", page_id, len(created))

    logger.info("preventivo %s: avvio generazione documento", page_id)
    doc_result = genera_preventivo.genera_preventivo(page_id, mantenute + created)
    logger.info("preventivo %s: documento generato -> %s", page_id, doc_result["pdf_url"])

    esito.scrivi(page_id, ESITO_PROPERTY, esito.con_nuova_riga(righe, esito.riga(esito.OK, "Preventivo creato")))
    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "archiviate": archiviate,
        "mantenute": mantenute,
        "created": created,
        "titolo": notion_props.property_value(preventivo_page.get("properties", {}).get(TITOLO_PROPERTY)),
        "doc_url": doc_result["doc_url"],
        "pdf_url": doc_result["pdf_url"],
    }


def _notifica_esito(page_id, user_id, result):
    if not result.get("ok"):
        notifiche.notifica(page_id, user_id, notifiche.KO, [f"Preventivo non creato: {result['error']}."])
        return
    n_prestazioni = len(result["mantenute"]) + len(result["created"])
    titolo = f" {result['titolo']}" if result["titolo"] else ""
    notifiche.notifica(
        page_id,
        user_id,
        notifiche.OK,
        [
            f"Preventivo{titolo} creato con {n_prestazioni} prestazioni. ",
            notifiche.testo("Apri il PDF", result["pdf_url"]),
        ],
    )


def crea_preventivo(payload, headers):
    check_shared_secret(headers, payload)
    page_id = extract_page_id(payload)
    logger.info("crea_preventivo avviato per preventivo %s", page_id)

    preventivo_page = notion_client.get_page(page_id)
    user_id = notifiche.utente_che_ha_premuto(payload, preventivo_page)
    righe = esito.righe(preventivo_page, ESITO_PROPERTY)
    esito.scrivi(page_id, ESITO_PROPERTY, [esito.riga(esito.IN_CORSO, "Elaborazione in corso…")] + righe)

    try:
        result = _esegui_creazione(page_id, preventivo_page, righe)
    except Exception as exc:
        logger.exception("crea_preventivo fallito per preventivo %s", page_id)
        messaggio = str(exc)[:300]
        esito.scrivi(
            page_id,
            ESITO_PROPERTY,
            esito.con_nuova_riga(righe, esito.riga(esito.KO, f"Preventivo non creato: errore: {messaggio}")),
        )
        notifiche.notifica(
            page_id, user_id, notifiche.KO, [f"Preventivo non creato per un errore imprevisto: {messaggio}"]
        )
        raise
    _notifica_esito(page_id, user_id, result)
    return result
