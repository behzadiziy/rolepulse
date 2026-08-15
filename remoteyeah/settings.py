import os
from dotenv import load_dotenv

load_dotenv()

BOT_NAME = "remoteyeah"
SPIDER_MODULES = ["remoteyeah.spiders"]
NEWSPIDER_MODULE = "remoteyeah.spiders"

# Crawl responsibly by identifying yourself on the user-agent
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
ROBOTSTXT_OBEY = False
DOWNLOAD_DELAY = 1.5
CONCURRENT_REQUESTS = 4

# Item Pipelines
ITEM_PIPELINES = {
    "remoteyeah.pipelines.SQLitePipeline": 300,
}

# Ensure environment variables are loaded for the Spider
EXECUTION_MODE = os.getenv("EXECUTION_MODE", "HOURLY").upper()

# Default Scrapy Settings
REQUEST_FINGERPRINTER_IMPLEMENTATION = "2.7"
TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"
FEED_EXPORT_ENCODING = "utf-8"