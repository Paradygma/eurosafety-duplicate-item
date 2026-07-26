import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib import notion_client, notion_props
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

VOCI_DA_LISTINO_PROPERTY = "Voci da Listino (Bozza)"
PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"


def _build_prestazione_properties(listino_page, preventivo_page_id):
    props = listino_page.get("properties", {})
    prestazione = notion_props.property_value(props.get("Prestazione")) or "Prestazione"
    descrizione = notion_props.property_value(props.get("Descrizione")) or ""
    prezzo = notion_props.property_value(props.get("Prezzo di Riferimento"))
    tipo = notion_props.property_value(props.get("Tipo"))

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

    preventivo_page = find_page_object(payload) or notion_client.get_page(page_id)
    listino_ids = notion_client.relation_ids(preventivo_page, VOCI_DA_LISTINO_PROPERTY)
    covered_listino_ids = _listino_ids_already_covered(preventivo_page)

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

    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "created": created,
        "skipped": skipped,
    }


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw_body or b"{}")
        except json.JSONDecodeError:
            self._respond(
                400,
                {
                    "ok": False,
                    "error": "body non è JSON valido",
                    "raw_body": raw_body.decode("utf-8", "replace"),
                },
            )
            return

        try:
            result = duplica_prestazioni(payload, self.headers)
            self._respond(200, result)
        except PermissionError as exc:
            self._respond(401, {"ok": False, "error": str(exc)})
        except ValueError as exc:
            self._respond(400, {"ok": False, "error": str(exc)})
        except notion_client.NotionError as exc:
            self._respond(502, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001 - report unexpected errors to caller/logs
            traceback.print_exc()
            self._respond(500, {"ok": False, "error": str(exc)})

    def _respond(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode("utf-8"))
