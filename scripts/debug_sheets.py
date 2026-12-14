#!/usr/bin/env python3
"""Diagnostic: test both spreadsheet metadata and values endpoints."""

import json
import os
import sys
from pathlib import Path
from urllib.parse import quote

PROJECT_ROOT = Path(__file__).resolve().parent.parent

env_path = PROJECT_ROOT / ".env"
if env_path.exists():
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value

creds_path = os.environ.get("GOOGLE_CREDENTIALS_FILE", "credentials/service-account.json")
spreadsheet_id = os.environ.get("GOOGLE_SPREADSHEET_ID", "")

from google.oauth2 import service_account
from google.auth.transport.requests import AuthorizedSession

creds_file = Path(creds_path)
if not creds_file.is_absolute():
    creds_file = PROJECT_ROOT / creds_file

credentials = service_account.Credentials.from_service_account_file(
    str(creds_file),
    scopes=["https://www.googleapis.com/auth/spreadsheets"],
)
session = AuthorizedSession(credentials)

# Test 1: metadata
print("── Test 1: Get Spreadsheet Metadata ──")
url1 = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
r1 = session.get(url1, params={"fields": "properties.title,sheets.properties.title"})
print(f"Status: {r1.status_code}")
sheets = [s.get("properties", {}).get("title", "") for s in r1.json().get("sheets", [])]
print(f"Sheets: {sheets}")

# Test 2: Read range with current quote implementation
print("\n── Test 2: Read Range (with quote) ──")
tab = "'PHP / Laravel'"
range_quoted = quote(f"{tab}!A1:ZZ")
url2 = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{range_quoted}"
print(f"Requesting URL: {url2}")
r2 = session.get(url2)
print(f"Status: {r2.status_code}")
print(f"Response: {r2.text[:300]}")

# Test 3: Read range with safe characters (e.g. quote(..., safe="!:'")) or without encoding ! and :
print("\n── Test 3: Read Range (safe='!:') ──")
range_safe = quote(f"{tab}!A1:ZZ", safe="!:'")
url3 = f"https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}/values/{range_safe}"
print(f"Requesting URL: {url3}")
r3 = session.get(url3)
print(f"Status: {r3.status_code}")
print(f"Response: {r3.text[:300]}")
