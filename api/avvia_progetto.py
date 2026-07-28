import json
import os
import sys
import traceback
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from lib import notion_client, notion_props
from lib.webhook_utils import check_shared_secret, extract_page_id, find_page_object

PRESTAZIONI_DEL_PREVENTIVO_PROPERTY = "Prestazioni"
AZIENDA_PROPERTY = "Azienda"
LISTINO_PRESTAZIONI_PROPERTY = "Listino Prestazioni"
TASK_DUE_DAYS = 35

# La Tipologia della voce di Listino ("Documento"/"Corso"/"Incarico") decide sia
# il Tipo Attività della Task (dove esiste un'opzione corrispondente) sia quale
# entità collegata creare. "Incarico" non ha un'opzione dedicata in Tipo
# Attività, quindi la Task resta con Tipo Attività vuoto in quel caso.
TIPOLOGIA_TO_TIPO_ATTIVITA = {
    "Documento": "Documento",
    "Corso": "Corso",
}


def _relation_property(ids):
    return {"relation": [{"id": rid} for rid in ids]}


def _build_progetto_properties(preventivo_page, preventivo_page_id):
    props = preventivo_page.get("properties", {})
    nome = notion_props.property_value(props.get("Preventivo")) or "Progetto"
    azienda_ids = notion_client.relation_ids(preventivo_page, AZIENDA_PROPERTY)

    properties = {
        "Progetto": {"title": [{"text": {"content": nome}}]},
        "Preventivi": _relation_property([preventivo_page_id]),
        "Stato": {"status": {"name": "Lavori avviati"}},
        "Data Inizio": {"date": {"start": date.today().isoformat()}},
    }
    if azienda_ids:
        properties["Azienda"] = _relation_property(azienda_ids)
    return properties


def _build_task_properties(prestazione_title, progetto_page_id, scadenza_iso, tipologia):
    properties = {
        "Task": {"title": [{"text": {"content": prestazione_title}}]},
        "Progetto": _relation_property([progetto_page_id]),
        "Data Scadenza": {"date": {"start": scadenza_iso}},
        "Stato": {"status": {"name": "Da fare"}},
    }
    tipo_attivita = TIPOLOGIA_TO_TIPO_ATTIVITA.get(tipologia)
    if tipo_attivita:
        properties["Tipo Attività"] = {"select": {"name": tipo_attivita}}
    return properties


def _create_entita_collegata(tipologia, titolo, progetto_page_id, task_page_id, scadenza_iso):
    """Crea il Documento/Corso/Incarico che deriva dalla Prestazione, collegato sia
    al Progetto che alla Task appena creata (relation a due vie su ciascun database:
    Documenti.Task / Corsi.Task / Incarichi.Task popolano in automatico la Task)."""
    if tipologia == "Documento":
        database_id = os.environ["DOCUMENTI_DATABASE_ID"]
        properties = {
            "Documento": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
        }
    elif tipologia == "Corso":
        database_id = os.environ["CORSI_DATABASE_ID"]
        properties = {
            "Corso": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
        }
    elif tipologia == "Incarico":
        database_id = os.environ["INCARICHI_DATABASE_ID"]
        properties = {
            "Incarico": {"title": [{"text": {"content": titolo}}]},
            "Progetto": _relation_property([progetto_page_id]),
            "Task": _relation_property([task_page_id]),
            "Scadenza": {"date": {"start": scadenza_iso}},
        }
    else:
        return None

    new_page = notion_client.create_page(database_id, properties)
    return new_page["id"]


def avvia_progetto(payload, headers):
    check_shared_secret(headers, payload)
    page_id = extract_page_id(payload)
    print(f"[avvia_progetto] page_id={page_id}", flush=True)

    used_snapshot = find_page_object(payload)
    preventivo_page = used_snapshot or notion_client.get_page(page_id)
    print(f"[avvia_progetto] used_snapshot={bool(used_snapshot)}", flush=True)

    progetti_db_id = os.environ["PROGETTI_DATABASE_ID"]
    task_db_id = os.environ["TASK_DATABASE_ID"]
    print(f"[avvia_progetto] progetti_db_id={progetti_db_id} task_db_id={task_db_id}", flush=True)

    progetto_properties = _build_progetto_properties(preventivo_page, page_id)
    print(f"[avvia_progetto] progetto_properties={progetto_properties}", flush=True)
    progetto_page = notion_client.create_page(progetti_db_id, progetto_properties)
    progetto_page_id = progetto_page["id"]
    print(f"[avvia_progetto] progetto_page_id={progetto_page_id}", flush=True)

    scadenza_iso = (date.today() + timedelta(days=TASK_DUE_DAYS)).isoformat()
    prestazione_ids = notion_client.relation_ids(preventivo_page, PRESTAZIONI_DEL_PREVENTIVO_PROPERTY)
    print(f"[avvia_progetto] prestazione_ids={prestazione_ids}", flush=True)

    tasks_created = []
    entita_create = []
    prestazioni_saltate = []

    for prestazione_id in prestazione_ids:
        if notion_client.is_page_trashed(prestazione_id):
            prestazioni_saltate.append(prestazione_id)
            continue

        prestazione_page = notion_client.get_page(prestazione_id)
        prestazione_title = notion_props.property_value(
            prestazione_page.get("properties", {}).get("Prestazione")
        ) or "Prestazione"

        listino_ids = notion_client.relation_ids(prestazione_page, LISTINO_PRESTAZIONI_PROPERTY)
        tipologia = None
        if listino_ids:
            listino_page = notion_client.get_page(listino_ids[0])
            tipologia = notion_props.property_value(listino_page.get("properties", {}).get("Tipologia"))

        task_properties = _build_task_properties(prestazione_title, progetto_page_id, scadenza_iso, tipologia)
        task_page = notion_client.create_page(task_db_id, task_properties)
        tasks_created.append(task_page["id"])

        entita_id = _create_entita_collegata(
            tipologia, prestazione_title, progetto_page_id, task_page["id"], scadenza_iso
        )
        if entita_id:
            entita_create.append(entita_id)

    return {
        "ok": True,
        "preventivo_page_id": page_id,
        "progetto_page_id": progetto_page_id,
        "tasks_created": tasks_created,
        "entita_create": entita_create,
        "prestazioni_saltate": prestazioni_saltate,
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
            result = avvia_progetto(payload, self.headers)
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
