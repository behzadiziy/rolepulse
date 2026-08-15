import os
import gspread
from dotenv import load_dotenv

load_dotenv()

def setup():
    credentials_file = os.getenv("GSPREAD_CREDENTIALS_FILE", "credentials.json")
    sheet_name = os.getenv("GSPREAD_SHEET_NAME", "RemoteYeahJobs")
    
    tabs = ["Magento", "PHP/Laravel", "DevOps", "AI"]
    headers = ["job_id", "title", "company", "posted_date", "job_age", "job_url", "tags", "scraped_date", "status", "note"]
    status_options = ['Not Applied', 'Applied', 'Interviewing', 'Offer', 'Rejected', 'Saved']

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

    for tab in tabs:
        try:
            ws = spreadsheet.worksheet(tab)
            print(f"✓ Tab '{tab}' found.")
        except gspread.exceptions.WorksheetNotFound:
            print(f"+ Creating tab '{tab}'...")
            ws = spreadsheet.add_worksheet(title=tab, rows=2000, cols=12)

        # Set / Update header row in Row 1
        ws.update(values=[headers], range_name='A1:J1')
        print(f"  → Configured headers A1:J1 in '{tab}'.")

        # Freeze the header row and apply professional formatting
        try:
            ws.freeze(rows=1)
            ws.format('A1:J1', {
                'backgroundColor': {'red': 0.12, 'green': 0.23, 'blue': 0.54},
                'textFormat': {
                    'bold': True,
                    'foregroundColor': {'red': 1.0, 'green': 1.0, 'blue': 1.0},
                    'fontSize': 11
                },
                'horizontalAlignment': 'CENTER'
            })
            print(f"  → Styled header row and froze Row 1 in '{tab}'.")
            
            # Add Status Dropdown Data Validation
            validation_req = {
                'setDataValidation': {
                    'range': {
                        'sheetId': ws.id,
                        'startRowIndex': 1,
                        'endRowIndex': 2000,
                        'startColumnIndex': 8,
                        'endColumnIndex': 9
                    },
                    'rule': {
                        'condition': {
                            'type': 'ONE_OF_LIST',
                            'values': [{'userEnteredValue': opt} for opt in status_options]
                        },
                        'showCustomUi': True,
                        'strict': False
                    }
                }
            }
            spreadsheet.batch_update({'requests': [validation_req]})
        except Exception as fmt_err:
            print(f"  (Note on formatting for '{tab}': {fmt_err})")

    print("\n🎉 Google Sheet setup completed successfully with all 10 columns and dropdowns!")

if __name__ == "__main__":
    setup()
