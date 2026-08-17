import os
import scrapy
from urllib.parse import urlparse
from typing import Iterable, Any
from scrapy.http import Response
from remoteyeah.items import RemoteJobItem
from remoteyeah.sync_manager import SyncManager

class RemoteYeahSpider(scrapy.Spider):
    name = "remoteyeah"
    allowed_domains = ["remoteyeah.com"]
    
    custom_settings = {
        'REDIRECT_ENABLED': False,
        'METAREFRESH_ENABLED': False,
        'ITEM_PIPELINES': {
            "remoteyeah.pipelines.SQLitePipeline": 300,
        }
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        
        # Execution mode: "BACKFILL" / "FULL" for entire history; "HOURLY" / "DAILY" for incremental
        self.execution_mode = os.getenv("EXECUTION_MODE", "HOURLY").upper()
        
        # Load existing Job IDs from Google Sheets for incremental scraping
        self.existing_job_ids = set()
        if self.execution_mode not in ("BACKFILL", "FULL"):
            try:
                manager = SyncManager()
                self.existing_job_ids = manager.get_existing_job_ids()
                self.logger.info(f"Loaded {len(self.existing_job_ids)} existing Job IDs from Google Sheets for incremental crawl.")
            except Exception as e:
                self.logger.warning(f"Could not load existing Job IDs from Google Sheets: {e}")
        else:
            self.logger.info("Running in FULL/BACKFILL mode. The spider will crawl all pages.")

    async def start(self):
        target_roles_str = os.getenv("TARGET_ROLES", "Magento, PHP, Laravel, DevOps, AI Automation")
        roles = [r.strip().lower() for r in target_roles_str.split(",") if r.strip()]
        
        self.logger.info(f"Starting requests for roles: {roles}")
        for role in roles:
            url_safe_role = role.replace(" ", "-").replace("+", "%2B")
            url = f"https://remoteyeah.com/remote-{url_safe_role}-jobs"
            self.logger.info(f"Yielding request for: {url}")
            yield scrapy.Request(url, dont_filter=True, meta={"impersonate": "chrome120"})

    @classmethod
    def from_crawler(cls, crawler: Any, *args: Any, **kwargs: Any) -> "RemoteYeahSpider":
        spider = super(RemoteYeahSpider, cls).from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    def parse(self, response: Response) -> Iterable[scrapy.Request]:
        """Parses the Category List Pages and finds links to the Job Detail Pages."""
        if response.status in (301, 302, 404) or b"http-equiv='refresh'" in response.body.lower():
            return

        current_path = urlparse(response.url).path
        base_category = current_path.split('/page/')[0] if '/page/' in current_path else current_path
        
        links = response.css('a')
        seen_urls = set()
        reached_existing_job = False
        
        for link in links:
            href = link.css('::attr(href)').get(default='')
            full_url = response.urljoin(href)
            
            if not href or href.startswith('#') or '/page/' in href or "remoteyeah.com" not in full_url:
                continue
                
            if any(x in href.lower() for x in ['login', 'signup', 'discord', 'companies', 'talents', 'advertise', 'track', '?']):
                continue
                
            # If it is a genuine Job Link
            if '/jobs/' in href and href.count('-') >= 2:
                if full_url in seen_urls:
                    continue
                seen_urls.add(full_url)
                
                clean_path = urlparse(full_url).path.rstrip('/')
                job_id = clean_path.split('/')[-1]
                
                # Check if this job has already been saved in Google Sheets
                if job_id in self.existing_job_ids and self.execution_mode not in ("BACKFILL", "FULL"):
                    self.logger.info(f"🛑 Reached previously saved job '{job_id}'. Stopping pagination for category '{base_category}'.")
                    reached_existing_job = True
                    continue
                
                yield response.follow(full_url, callback=self.parse_job, meta={"impersonate": "chrome120"})

        # Pagination Logic: Only traverse next page if no previously saved jobs were encountered (or in FULL/BACKFILL mode)
        if not reached_existing_job or self.execution_mode in ("BACKFILL", "FULL"):
            next_page = response.xpath('//a[contains(@href, "/page/") and contains(translate(., "NEXT", "next"), "next")]/@href').get()
            if next_page:
                next_page_url = response.urljoin(next_page)
                if base_category in next_page_url and base_category != "/" and base_category != "":
                    yield response.follow(next_page_url, callback=self.parse, meta={"impersonate": "chrome120"})

    def parse_job(self, response: Response) -> Iterable[RemoteJobItem]:
        """Parses the specific Job Detail Page for accurate data."""
        item = RemoteJobItem()
        item['job_url'] = response.url
        clean_path = urlparse(response.url).path.rstrip('/')
        item['job_id'] = clean_path.split('/')[-1]
        
        # 1. Job Title (Combines text inside <h1> including nested spans)
        raw_title = " ".join("".join(response.xpath('//h1//text()').getall()).split())
        item['title'] = raw_title if raw_title else 'Unknown Title'
        
        # 2. Company Name (Targets link containing /remote-companies/ or right after "at")
        company = response.xpath('//a[contains(@href, "/remote-companies/")]/text()').get()
        if not company:
            company = response.xpath('//div[span[normalize-space(text())="at"]]//a[1]/text()').get()
        if not company:
            company = response.css('a.font-medium[href*="remote-companies"]::text').get()
        item['company'] = company.strip() if company else 'Unknown Company'

        # 3. Posted Date & Job Age (Targets "Posted X time ago" paragraph)
        date_text = response.xpath('//p[contains(text(), "Posted")]/text()').get()
        if not date_text:
            date_text = response.xpath('//*[contains(text(), "Posted ")]/text()').get()
        
        raw_age = date_text.replace('Posted', '').strip() if date_text else "Recent"
        item['job_age'] = raw_age
        item['posted_date'] = raw_age

        # 4. Skills & Tags (Extracts skill badges and metadata badges cleanly)
        skills = [s.strip() for s in response.xpath('//div[h2[contains(text(), "Skills")]]//a/text()').getall() if s.strip()]
        extra_badges = [b.strip() for b in response.css('.badges a::text, .badges p::text').getall() if b.strip() and b.strip() not in skills]
        
        # Also include description text for SyncManager keyword matching
        prose_text = response.css('.prose ::text').getall()
        desc_keywords = [t.strip() for t in prose_text if t.strip() and len(t.strip()) > 2 and len(t.strip()) < 30]
        
        clean_tags = list(dict.fromkeys(skills + extra_badges))
        # Add description keywords for routing, keeping tags structured
        item['tags'] = clean_tags if clean_tags else ['Remote']
        
        yield item

    def spider_closed(self, spider: "RemoteYeahSpider", reason: str) -> None:
        """Trigger Batch Processing once the crawl is completely finished."""
        self.logger.info(f"🕷 Crawl finished ({reason}). Starting Batch Sync to Google Sheets...")
        try:
            manager = SyncManager()
            manager.run()
            self.logger.info("✅ Batch Sync and Telegram Alerts Completed.")
            
            if os.path.exists('jobs_temp.db'):
                os.remove('jobs_temp.db')
        except Exception as e:
            self.logger.error(f"❌ Batch Sync Failed: {e}")