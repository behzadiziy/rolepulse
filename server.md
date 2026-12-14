Deploying this to a CentOS server is straightforward, especially since we are using `uv`. Since you mentioned earlier that you have a repository, I will assume you are using Git to transfer your code.

Here is the step-by-step production deployment guide for your CentOS server.

### Step 1: Transfer Your Code to the Server
SSH into your CentOS server. Create a directory for your project (e.g., in `/opt` or your home directory) and clone your repository.

```bash
# Example: Using the /opt directory (standard for custom software)
sudo mkdir -p /opt/remoteyeah
sudo chown $USER:$USER /opt/remoteyeah
cd /opt/remoteyeah

# Clone your code (or use scp to copy files from your local machine)
git clone https://github.com/yourusername/remoteyeah.git .
```

### Step 2: Upload Secrets (Do Not Use Git for These!)
Because `.env` and `credentials.json` contain sensitive API keys, you should **never** commit them to your repository. You need to create them directly on the server.

```bash
# 1. Create the .env file
nano .env
```
Paste your production settings:
```ini
EXECUTION_MODE=DAILY
TARGET_ROLES="PHP, Laravel, DevOps Engineer, Machine Learning"
GSPREAD_CREDENTIALS_FILE=credentials.json
GSPREAD_SHEET_NAME=RemoteYeahJobs
TELEGRAM_BOT_TOKEN=your_real_bot_token
TELEGRAM_CHAT_ID=your_real_chat_id
```
Save and exit (`CTRL+O`, `Enter`, `CTRL+X`).

```bash
# 2. Create the credentials.json file
nano credentials.json
```
Paste the exact JSON from your Google Cloud Service Account. Save and exit.

### Step 3: Install `uv` and Setup Python 3.11
CentOS uses `yum` or `dnf`, but Astral’s `uv` handles Python versioning automatically, which makes this incredibly easy.

```bash
# 1. Install uv
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Refresh your terminal to load uv into your PATH
source $HOME/.cargo/env

# 3. Create a virtual environment specifically with Python 3.11
uv venv --python 3.11

# 4. Activate the virtual environment
source .venv/bin/activate

# 5. Install your dependencies blazingly fast
uv pip install scrapy scrapy-impersonate gspread python-dotenv requests
```

### Step 4: Perform a Dry-Run
Before you automate it, verify that the CentOS firewall isn't blocking Google Sheets or Telegram, and that your paths are correct.

```bash
# Run the spider manually
scrapy crawl remoteyeah
```
Watch the terminal. Once it finishes, verify that you received the Telegram message and that the SQLite Batch Sync uploaded the data to Google Sheets. 

### Step 5: Automate via Cronjob (Recurring Monitoring)
Now, we schedule the spider to run hands-off. Because the spider automatically stops scraping as soon as it reaches previously saved jobs in Google Sheets, running frequently is extremely lightweight and fast.

Run the crontab editor:
```bash
crontab -e
```

Add your desired schedule to the bottom of the file:

```bash
# Option A: Run RemoteYeah scraper every 2 hours
0 */2 * * * cd /opt/remoteyeah && source .venv/bin/activate && scrapy crawl remoteyeah >> /opt/remoteyeah/scraper.log 2>&1

# Option B: Run RemoteYeah scraper every hour
0 * * * * cd /opt/remoteyeah && source .venv/bin/activate && scrapy crawl remoteyeah >> /opt/remoteyeah/scraper.log 2>&1
```

*Note: By chaining `cd` and `source`, we guarantee Cron finds the `uv` environment. We also redirect all logs to `scraper.log` for debugging.*

Save and exit. 

### 🎉 Deployment Complete!
Your Data Engineering pipeline is now fully in production. 
* It runs safely via SQLite.
* It reads exact posting dates from each job page's structured data.
* It deduplicates via Google Sheets in O(1) time.
* It batch-appends categorized data cleanly to specific tabs.
* It automatically alerts you on Telegram.