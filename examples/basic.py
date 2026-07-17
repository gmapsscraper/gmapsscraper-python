# Usage: GMAPSSCRAPER_API_KEY=your_key python examples/basic.py
# Get a free key (10 credits): https://gmapsscraper.io/dashboard
import os

from gmapsscraper import GMapsScraper

client = GMapsScraper(os.environ["GMAPSSCRAPER_API_KEY"])

print("Credits remaining:", client.credits()["credits"])

leads = client.scrape(
    "coffee shop in Austin TX",
    email=True,
    on_progress=lambda job: print(f"Job {job['id']}: {job['status']}"),
)

print(f"Found {len(leads)} businesses")
for lead in leads[:5]:
    print(f"- {lead['title']} | {lead['phone']} | {lead['email']} | {lead['website']}")
