from datetime import datetime
from zoneinfo import ZoneInfo

from lib import notion_client, notion_props
from lib.logging_utils import get_logger

logger = get_logger(__name__)

NUMERO_PROPERTY = "Numero"
ANNO_PROPERTY = "Anno"
TENTATIVI = 3
FUSO_ORARIO = ZoneInfo("Europe/Rome")


def _normalizza_id(page_id):
    return page_id.replace("-", "")


def _titolo(prefisso, numero, anno):
    return f"{prefisso} - {numero}/{anno % 100:02d}"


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


def _scrivi_titolo(page_id, titolo_property, testo):
    notion_client.update_page(page_id, {titolo_property: {"title": [{"text": {"content": testo}}]}})


def assegna_numero(page_id, titolo_property, prefisso):
    """Assegna Numero e Anno alla prima esecuzione e tiene allineato il titolo
    a 'prefisso - numero/yy'. Il contatore riparte da 1 ogni anno."""
    pagina = notion_client.get_page(page_id)
    props = pagina.get("properties", {})
    numero_esistente = notion_props.property_value(props.get(NUMERO_PROPERTY))
    if numero_esistente is not None:
        titolo = _titolo(prefisso, int(numero_esistente), int(notion_props.property_value(props.get(ANNO_PROPERTY))))
        if notion_props.property_value(props.get(titolo_property)) != titolo:
            _scrivi_titolo(page_id, titolo_property, titolo)
        return

    anno = datetime.now(FUSO_ORARIO).year
    database_id = pagina["parent"]["database_id"]
    for tentativo in range(TENTATIVI):
        numero = _prossimo_numero(database_id, anno)
        notion_client.update_page(page_id, {NUMERO_PROPERTY: {"number": numero}, ANNO_PROPERTY: {"number": anno}})
        omonimi = _pagine_con_numero(database_id, anno, numero)
        if _normalizza_id(page_id) == min(_normalizza_id(id_) for id_ in omonimi):
            _scrivi_titolo(page_id, titolo_property, _titolo(prefisso, numero, anno))
            logger.info("pagina %s: numero %s %d/%d assegnato (tentativo %d)", page_id, prefisso, numero, anno, tentativo + 1)
            return
        logger.info("pagina %s: numero %s %d/%d conteso, riprovo", page_id, prefisso, numero, anno)
    raise RuntimeError(f"impossibile assegnare un numero {prefisso} univoco")
