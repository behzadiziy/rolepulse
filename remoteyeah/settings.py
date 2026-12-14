import os
from dotenv import load_dotenv

load_dotenv()

BOT_NAME = "remoteyeah"
SPIDER_MODULES = ["remoteyeah.spiders"]
NEWSPIDER_MODULE = "remoteyeah.spiders"

# Crawl responsibly by identifying yourself on the user-agent
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
ROBOTSTXT_OBEY = False
DOWNLOAD_DELAY = 1.5
CONCURRENT_REQUESTS = 4

# Default headers to mimic a real browser and avoid 403 blocks
DEFAULT_REQUEST_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.5",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
}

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

# Enable HTTP/2 for better compatibility with WAFs/Cloudflare
DOWNLOAD_HANDLERS = {
    "http": "scrapy_impersonate.ImpersonateDownloadHandler",
    "https": "scrapy_impersonate.ImpersonateDownloadHandler",
}