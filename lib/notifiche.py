"""Notifica l'esito di un'automazione a chi ha premuto il bottone, con un
commento sulla pagina che lo menziona (Notion invia la notifica al menzionato)."""

from lib import notion_client
from lib.logging_utils import get_logger

logger = get_logger(__name__)

OK = "✅"
KO = "❌"


def utente_che_ha_premuto(payload, page):
    """Id dell'utente che ha premuto il bottone, preso dal blocco 'source' del
    webhook di Notion; se manca, ripiega su chi ha creato la pagina."""
    source = payload.get("source") if isinstance(payload, dict) else None
    if isinstance(source, dict):
        logger.info("webhook source: %s", {k: v for k, v in source.items() if k != "secret"})
        user_id = source.get("user_id")
        if user_id:
            return user_id
    created_by = (page or {}).get("created_by") or {}
    if created_by.get("id"):
        logger.warning("utente del bottone non presente nel webhook, notifico chi ha creato la pagina")
        return created_by["id"]
    logger.warning("nessun utente da notificare trovato")
    return None


def testo(content, link=None):
    item = {"type": "text", "text": {"content": content}}
    if link:
        item["text"]["link"] = {"url": link}
    return item


def pagina(page_id):
    return {"type": "mention", "mention": {"type": "page", "page": {"id": page_id}}}


def notifica(page_id, user_id, esito, parti):
    """Scrive il commento. Un errore qui non deve mai far fallire l'automazione:
    viene solo loggato (es. integrazione senza capability 'Insert comments')."""
    rich_text = []
    if user_id:
        rich_text.append({"type": "mention", "mention": {"type": "user", "user": {"id": user_id}}})
        rich_text.append(testo(" "))
    rich_text.append(testo(f"{esito} "))
    rich_text.extend(testo(p) if isinstance(p, str) else p for p in parti)
    try:
        notion_client.create_comment(page_id, rich_text)
    except Exception:  # noqa: BLE001 - la notifica è best effort
        logger.exception("notifica non inviata sulla pagina %s", page_id)
