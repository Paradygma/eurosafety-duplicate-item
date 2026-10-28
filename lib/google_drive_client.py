"""Google Drive/Docs helpers for generating the preventivo document.

Auth: service account credentials from GOOGLE_SERVICE_ACCOUNT_JSON (full JSON,
one line). The service account must be a member (with content-manager access)
of the Shared Drive that holds the template and the destination folder.
"""

import io
import json
import os

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from lib.logging_utils import get_logger

logger = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive"]


def _credentials():
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)


def _drive():
    return build("drive", "v3", credentials=_credentials(), cache_discovery=False)


def _docs():
    return build("docs", "v1", credentials=_credentials(), cache_discovery=False)


def year_folder(parent_id, year):
    """Restituisce l'id della sottocartella `year` (es. "2026") dentro parent_id,
    creandola se non esiste: così i preventivi finiscono nella cartella dell'anno
    senza dover aggiornare la configurazione a ogni cambio d'anno."""
    year = str(year)
    folder_mime = "application/vnd.google-apps.folder"
    query = f"'{parent_id}' in parents and name = '{year}' and mimeType = '{folder_mime}' and trashed = false"
    found = (
        _drive()
        .files()
        .list(q=query, fields="files(id)", supportsAllDrives=True, includeItemsFromAllDrives=True)
        .execute()
        .get("files", [])
    )
    if found:
        logger.debug("cartella anno %s trovata: %s", year, found[0]["id"])
        return found[0]["id"]

    created = (
        _drive()
        .files()
        .create(body={"name": year, "parents": [parent_id], "mimeType": folder_mime}, supportsAllDrives=True, fields="id")
        .execute()
    )
    logger.info("cartella anno %s creata: %s", year, created["id"])
    return created["id"]


def copy_template(template_id, folder_id, name, existing_doc_id=None):
    """Se existing_doc_id è dato, sovrascrive il contenuto di quel file (stesso
    id -> stesso URL) invece di crearne uno nuovo, così il link salvato su
    Notion resta valido tra una rigenerazione e l'altra. Il template può essere
    un file Office (.docx): in entrambi i casi forziamo la conversione al
    formato nativo Google Docs, perché l'API Docs non opera su file Office."""
    if existing_doc_id:
        template_bytes = _drive().files().get_media(fileId=template_id).execute()
        media = MediaIoBaseUpload(
            io.BytesIO(template_bytes),
            mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            resumable=False,
        )
        logger.debug("sovrascrivo contenuto doc esistente %s con il template %s", existing_doc_id, template_id)
        _drive().files().update(
            fileId=existing_doc_id, body={"name": name}, media_body=media, supportsAllDrives=True
        ).execute()
        logger.info("doc %s sovrascritto con il template ('%s')", existing_doc_id, name)
        return existing_doc_id

    body = {
        "name": name,
        "parents": [folder_id],
        "mimeType": "application/vnd.google-apps.document",
    }
    logger.debug("copio template %s in cartella %s come '%s'", template_id, folder_id, name)
    result = _drive().files().copy(fileId=template_id, body=body, supportsAllDrives=True, fields="id").execute()
    logger.info("template copiato: nuovo doc %s ('%s')", result["id"], name)
    return result["id"]


def export_pdf(doc_id, name, folder_id, existing_pdf_id=None):
    """Come copy_template: se existing_pdf_id è dato, sovrascrive quel file
    invece di crearne uno nuovo, per mantenere stabile il link su Notion."""
    logger.debug("esporto pdf da doc %s", doc_id)
    pdf_bytes = _drive().files().export(fileId=doc_id, mimeType="application/pdf").execute()
    media = MediaIoBaseUpload(io.BytesIO(pdf_bytes), mimetype="application/pdf", resumable=False)

    if existing_pdf_id:
        _drive().files().update(
            fileId=existing_pdf_id, body={"name": name}, media_body=media, supportsAllDrives=True
        ).execute()
        logger.info("pdf %s sovrascritto ('%s')", existing_pdf_id, name)
        return existing_pdf_id

    result = (
        _drive()
        .files()
        .create(
            body={"name": name, "parents": [folder_id], "mimeType": "application/pdf"},
            media_body=media,
            supportsAllDrives=True,
            fields="id",
        )
        .execute()
    )
    logger.info("pdf esportato: nuovo file %s ('%s')", result["id"], name)
    return result["id"]


