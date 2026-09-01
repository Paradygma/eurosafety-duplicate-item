"""Shared helpers for Notion 'Send webhook' button automations."""

import os
import re

from lib.logging_utils import get_logger

logger = get_logger(__name__)

UUID_RE = re.compile(
    r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.IGNORECASE
)


def find_id_recursive(node, preferred_keys=("page_id", "id", "pageId")):
    """Notion's native 'Send webhook' payload shape isn't officially documented,
    so walk the JSON looking for a UUID-looking value, preferring keys named
    like an id."""
    if isinstance(node, dict):
        for key in preferred_keys:
            value = node.get(key)
            if isinstance(value, str) and UUID_RE.match(value):
                return value
        for value in node.values():
            found = find_id_recursive(value, preferred_keys)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = find_id_recursive(item, preferred_keys)
            if found:
                return found
    return None


def extract_page_id(payload):
    page_id = find_id_recursive(payload)
    if not page_id:
        raise ValueError("page_id non trovato nel body del webhook")
    return page_id


def find_page_object(node):
    """Notion's webhook payload embeds a resolved snapshot of the page
    (data.properties) that already has relation-based formulas computed.
    A fresh pages.retrieve call can return null for those same formulas
    (observed on the classic 2022-06-28 API version), so prefer this
    embedded snapshot over re-fetching when it's present."""
    if isinstance(node, dict):
        if node.get("object") == "page" and isinstance(node.get("properties"), dict):
            return node
        for value in node.values():
            found = find_page_object(value)
            if found:
                return found
    elif isinstance(node, list):
        for item in node:
            found = find_page_object(item)
            if found:
                return found
    return None


def dispatch(func, payload, headers):
    """Run a webhook business-logic function, mapping its exceptions to the
    (status, body) pairs the handler should respond with."""
    from lib import notion_client

    try:
        result = func(payload, headers)
        logger.info("%s completato: %s", func.__name__, result)
        return 200, result
    except PermissionError as exc:
        logger.warning("%s: accesso negato: %s", func.__name__, exc)
        return 401, {"ok": False, "error": str(exc)}
    except ValueError as exc:
        logger.warning("%s: richiesta non valida: %s", func.__name__, exc)
        return 400, {"ok": False, "error": str(exc)}
    except notion_client.NotionError as exc:
        logger.error("%s: errore Notion API: %s", func.__name__, exc)
        return 502, {"ok": False, "error": str(exc)}


def check_shared_secret(headers, payload=None):
    """Accept the shared secret either via X-Webhook-Secret header (custom HTTP
    integrations) or a "secret" field in the JSON body (Notion's button "Send
    webhook" action can't set custom headers, only a JSON body)."""
    expected = os.environ.get("WEBHOOK_SHARED_SECRET")
    if not expected:
        return
    from_header = headers.get("X-Webhook-Secret")
    from_body = (payload or {}).get("secret") if isinstance(payload, dict) else None
    if expected not in (from_header, from_body):
        # non logghiamo mai i valori dei secret, solo il fatto che non combaciano
        logger.warning("secret webhook non valido (header presente=%s, body presente=%s)", bool(from_header), bool(from_body))
        raise PermissionError("secret webhook non valido")
