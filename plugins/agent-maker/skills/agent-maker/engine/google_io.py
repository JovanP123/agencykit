"""Google Sheets/Docs through a service account.

Setup: `agentctl google set-key <key.json>` copies the key to config/google-service-account.json.
Share each Sheet/Doc with the service account's client_email (Editor). Needs:
    pip install google-api-python-client google-auth     (or: agentctl deps)
"""
from __future__ import annotations

import core

KEY = core.CONFIG / "google-service-account.json"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/documents"]


def _service(api: str, version: str):
    if not KEY.exists():
        raise RuntimeError("no Google key: run `agentctl google set-key <service-account.json>`")
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError:
        raise RuntimeError("missing packages: run `agentctl deps` (google-api-python-client google-auth)")
    creds = service_account.Credentials.from_service_account_file(str(KEY), scopes=SCOPES)
    return build(api, version, credentials=creds, cache_discovery=False)


def client_email() -> str | None:
    d = core.read_json(KEY)
    return d.get("client_email") if d else None


def read_range(spreadsheet_id: str, rng: str) -> list[list]:
    res = _service("sheets", "v4").spreadsheets().values().get(spreadsheetId=spreadsheet_id, range=rng).execute()
    return res.get("values", [])


def append_rows(spreadsheet_id: str, rng: str, rows: list[list]) -> None:
    if rows:
        _service("sheets", "v4").spreadsheets().values().append(
            spreadsheetId=spreadsheet_id, range=rng, valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS", body={"values": rows}).execute()


def append_doc_text(document_id: str, text: str) -> None:
    svc = _service("docs", "v1")
    doc = svc.documents().get(documentId=document_id).execute()
    end = doc["body"]["content"][-1]["endIndex"] - 1
    svc.documents().batchUpdate(documentId=document_id, body={"requests": [
        {"insertText": {"location": {"index": end}, "text": "\n" + text.strip() + "\n"}}]}).execute()
