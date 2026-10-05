import os
from datetime import datetime
from zoneinfo import ZoneInfo

from lib import genera_preventivo, notion_client, notion_props
from lib.logging_utils import get_logger
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

logger = get_logger(__name__)

VOCI_DA_LISTINO_PROPERTY = "Voci da Listino (Bozza)"
PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"
PRESTAZIONE_TASK_PROPERTY = "Task"
TASK_PRESTAZIONI_PROPERTY = "Prestazioni attive"
TASK_ENTITA_PROPERTIES = ("Documento", "Corsi", "Incarichi")
ESITO_PROPERTY = "Esito Creazione"
AZIENDA_PROPERTY = "Azienda"
NUMERO_PROPERTY = "Numero"
ANNO_PROPERTY = "Anno"
TITOLO_PROPERTY = "Preventivo"
TENTATIVI_NUMERO = 3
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


def _normalizza_id(page_id):
    return page_id.replace("-", "")


def _prossimo_numero(database_id, anno):
    risposta = notion_client.query_database(
        database_id,
        filter={"property": ANNO_PROPERTY, "number": {"equals": anno}},
        sorts=[{"property": NUMERO_PROPERTY, "direction": "descending"}],
        page_size=1,
    )
    if not risposta.get("results"):
        return 1
    ultimo = notion_props.property_value(risposta["results"][0]["properties"].get(NUMERO_PROPERTY))
    return int(ultimo or 0) + 1


def _pagine_con_numero(database_id, anno, numero):
    risposta = notion_client.query_database(
        database_id,
        filter={
            "and": [
                {"property": ANNO_PROPERTY, "number": {"equals": anno}},
                {"property": NUMERO_PROPERTY, "number": {"equals": numero}},
            ]
        },
    )
    return [riga["id"] for riga in risposta.get("results", [])]


def _titolo_numerato(numero, anno):
    return f"PRV - {numero}/{anno % 100:02d}"


def _scrivi_titolo(page_id, titolo):
    notion_client.update_page(page_id, {TITOLO_PROPERTY: {"title": [{"text": {"content": titolo}}]}})


def _assegna_numero(page_id):
    pagina = notion_client.get_page(page_id)
    props = pagina.get("properties", {})
    numero_esistente = notion_props.property_value(props.get(NUMERO_PROPERTY))
    if numero_esistente is not None:
        anno_esistente = int(notion_props.property_value(props.get(ANNO_PROPERTY)))
        titolo = _titolo_numerato(int(numero_esistente), anno_esistente)
        if notion_props.property_value(props.get(TITOLO_PROPERTY)) != titolo:
            _scrivi_titolo(page_id, titolo)
        return
    anno = datetime.now(FUSO_ORARIO).year
    database_id = pagina["parent"]["database_id"]
    for tentativo in range(TENTATIVI_NUMERO):
        numero = _prossimo_numero(database_id, anno)
        notion_client.update_page(page_id, {NUMERO_PROPERTY: {"number": numero}, ANNO_PROPERTY: {"number": anno}})
        omonimi = _pagine_con_numero(database_id, anno, numero)
        if _normalizza_id(page_id) == min(_normalizza_id(id_) for id_ in omonimi):
            _scrivi_titolo(page_id, _titolo_numerato(numero, anno))
            logger.info("preventivo %s: numero %d/%d assegnato (tentativo %d)", page_id, numero, anno, tentativo + 1)
            return
        logger.info("preventivo %s: numero %d/%d conteso, riprovo", page_id, numero, anno)
    raise RuntimeError("impossibile assegnare un numero preventivo univoco")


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
        motivo = f"mancano {', '.join(mancanti)}"
        _scrivi_esito(page_id, _con_nuova_riga(righe, f"{ESITO_KO} {_timestamp()} — Preventivo non creato: {motivo}"))
        logger.info("preventivo %s non creato: %s", page_id, motivo)
        return {"ok": False, "preventivo_page_id": page_id, "error": motivo, "mancanti": mancanti}

    _assegna_numero(page_id)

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

    _scrivi_esito(page_id, _con_nuova_riga(righe, f"{ESITO_OK} {_timestamp()} — Preventivo creato"))
    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "archiviate": archiviate,
        "mantenute": mantenute,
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
