import os

import gspread
from dotenv import load_dotenv

from remoteyeah.sync_manager import (
    ARCHIVE_HEADERS,
    ARCHIVE_TAB,
    CATEGORY_HEADERS,
    CATEGORY_TABS,
    EXCLUDED_HEADERS,
    EXCLUDED_TAB,
    STATUS_OPTIONS,
)

load_dotenv()


def _column_letter(n: int) -> str:
    letters = ""
    while n:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def setup():
    credentials_file = os.getenv("GSPREAD_CREDENTIALS_FILE", "credentials.json")
    sheet_name = os.getenv("GSPREAD_SHEET_NAME", "RemoteYeahJobs")

    tabs = [(tab, CATEGORY_HEADERS, True) for tab in CATEGORY_TABS]
    tabs += [(ARCHIVE_TAB, ARCHIVE_HEADERS, True), (EXCLUDED_TAB, EXCLUDED_HEADERS, False)]
    status_col = CATEGORY_HEADERS.index("status")

    if not os.path.exists(credentials_file):
        print(f"Error: {credentials_file} not found. Please place your service account credentials file.")
        return

    print(f"Connecting to Google Spreadsheet: '{sheet_name}'...")
    try:
        gc = gspread.service_account(filename=credentials_file)
        spreadsheet = gc.open(sheet_name)
    except Exception as e:
        print(f"Failed to connect to Google Sheets: {e}")
        return

    for tab, headers, has_status in tabs:
        try:
            ws = spreadsheet.worksheet(tab)
            print(f"✓ Tab '{tab}' found.")
        except gspread.exceptions.WorksheetNotFound:
            print(f"+ Creating tab '{tab}'...")
            ws = spreadsheet.add_worksheet(title=tab, rows=1000, cols=max(len(headers), 12))

        header_range = f"A1:{_column_letter(len(headers))}1"
        ws.update(values=[headers], range_name=header_range)
        print(f"  → Configured headers {header_range} in '{tab}'.")

        try:
            ws.freeze(rows=1)
            ws.format(header_range, {
                'backgroundColor': {'red': 0.12, 'green': 0.23, 'blue': 0.54},
                'textFormat': {
                    'bold': True,
                    'foregroundColor': {'red': 1.0, 'green': 1.0, 'blue': 1.0},
                    'fontSize': 11
                },
                'horizontalAlignment': 'CENTER'
            })
            print(f"  → Styled header row and froze Row 1 in '{tab}'.")

            if has_status:
                # No endRowIndex: the dropdown covers the whole column, including rows added later.
                validation_req = {
                    'setDataValidation': {
                        'range': {
                            'sheetId': ws.id,
                            'startRowIndex': 1,
                            'startColumnIndex': status_col,
                            'endColumnIndex': status_col + 1
                        },
                        'rule': {
                            'condition': {
                                'type': 'ONE_OF_LIST',
                                'values': [{'userEnteredValue': opt} for opt in STATUS_OPTIONS]
                            },
                            'showCustomUi': True,
                            'strict': False
                        }
                    }
                }
                spreadsheet.batch_update({'requests': [validation_req]})
        except Exception as fmt_err:
            print(f"  (Note on formatting for '{tab}': {fmt_err})")

    print("\n🎉 Google Sheet setup completed (category tabs, Archive and Excluded).")


if __name__ == "__main__":
    setup()
