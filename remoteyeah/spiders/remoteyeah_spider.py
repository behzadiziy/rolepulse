import os
from typing import Any, Iterable
from urllib.parse import urlparse

import scrapy
from scrapy.http import Response

from remoteyeah.extract import extract_job, job_id_from_url
from remoteyeah.items import RemoteJobItem
from remoteyeah.pipelines import STAGING_DB_PATH
from remoteyeah.sync_manager import SyncManager

IMPERSONATE = {"impersonate": "chrome120"}
REDIRECT_STATUSES = [301, 302, 303, 307, 308]
FULL_MODES = ("BACKFILL", "FULL")


class RemoteYeahSpider(scrapy.Spider):
    name = "remoteyeah"
    allowed_domains = ["remoteyeah.com"]

    custom_settings = {
        "REDIRECT_ENABLED": False,
        "METAREFRESH_ENABLED": False,
        "ITEM_PIPELINES": {"remoteyeah.pipelines.SQLitePipeline": 300},
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # "BACKFILL" / "FULL" crawl every page; "HOURLY" / "DAILY" stop at the first already-saved job.
        self.execution_mode = os.getenv("EXECUTION_MODE", "HOURLY").split("#")[0].strip().upper()
        self.dry_run = os.getenv("SYNC_DRY_RUN", "").strip().lower() in ("1", "true", "yes")

        # IDs in ANY tab (category tabs, Archive, Excluded) count as "already seen".
        self.existing_job_ids: set = set()
        if self.execution_mode not in FULL_MODES:
            try:
                self.existing_job_ids = SyncManager().get_existing_job_ids()
                self.logger.info(f"Loaded {len(self.existing_job_ids)} existing Job IDs from Google Sheets for incremental crawl.")
            except Exception as e:
                self.logger.warning(f"Could not load existing Job IDs from Google Sheets: {e}")
        else:
            self.logger.info("Running in FULL/BACKFILL mode. The spider will crawl all pages.")

    async def start(self):
        target_roles_str = os.getenv("TARGET_ROLES", "Magento, PHP, Laravel, DevOps Engineer, AI Automation")
        roles = [r.strip().lower() for r in target_roles_str.split(",") if r.strip()]

        self.logger.info(f"Starting requests for roles: {roles}")
        for role in roles:
            url_safe_role = role.replace(" ", "-").replace("+", "%2B")
            url = f"https://remoteyeah.com/remote-{url_safe_role}-jobs"
            yield scrapy.Request(
                url,
                dont_filter=True,
                meta={**IMPERSONATE, "role": role, "handle_httpstatus_list": REDIRECT_STATUSES + [404]},
            )

    @classmethod
    def from_crawler(cls, crawler: Any, *args: Any, **kwargs: Any) -> "RemoteYeahSpider":
        spider = super(RemoteYeahSpider, cls).from_crawler(crawler, *args, **kwargs)
        crawler.signals.connect(spider.spider_closed, signal=scrapy.signals.spider_closed)
        return spider

    def parse(self, response: Response) -> Iterable[scrapy.Request]:
        """Parse a category listing page and follow its job cards."""
        role = response.meta.get("role", "?")
        if response.status != 200:
            location = response.headers.get("Location", b"").decode(errors="replace")
            self.logger.error(
                f"❌ Role '{role}' has no RemoteYeah category page ({response.url} -> HTTP {response.status} {location}). "
                f"Fix TARGET_ROLES; e.g. 'DevOps Engineer', 'PHP', 'Laravel', 'Machine Learning' exist."
            )
            return

        current_path = urlparse(response.url).path
        base_category = current_path.split("/page/")[0]

        # Only the category's own job cards. The left "What's new?" sidebar lists site-wide jobs from
        # other categories; following it scraped unrelated jobs and could stop pagination too early.
        hrefs = response.css("article.job-card a[href*='/jobs/']::attr(href)").getall()
        if not hrefs:
            self.logger.warning(f"No job cards found on {response.url}; the page layout may have changed.")

        reached_existing_job = False
        for href in dict.fromkeys(hrefs):
            full_url = response.urljoin(href)
            job_id = job_id_from_url(full_url)
            if job_id in self.existing_job_ids and self.execution_mode not in FULL_MODES:
                if not reached_existing_job:
                    self.logger.info(f"🛑 Reached previously saved job '{job_id}'. Stopping pagination for '{base_category}'.")
                reached_existing_job = True
                continue
            yield response.follow(full_url, callback=self.parse_job, meta=IMPERSONATE)

        if not reached_existing_job or self.execution_mode in FULL_MODES:
            next_page = response.xpath('//a[contains(@href, "/page/") and contains(translate(., "NEXT", "next"), "next")]/@href').get()
            if next_page:
                next_page_url = response.urljoin(next_page)
                if base_category not in ("", "/") and base_category in next_page_url:
                    yield response.follow(next_page_url, callback=self.parse, meta={**IMPERSONATE, "role": role})

    def parse_job(self, response: Response) -> Iterable[RemoteJobItem]:
        """Parse a job detail page, preferring its JSON-LD JobPosting data."""
        data = extract_job(response)
        item = RemoteJobItem()
        for key, value in data.items():
            item[key] = value
        yield item

    def spider_closed(self, spider: "RemoteYeahSpider", reason: str) -> None:
        """Push the staged jobs to Google Sheets once the crawl is finished."""
        self.logger.info(f"🕷 Crawl finished ({reason}). Starting sync to Google Sheets{' (DRY RUN)' if self.dry_run else ''}...")
        try:
            SyncManager().run(dry_run=self.dry_run)
        except Exception as e:
            # Keep the staging DB so the failure can be inspected; the next crawl starts a fresh one.
            self.logger.error(f"❌ Sync failed, staged jobs kept in {STAGING_DB_PATH}: {e}")
            return
        self.logger.info("✅ Sync completed.")
        if not self.dry_run and os.path.exists(STAGING_DB_PATH):
            os.remove(STAGING_DB_PATH)
