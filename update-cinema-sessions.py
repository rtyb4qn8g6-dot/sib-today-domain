"""Publish public cinema showtimes and ticket links for the Novosibirsk region."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
import json
from pathlib import Path
import re
from urllib.parse import parse_qs, urljoin, urlsplit
from urllib.request import Request, urlopen

NOVOSIBIRSK = timezone(timedelta(hours=7))
YANDEX = "https://afisha.yandex.ru"
CINEMA_PARK = "https://kinoteatr.ru/raspisanie-kinoteatrov/novosibirsk/"
YANDEX_VENUES = {
    "pobeda": "/novosibirsk/cinema/places/pobeda-novosibirsk",
    "kino-karo-galereya": "/novosibirsk/cinema/places/karo-10-galereia",
    "kino-edem": "/novosibirsk/cinema/places/edem",
    "kino-orion-berdsk": "/novosibirsk/cinema/places/orion-berdsk",
    "kino-rossiya-iskitim": "/iskitim/cinema/places/rossia-iskitim",
}
PARK_VENUES = {
    "kino-cinema-park-aura": "aura",
    "kino-cinema-park-royal": "royal-park",
    "kino-cinema-park-sun-city": "san-city",
}


def fetch(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "ru"})
    with urlopen(request, timeout=12) as response:
        return response.read(8_000_000).decode("utf-8", errors="replace")


def booking_url(url, host, parameter):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == host and bool(parse_qs(parts.query).get(parameter))


def session(title, start, url, price):
    result = {"title": unescape(title).strip(), "startsAt": start.isoformat(timespec="seconds"), "bookingUrl": url}
    if str(price).isdigit() and 0 < int(price) < 100_000:
        result["price"] = int(price)
    return result


def yandex_sessions(page, first, last):
    for markup in re.findall(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            place = json.loads(markup)
        except ValueError:
            continue
        if not isinstance(place, dict) or place.get("@type") != "Place":
            continue
        for film in place.get("event", []):
            title = film.get("name")
            if not title:
                continue
            for offer in (film.get("offers") or {}).get("offers", []):
                url = offer.get("url", "")
                if offer.get("availability") != "https://schema.org/InStock" or not booking_url(url, "afisha.yandex.ru", "sessionKey"):
                    continue
                try:
                    start = datetime.fromisoformat(offer["availabilityStarts"])
                except (KeyError, TypeError, ValueError):
                    continue
                start = start.astimezone(NOVOSIBIRSK) if start.tzinfo else start.replace(tzinfo=NOVOSIBIRSK)
                if first <= start.date() <= last:
                    yield session(title, start, url, offer.get("price"))


def park_sessions(page, url, date):
    films = re.split(r'data-gtm-ga4-list-item-name="([^"]+)"', page)
    for title, block in zip(films[1::2], films[2::2]):
        for href, body in re.findall(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', block, re.S):
            booking = urljoin(url, unescape(href))
            target = urlsplit(booking)
            if not booking_url(booking, "kinoteatr.ru", "openWidget") or target.path != urlsplit(url).path:
                continue
            if parse_qs(target.query).get("date") != [date.isoformat()]:
                continue
            time = re.search(r'class="shedule_session_time"[^>]*>\s*([0-2]\d:[0-5]\d)\s*<', body)
            if not time:
                continue
            try:
                start = datetime.fromisoformat(f"{date}T{time[1]}").replace(tzinfo=NOVOSIBIRSK)
            except ValueError:
                continue
            price = re.search(r'class="shedule_session_price"[^>]*>\s*(?:от\s+)?([\d\s\u00a0]+)', body)
            yield session(title, start, booking, "".join(price[1].split()) if price else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    now = datetime.now(NOVOSIBIRSK)
    first, last = now.date(), now.date() + timedelta(days=6)
    requests = [(venue, YANDEX + path, None) for venue, path in YANDEX_VENUES.items()]
    for venue, slug in PARK_VENUES.items():
        for offset in range(2):
            date = first + timedelta(days=offset)
            requests.append((venue, f"{CINEMA_PARK}{slug}/?date={date}", date))

    def load(job):
        venue, url, date = job
        try:
            page = fetch(url)
            results = park_sessions(page, url, date) if date else yandex_sessions(page, first, last)
            return venue, list(results)
        except Exception as error:
            print(f"{venue}: {type(error).__name__}")
            return venue, []

    venues = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for venue, results in pool.map(load, requests):
            if results:
                venues.setdefault(venue, {}).update((entry["bookingUrl"], entry) for entry in results)
    if not venues and args.output.is_file():
        print("Cinema: keeping the published snapshot because all sources are unavailable")
        return
    payload = {"updatedAt": now.isoformat(timespec="seconds"), "venues": {
        venue: sorted(entries.values(), key=lambda entry: (entry["startsAt"], entry["title"]))
        for venue, entries in venues.items()
    }}
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(f"Cinema: {sum(map(len, venues.values()))} sessions across {len(venues)} venues")


if __name__ == "__main__":
    main()