def replace_simple_tags(doc_id, tag_values):
    """tag_values: {tag senza graffe: valore}. Sostituisce ovunque nel doc (fuori
    tabella) via replaceAllText: sicuro perché ogni tag compare una sola volta."""
    logger.debug("sostituisco tag semplici in doc %s: %s", doc_id, list(tag_values.keys()))
    requests = [
        {
            "replaceAllText": {
                "containsText": {"text": "{{" + tag + "}}", "matchCase": True},
                "replaceText": value or "",
            }
        }
        for tag, value in tag_values.items()
    ]
    _docs().documents().batchUpdate(documentId=doc_id, body={"requests": requests}).execute()


def _find_table(document):
    for element in document.get("body", {}).get("content", []):
        if "table" in element:
            return element
    return None


def fill_service_table(doc_id, rows):
    """rows: lista di dict {"servizio", "descrizione", "importo"} (stringhe già
    formattate). Duplica la riga-template quante volte serve e scrive i valori
    direttamente per indice, senza passare da replaceAllText (i 3 tag della
    tabella sono identici su ogni riga, quindi non distinguibili da replaceAllText)."""
    docs = _docs()
    document = docs.documents().get(documentId=doc_id).execute()
    table = _find_table(document)
    if table is None:
        logger.error("nessuna tabella trovata nel template (doc %s)", doc_id)
        raise RuntimeError("Nessuna tabella trovata nel template del preventivo")

    existing_rows = len(table["table"]["tableRows"])
    missing_rows = len(rows) - existing_rows
    logger.debug("doc %s: %d righe esistenti, %d righe da inserire", doc_id, existing_rows, max(missing_rows, 0))
    if missing_rows > 0:
        insert_requests = [
            {
                "insertTableRow": {
                    "tableCellLocation": {
                        "tableStartLocation": {"index": table["startIndex"]},
                        "rowIndex": 0,
                        "columnIndex": 0,
                    },
                    "insertBelow": True,
                }
            }
            for _ in range(missing_rows)
        ]
        docs.documents().batchUpdate(documentId=doc_id, body={"requests": insert_requests}).execute()
        document = docs.documents().get(documentId=doc_id).execute()
        table = _find_table(document)

    table_rows = table["table"]["tableRows"]

    # Raccogliamo le modifiche e le applichiamo dall'indice più alto al più basso:
    # ogni insert/delete sposta gli indici successivi nel documento, quindi si
    # procede da fondo pagina verso l'inizio per non doverli ricalcolare.
    cell_edits = []
    for row, data in zip(table_rows, rows):
        for cell, value in zip(row["tableCells"], (data["servizio"], data["descrizione"], data["importo"])):
            content = cell["content"]
            start = content[0]["startIndex"]
            end = content[-1]["endIndex"] - 1  # esclude il carattere di fine paragrafo
            cell_edits.append((start, end, value))

    cell_edits.sort(key=lambda edit: edit[0], reverse=True)
    requests = []
    for start, end, value in cell_edits:
        if end > start:
            requests.append({"deleteContentRange": {"range": {"startIndex": start, "endIndex": end}}})
        # L'API Docs rifiuta insertText con testo vuoto: se il valore è vuoto
        # (es. Descrizione non compilata su Notion) basta aver cancellato il
        # placeholder sopra, non c'è nulla da inserire al suo posto.
        if value:
            requests.append({"insertText": {"location": {"index": start}, "text": value}})

    docs.documents().batchUpdate(documentId=doc_id, body={"requests": requests}).execute()
