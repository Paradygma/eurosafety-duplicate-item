import os
from datetime import datetime

from lib import google_drive_client, notion_client, notion_props
from lib.logging_utils import get_logger

logger = get_logger(__name__)

AZIENDA_PROPERTY = "Azienda"
LINK_MODIFICABILE_PROPERTY = "Link Prev Modificabile"
LINK_PDF_PROPERTY = "Link Prev PDF"

IVA_LABEL = "+ IVA 22%"


def _formatted_date(iso_date):
    if not iso_date:
        return ""
    return datetime.fromisoformat(iso_date[:10]).strftime("%d/%m/%Y")


def _formatted_importo(value):
    if value is None:
        return "€ -"
    formatted = f"{value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"€ {formatted} {IVA_LABEL}"


def _extract_drive_file_id(url):
    if not url:
        return None
    for marker in ("/file/d/", "/d/"):
        if marker in url:
            return url.split(marker, 1)[1].split("/", 1)[0]
    return None


def _redattore_preventivo(props):
    name, email = notion_props.created_by_value(props.get("Created by"))
    if not name:
        return ""
    if email:
        return f"{name} ({email})"
    logger.warning(
        "email del redattore non disponibile: verifica che l'integrazione Notion abbia "
        "la capability 'Read user information including email addresses' abilitata"
    )
    return name


def _azienda_nome(preventivo_page):
    azienda_ids = notion_client.relation_ids(preventivo_page, AZIENDA_PROPERTY)
    if not azienda_ids:
        return "Azienda"
    azienda_page = notion_client.get_page(azienda_ids[0])
    return notion_props.property_value(azienda_page.get("properties", {}).get("Azienda")) or "Azienda"


def _prestazioni_rows(prestazione_ids):
    rows = []
    for prestazione_id in prestazione_ids:
        if notion_client.is_page_trashed(prestazione_id):
            continue
        props = notion_client.get_page(prestazione_id).get("properties", {})
        rows.append(
            {
                "servizio": notion_props.property_value(props.get("Prestazione")) or "",
                "descrizione": notion_props.property_value(props.get("Descrizione")) or "",
                "importo": _formatted_importo(notion_props.property_value(props.get("Importo"))),
            }
        )
    if not rows:
        rows.append({"servizio": "-", "descrizione": "Nessuna prestazione collegata", "importo": "-"})
    return rows


def genera_preventivo(preventivo_page_id, prestazione_ids):
    """Rigenera da zero il documento del preventivo (doc + pdf) a partire dal
    template e dalle Prestazioni passate, sovrascrivendo i link su Notion.
    Il vecchio doc/pdf, se presente, viene cestinato."""
    logger.info("genera_preventivo avviato per %s", preventivo_page_id)
    template_id = os.environ["GOOGLE_DRIVE_TEMPLATE_ID"]
    root_folder_id = os.environ["GOOGLE_DRIVE_FOLDER_ID"]

    preventivo_page = notion_client.get_page(preventivo_page_id)
    props = preventivo_page.get("properties", {})

    # Anno dalla Data Preventivo (impostata alla pressione del bottone), così un
    # preventivo di dicembre rigenerato a gennaio resta nella cartella giusta.
    data_preventivo_iso = notion_props.property_value(props.get("Data Preventivo"))
    anno = data_preventivo_iso[:4] if data_preventivo_iso else datetime.now().year
    folder_id = google_drive_client.year_folder(root_folder_id, anno)
    logger.info("preventivo %s: cartella anno %s (%s)", preventivo_page_id, anno, folder_id)

    numero_preventivo = notion_props.property_value(props.get("Numero Preventivo")) or notion_props.property_value(
        props.get("Preventivo")
    )
    nome_azienda = _azienda_nome(preventivo_page)
    data_preventivo = _formatted_date(data_preventivo_iso)
    scadenza_preventivo = _formatted_date(notion_props.property_value(props.get("Scadenza Offerta")))
    modalita_pagamento = notion_props.property_value(props.get("Modalità di Pagamento")) or "Da definire"
    redattore_preventivo = _redattore_preventivo(props)

    rows = _prestazioni_rows(prestazione_ids)
    logger.info("preventivo %s: %d righe di servizio nel documento", preventivo_page_id, len(rows))

    file_name = f"{numero_preventivo} - {nome_azienda}"
    logger.info("preventivo %s: nome file '%s'", preventivo_page_id, file_name)

    old_doc_id = _extract_drive_file_id(notion_props.property_value(props.get(LINK_MODIFICABILE_PROPERTY)))
    old_pdf_id = _extract_drive_file_id(notion_props.property_value(props.get(LINK_PDF_PROPERTY)))
    if old_doc_id or old_pdf_id:
        logger.info("preventivo %s: riuso doc %s / pdf %s esistenti", preventivo_page_id, old_doc_id, old_pdf_id)

    doc_id = google_drive_client.copy_template(template_id, folder_id, file_name, existing_doc_id=old_doc_id)
    logger.info("preventivo %s: doc pronto %s", preventivo_page_id, doc_id)

    google_drive_client.replace_simple_tags(
        doc_id,
        {
            "nome_azienda": nome_azienda,
            "n_preventivo": numero_preventivo or "",
            "data_preventivo": data_preventivo,
            "scadenza_preventivo": scadenza_preventivo,
            "modalità_di_pagamento": modalita_pagamento,
            "redattore_preventivo": redattore_preventivo,
        },
    )
    logger.info("preventivo %s: tag semplici sostituiti in %s", preventivo_page_id, doc_id)

    google_drive_client.fill_service_table(doc_id, rows)
    logger.info("preventivo %s: tabella servizi compilata in %s", preventivo_page_id, doc_id)

    pdf_id = google_drive_client.export_pdf(doc_id, file_name, folder_id, existing_pdf_id=old_pdf_id)
    logger.info("preventivo %s: pdf pronto %s", preventivo_page_id, pdf_id)

    doc_url = f"https://docs.google.com/document/d/{doc_id}/edit"
    pdf_url = f"https://drive.google.com/file/d/{pdf_id}/view"

    notion_client.update_page(
        preventivo_page_id,
        {
            LINK_MODIFICABILE_PROPERTY: {"url": doc_url},
            LINK_PDF_PROPERTY: {"url": pdf_url},
        },
    )
    logger.info("preventivo %s: link scritti su Notion", preventivo_page_id)

    return {"doc_url": doc_url, "pdf_url": pdf_url}
