"""Storico delle esecuzioni in un campo testo del Preventivo ("Esito PREVENTIVO",
"Esito PROGETTO"): una riga per esecuzione, la più recente in cima, al massimo
MAX_RIGHE. La riga "in corso" viene sostituita dall'esito finale."""
from datetime import datetime
from zoneinfo import ZoneInfo

from lib import notion_client, notion_props

MAX_RIGHE = 10
IN_CORSO = "⏳"
OK = "✅"
KO = "❌"
INFO = "ℹ️"
FUSO_ORARIO = ZoneInfo("Europe/Rome")


def timestamp():
    return datetime.now(FUSO_ORARIO).strftime("%d/%m/%Y %H:%M")


def righe(page, property_name):
    testo = notion_props.property_value(page.get("properties", {}).get(property_name)) or ""
    return [riga for riga in testo.split("\n") if riga.strip() and not riga.startswith(IN_CORSO)]


def scrivi(page_id, property_name, righe):
    testo = "\n".join(righe)
    notion_client.update_page(
        page_id,
        {property_name: {"rich_text": [{"text": {"content": testo}}] if testo else []}},
    )


def con_nuova_riga(righe, nuova):
    return [nuova] + righe[: MAX_RIGHE - 1]


def riga(icona, messaggio):
    return f"{icona} {timestamp()} — {messaggio}"
