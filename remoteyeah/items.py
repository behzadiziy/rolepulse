import scrapy

class RemoteJobItem(scrapy.Item):
    job_id = scrapy.Field()
    title = scrapy.Field()
    company = scrapy.Field()
    posted_date = scrapy.Field()
    job_age = scrapy.Field()
    job_url = scrapy.Field()
    tags = scrapy.Field()
    scraped_date = scrapy.Field()