import os

from lib import genera_preventivo, notion_client, notion_props
from lib.logging_utils import get_logger
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

logger = get_logger(__name__)

VOCI_DA_LISTINO_PROPERTY = "Voci da Listino (Bozza)"
PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"


def _build_prestazione_properties(listino_page, preventivo_page_id):
    props = listino_page.get("properties", {})
    prestazione = notion_props.property_value(props.get("Prestazione")) or "Prestazione"
    descrizione = notion_props.property_value(props.get("Descrizione")) or ""
    prezzo = notion_props.property_value(props.get("Prezzo di Riferimento"))
    tipo = notion_props.property_value(props.get("Tipologia"))

    properties = {
        "Prestazione": {"title": [{"text": {"content": prestazione}}]},
        "Descrizione": {"rich_text": [{"text": {"content": descrizione}}] if descrizione else []},
        "Stato": {"status": {"name": "Bozza"}},
        "Preventivo": {"relation": [{"id": preventivo_page_id}]},
        "Listino Prestazioni": {"relation": [{"id": listino_page["id"]}]},
    }
    if prezzo is not None:
        properties["Importo"] = {"number": prezzo}
    if tipo:
        properties["Tipo Prestazione"] = {"select": {"name": tipo}}
    return properties


def _listino_ids_already_covered(preventivo_page):
    """Listino item ids that this specific Preventivo already has an active
    (non-trashed) Prestazione for. Scoped to this Preventivo because the same
    Listino item is meant to be reusable across many different Preventivi."""
    existing_prestazione_ids = notion_client.relation_ids(preventivo_page, PRESTAZIONI_DEL_PREVENTIVO_PROPERTY)
    covered = set()
    for prestazione_id in existing_prestazione_ids:
        if notion_client.is_page_trashed(prestazione_id):
            continue
        prestazione_page = notion_client.get_page(prestazione_id)
        covered.update(notion_client.relation_ids(prestazione_page, LISTINO_PRESTAZIONI_PROPERTY))
    return covered


def duplica_prestazioni(payload, headers):
    check_shared_secret(headers, payload)
    page_id = extract_page_id(payload)
    logger.info("duplica_prestazioni avviato per preventivo %s", page_id)

    preventivo_page = find_page_object(payload) or notion_client.get_page(page_id)
    listino_ids = notion_client.relation_ids(preventivo_page, VOCI_DA_LISTINO_PROPERTY)
    covered_listino_ids = _listino_ids_already_covered(preventivo_page)
    logger.info(
        "preventivo %s: %d voci da listino, %d già coperte da prestazioni esistenti",
        page_id,
        len(listino_ids),
        len(covered_listino_ids),
    )

    prestazioni_db_id = os.environ["PRESTAZIONI_DATABASE_ID"]

    created = []
    skipped = []
    for listino_id in listino_ids:
        if listino_id in covered_listino_ids:
            skipped.append(listino_id)
            continue

        listino_page = notion_client.get_page(listino_id)
        properties = _build_prestazione_properties(listino_page, page_id)
        new_page = notion_client.create_page(prestazioni_db_id, properties)
        created.append(new_page["id"])
    logger.info("preventivo %s: %d prestazioni create, %d saltate", page_id, len(created), len(skipped))

    logger.info("preventivo %s: avvio generazione documento", page_id)
    doc_result = genera_preventivo.genera_preventivo(page_id)
    logger.info("preventivo %s: documento generato -> %s", page_id, doc_result["pdf_url"])

    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "created": created,
        "skipped": skipped,
        "doc_url": doc_result["doc_url"],
        "pdf_url": doc_result["pdf_url"],
    }
