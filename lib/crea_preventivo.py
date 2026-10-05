import os
from datetime import datetime
from zoneinfo import ZoneInfo

from lib import genera_preventivo, notion_client, notion_props
from lib.logging_utils import get_logger
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

logger = get_logger(__name__)

VOCI_DA_LISTINO_PROPERTY = "Voci da Listino (Bozza)"
PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
PRESTAZIONE_TASK_PROPERTY = "Task"
TASK_PRESTAZIONI_PROPERTY = "Prestazioni attive"
TASK_ENTITA_PROPERTIES = ("Documento", "Corsi", "Incarichi")
ESITO_PROPERTY = "Esito Creazione"
AZIENDA_PROPERTY = "Azienda"
CAMPI_OBBLIGATORI = ("Preventivo", "Azienda", "Data Preventivo", "Scadenza Offerta", "Modalità di Pagamento")
ESITO_MAX_RIGHE = 10
ESITO_IN_CORSO = "⏳"
ESITO_OK = "✅"
ESITO_KO = "❌"
FUSO_ORARIO = ZoneInfo("Europe/Rome")


def _build_prestazione_properties(listino_page, preventivo_page_id):
    props = listino_page.get("properties", {})
    prestazione = notion_props.property_value(props.get("Prestazione")) or "Prestazione"
    descrizione = notion_props.property_value(props.get("Descrizione")) or ""
    prezzo = notion_props.property_value(props.get("Prezzo di Riferimento"))
    tipo = notion_props.property_value(props.get("Tipologia"))

    properties = {
        "Prestazione": {"title": [{"text": {"content": prestazione}}]},
        "Descrizione": {"rich_text": [{"text": {"content": descrizione}}] if descrizione else []},
        "Preventivo": {"relation": [{"id": preventivo_page_id}]},
        "Listino Prestazioni": {"relation": [{"id": listino_page["id"]}]},
    }
    if prezzo is not None:
        properties["Importo"] = {"number": prezzo}
    if tipo:
        properties["Tipo Prestazione"] = {"select": {"name": tipo}}
    return properties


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


def _archivia_prestazioni_precedenti(preventivo_page):
    archiviate = []
    for prestazione_id in notion_client.relation_ids(preventivo_page, PRESTAZIONI_DEL_PREVENTIVO_PROPERTY):
        if notion_client.is_page_trashed(prestazione_id):
            continue
        prestazione_page = notion_client.get_page(prestazione_id)
        for task_id in notion_client.relation_ids(prestazione_page, PRESTAZIONE_TASK_PROPERTY):
            _scollega_prestazione_da_task(task_id, prestazione_id)
        notion_client.archive_page(prestazione_id)
        archiviate.append(prestazione_id)
    if archiviate:
        notion_client.update_page(preventivo_page["id"], {PRESTAZIONI_DEL_PREVENTIVO_PROPERTY: {"relation": []}})
    return archiviate


def _timestamp():
    return datetime.now(FUSO_ORARIO).strftime("%d/%m/%Y %H:%M")


def _righe_esito(preventivo_page):
    testo = notion_props.property_value(preventivo_page.get("properties", {}).get(ESITO_PROPERTY)) or ""
    return [riga for riga in testo.split("\n") if riga.strip() and not riga.startswith(ESITO_IN_CORSO)]


def _scrivi_esito(page_id, righe):
    testo = "\n".join(righe)
    notion_client.update_page(
        page_id,
        {ESITO_PROPERTY: {"rich_text": [{"text": {"content": testo}}] if testo else []}},
    )


def _con_nuova_riga(righe, nuova):
    return [nuova] + righe[: ESITO_MAX_RIGHE - 1]


def _campi_mancanti(preventivo_page):
    props = preventivo_page.get("properties", {})
    mancanti = []
    for nome in CAMPI_OBBLIGATORI:
        if nome == AZIENDA_PROPERTY:
            presente = bool(notion_client.relation_ids(preventivo_page, AZIENDA_PROPERTY))
        else:
            presente = bool(notion_props.property_value(props.get(nome)))
        if not presente:
            mancanti.append(nome)
    return mancanti


def _esegui_creazione(page_id, preventivo_page, righe):
    mancanti = _campi_mancanti(preventivo_page)
    if mancanti:
        motivo = f"mancano {', '.join(mancanti)}"
        _scrivi_esito(page_id, _con_nuova_riga(righe, f"{ESITO_KO} {_timestamp()} — Preventivo non creato: {motivo}"))
        logger.info("preventivo %s non creato: %s", page_id, motivo)
        return {"ok": False, "preventivo_page_id": page_id, "error": motivo, "mancanti": mancanti}

    archiviate = _archivia_prestazioni_precedenti(preventivo_page)
    logger.info("preventivo %s: %d prestazioni precedenti archiviate", page_id, len(archiviate))

    listino_ids = notion_client.relation_ids(preventivo_page, VOCI_DA_LISTINO_PROPERTY)
    prestazioni_db_id = os.environ["PRESTAZIONI_DATABASE_ID"]

    created = []
    for listino_id in listino_ids:
        listino_page = notion_client.get_page(listino_id)
        properties = _build_prestazione_properties(listino_page, page_id)
        new_page = notion_client.create_page(prestazioni_db_id, properties)
        created.append(new_page["id"])
    logger.info("preventivo %s: %d prestazioni create", page_id, len(created))

    logger.info("preventivo %s: avvio generazione documento", page_id)
    doc_result = genera_preventivo.genera_preventivo(page_id, created)
    logger.info("preventivo %s: documento generato -> %s", page_id, doc_result["pdf_url"])

    _scrivi_esito(page_id, _con_nuova_riga(righe, f"{ESITO_OK} {_timestamp()} — Preventivo creato"))
    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "archiviate": archiviate,
        "created": created,
        "doc_url": doc_result["doc_url"],
        "pdf_url": doc_result["pdf_url"],
    }


def crea_preventivo(payload, headers):
    check_shared_secret(headers, payload)
    page_id = extract_page_id(payload)
    logger.info("crea_preventivo avviato per preventivo %s", page_id)

    preventivo_page = find_page_object(payload) or notion_client.get_page(page_id)
    righe = _righe_esito(preventivo_page)
    _scrivi_esito(page_id, [f"{ESITO_IN_CORSO} {_timestamp()} — Elaborazione in corso…"] + righe)

    try:
        return _esegui_creazione(page_id, preventivo_page, righe)
    except Exception as exc:
        logger.exception("crea_preventivo fallito per preventivo %s", page_id)
        messaggio = str(exc)[:300]
        _scrivi_esito(
            page_id,
            _con_nuova_riga(righe, f"{ESITO_KO} {_timestamp()} — Preventivo non creato: errore: {messaggio}"),
        )
        raise
