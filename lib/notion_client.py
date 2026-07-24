import os

import requests

NOTION_VERSION = "2022-06-28"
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
    resp = requests.get(f"{BASE_URL}/pages/{page_id}", headers=_headers(), timeout=15)
    if not resp.ok:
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
            raise NotionError(f"GET page property {property_name} failed: {resp.status_code} {resp.text}")
        data = resp.json()
        ids.extend(item["relation"]["id"] for item in data.get("results", []))
        if not data.get("has_more"):
            return ids
        cursor = data.get("next_cursor")


def create_page(database_id, properties):
    resp = requests.post(
        f"{BASE_URL}/pages",
        headers=_headers(),
        json={"parent": {"database_id": database_id}, "properties": properties},
        timeout=15,
    )
    if not resp.ok:
        raise NotionError(f"CREATE page in database {database_id} failed: {resp.status_code} {resp.text}")
    return resp.json()
