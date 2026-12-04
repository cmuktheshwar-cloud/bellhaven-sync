"""Step 1 - scrape every Bellhaven community from the public website.

Where locations can appear:
  * /communities?page=N  - the paginated directory (we follow pages until no new links appear)
  * /                    - the homepage, which features new communities that may NOT
                           be in the directory yet (Bellhaven Meadows of Findlay was one)
Each location's detail page has an <h1> name and a <dl> with Address / Care Offerings / Phone.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import config

CITY_LINE = re.compile(r"^(?P<city>.+?),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5})")


@dataclass
class Location:
    slug: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list[str] = field(default_factory=list)
    phone: str = ""
    url: str = ""
    found_on: str = ""  # "directory" or "homepage"

    def to_dict(self) -> dict:
        return asdict(self)


def _get(session: requests.Session, url: str, retries: int = 3) -> str:
    for attempt in range(retries):
        try:
            resp = session.get(url, timeout=20)
            resp.raise_for_status()
            return resp.text
        except requests.RequestException:
            if attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("unreachable")


def _community_links(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = []
    for a in soup.select('a[href^="/communities/"]'):
        href = a["href"].split("?")[0].rstrip("/")
        if href not in links:
            links.append(href)
    return links


def parse_detail(html: str, url: str, found_on: str) -> Location:
    soup = BeautifulSoup(html, "html.parser")
    name = soup.find("h1").get_text(strip=True)
    fields: dict[str, object] = {}
    for dt in soup.find_all("dt"):
        dd = dt.find_next_sibling("dd")
        if dd is None:
            continue
        label = dt.get_text(strip=True)
        if label == "Care Offerings":
            badges = [b.get_text(strip=True) for b in dd.select(".badge")]
            fields[label] = badges or [dd.get_text(strip=True)]
        else:
            # keep <br> line breaks so street and "City, ST ZIP" stay separate
            fields[label] = [ln.strip() for ln in dd.get_text("\n").splitlines() if ln.strip()]

    address_lines = fields.get("Address", [])
    street, city, state, zip_ = "", "", "", ""
    for line in address_lines:
        m = CITY_LINE.match(line)
        if m:
            city, state, zip_ = m["city"], m["state"], m["zip"]
        elif not street:
            street = line
    phone = " ".join(fields.get("Phone", []))
    return Location(
        slug=url.rstrip("/").split("/")[-1], name=name, street=street, city=city,
        state=state, zip=zip_, care_offerings=list(fields.get("Care Offerings", [])),
        phone=phone, url=url, found_on=found_on,
    )


def scrape(base_url: str = config.BASE_URL, session: requests.Session | None = None,
           max_pages: int = 50) -> list[Location]:
    session = session or requests.Session()
    found: dict[str, str] = {}  # path -> where we found it

    for page in range(1, max_pages + 1):
        url = f"{base_url}/communities" + (f"?page={page}" if page > 1 else "")
        new = [p for p in _community_links(_get(session, url)) if p not in found]
        if not new:
            break  # past the last page (or the site repeats its last page)
        for p in new:
            found[p] = "directory"

    for p in _community_links(_get(session, base_url + "/")):
        found.setdefault(p, "homepage")

    locations = []
    for path, where in found.items():
        url = urljoin(base_url + "/", path.lstrip("/"))
        loc = parse_detail(_get(session, url), url, where)
        if not (loc.street and loc.zip):
            raise ValueError(f"Could not parse an address on {url} - page layout may have changed")
        locations.append(loc)
    return locations


if __name__ == "__main__":
    for loc in scrape():
        print(f"{loc.name:<50} {loc.street}, {loc.city}, {loc.state} {loc.zip}  [{', '.join(loc.care_offerings)}]  ({loc.found_on})")
