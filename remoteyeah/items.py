import scrapy


class RemoteJobItem(scrapy.Item):
    job_id = scrapy.Field()
    title = scrapy.Field()
    company = scrapy.Field()
    job_url = scrapy.Field()
    date_posted_iso = scrapy.Field()   # exact JSON-LD datePosted
    posted_relative = scrapy.Field()   # visible "7 hours ago" text (fallback)
    locations = scrapy.Field()         # applicantLocationRequirements names
    location_type = scrapy.Field()     # jobLocationType, e.g. TELECOMMUTE
    employment_types = scrapy.Field()  # employmentType list, e.g. ["FULL_TIME"]
    description = scrapy.Field()
    skills = scrapy.Field()
    tags = scrapy.Field()
