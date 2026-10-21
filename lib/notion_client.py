import os

import requests

from lib.logging_utils import get_logger

logger = get_logger(__name__)

NOTION_VERSION = "2022-06-28"
# Only "in_trash" reliably reflects Notion's current trash state; the pinned
# 2022-06-28 version above doesn't expose it on GET /pages/{id}, so the trash
# check below uses this newer version for that one call.
TRASH_CHECK_NOTION_VERSION = "2025-09-03"
BASE_URL = "https://api.notion.com/v1"


class NotionError(Exception):
    pass


def _headers():
    token = os.environ["NOTION_TOKEN"]
    return {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def get_page(page_id):
    logger.debug("GET page %s", page_id)
    resp = requests.get(f"{BASE_URL}/pages/{page_id}", headers=_headers(), timeout=15)
    if not resp.ok:
        logger.error("GET page %s failed: %s %s", page_id, resp.status_code, resp.text)
        raise NotionError(f"GET page {page_id} failed: {resp.status_code} {resp.text}")
    return resp.json()


def relation_ids(page, property_name):
    """Return the list of related page ids for a relation property, paginating via
    the page-property endpoint if Notion truncated the inline value (has_more)."""
    prop = page.get("properties", {}).get(property_name)
    if prop is None:
        raise NotionError(f"Proprietà '{property_name}' non trovata sulla pagina {page.get('id')}")
    if prop.get("type") != "relation":
        raise NotionError(f"Proprietà '{property_name}' non è una relation")

    ids = [item["id"] for item in prop.get("relation", [])]
    if not prop.get("has_more"):
        return ids

    cursor = None
    while True:
        params = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        resp = requests.get(
            f"{BASE_URL}/pages/{page['id']}/properties/{prop['id']}",
            headers=_headers(),
            params=params,
            timeout=15,
        )
        if not resp.ok:
            logger.error(
                "GET page property %s (pagina %s) failed: %s %s",
                property_name,
                page["id"],
                resp.status_code,
                resp.text,
            )
            raise NotionError(f"GET page property {property_name} failed: {resp.status_code} {resp.text}")
        data = resp.json()
        ids.extend(item["relation"]["id"] for item in data.get("results", []))
        if not data.get("has_more"):
            return ids
        cursor = data.get("next_cursor")


def query_database(database_id, filter=None, sorts=None, page_size=100):
    body = {"page_size": page_size}
    if filter:
        body["filter"] = filter
    if sorts:
        body["sorts"] = sorts
    resp = requests.post(f"{BASE_URL}/databases/{database_id}/query", headers=_headers(), json=body, timeout=15)
    if not resp.ok:
        logger.error("QUERY database %s failed: %s %s", database_id, resp.status_code, resp.text)
        raise NotionError(f"QUERY database {database_id} failed: {resp.status_code} {resp.text}")
    return resp.json()


def is_page_trashed(page_id):
    """True if the page is in the trash (or gone entirely). Notion doesn't clear
    relations when the related page is trashed, so callers use this to tell a
    stale 'already used' relation from a genuinely active one."""
    headers = _headers()
    headers["Notion-Version"] = TRASH_CHECK_NOTION_VERSION
    resp = requests.get(f"{BASE_URL}/pages/{page_id}", headers=headers, timeout=15)
    if resp.status_code == 404:
        return True
    if not resp.ok:
        logger.error("GET page %s (trash check) failed: %s %s", page_id, resp.status_code, resp.text)
        raise NotionError(f"GET page {page_id} failed: {resp.status_code} {resp.text}")
    page = resp.json()
    return bool(page.get("archived") or page.get("in_trash"))


def create_page(database_id, properties):
    """Creates the page with the database's default template, so it gets the same
    icon as pages made with "New". Notion applies the template asynchronously and
    keeps the properties set here. If the database has no default template Notion
    rejects the request, so we retry once without it rather than fail the automation."""
    logger.debug("CREATE page in database %s", database_id)
    body = {"parent": {"database_id": database_id}, "properties": properties}
    resp = requests.post(
        f"{BASE_URL}/pages",
        headers=_headers(),
        json={**body, "template": {"type": "default"}},
        timeout=15,
    )
    if resp.status_code == 400:
        logger.warning(
            "CREATE page in database %s con template default rifiutata (%s), riprovo senza template",
            database_id,
            resp.text,
        )
        resp = requests.post(f"{BASE_URL}/pages", headers=_headers(), json=body, timeout=15)
    if not resp.ok:
        logger.error("CREATE page in database %s failed: %s %s", database_id, resp.status_code, resp.text)
        raise NotionError(f"CREATE page in database {database_id} failed: {resp.status_code} {resp.text}")
    page = resp.json()
    logger.info("pagina creata %s in database %s", page.get("id"), database_id)
    return page


def update_page(page_id, properties):
    logger.debug("UPDATE page %s", page_id)
    resp = requests.patch(
        f"{BASE_URL}/pages/{page_id}",
        headers=_headers(),
        json={"properties": properties},
        timeout=15,
    )
    if not resp.ok:
        logger.error("UPDATE page %s failed: %s %s", page_id, resp.status_code, resp.text)
        raise NotionError(f"UPDATE page {page_id} failed: {resp.status_code} {resp.text}")
    logger.info("pagina %s aggiornata", page_id)
    return resp.json()


def archive_page(page_id):
    logger.debug("ARCHIVE page %s", page_id)
    resp = requests.patch(
        f"{BASE_URL}/pages/{page_id}",
        headers=_headers(),
        json={"archived": True},
        timeout=15,
    )
    if not resp.ok:
        logger.error("ARCHIVE page %s failed: %s %s", page_id, resp.status_code, resp.text)
        raise NotionError(f"ARCHIVE page {page_id} failed: {resp.status_code} {resp.text}")
    logger.info("pagina %s archiviata", page_id)
    return resp.json()


def create_comment(page_id, rich_text):
    """Aggiunge un commento alla pagina. Richiede la capability 'Insert comments'
    sull'integrazione Notion."""
    logger.debug("CREATE comment on page %s", page_id)
    resp = requests.post(
        f"{BASE_URL}/comments",
        headers=_headers(),
        json={"parent": {"page_id": page_id}, "rich_text": rich_text},
        timeout=15,
    )
    if not resp.ok:
        logger.error("CREATE comment on page %s failed: %s %s", page_id, resp.status_code, resp.text)
        raise NotionError(f"CREATE comment on page {page_id} failed: {resp.status_code} {resp.text}")
    logger.info("commento aggiunto alla pagina %s", page_id)
    return resp.json()
