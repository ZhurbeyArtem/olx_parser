"""
Запуск::
    pip install -r requirements.txt
    python olx_parser.py --pages 1 --workers 3 --output output.csv
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import logging
import re
import sys
from dataclasses import dataclass, asdict
from typing import Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException


DEFAULT_CATEGORY_URL = "https://www.olx.ua/uk/nedvizhimost/kvartiry/"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
REQUEST_TIMEOUT = 20
DETAIL_LOAD_TIMEOUT = 15
CATALOG_DELAY_SEC = 0.5

CSV_FIELDS = [
    "url",
    "title",
    "price",
    "currency",
    "city",
    "district",
    "area_m2",
    "rooms",
    "floor",
    "total_floors",
    "posted_at",
]

log = logging.getLogger("olx")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class Listing:
    url: str
    title: Optional[str] = None
    price: Optional[float] = None
    currency: Optional[str] = None
    city: Optional[str] = None
    district: Optional[str] = None
    area_m2: Optional[float] = None
    rooms: Optional[int] = None
    floor: Optional[int] = None
    total_floors: Optional[int] = None
    posted_at: Optional[str] = None


# ---------------------------------------------------------------------------
# Field parsers
# ---------------------------------------------------------------------------

PRICE_NUM_RE = re.compile(r"\d[\d\s.,]*")
AREA_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*м[\u00b2²2]")
ROOMS_RE = re.compile(r"(\d+)\s*-?\s*к[\w-]*\s*кв", re.I)
CURRENCY_TOKENS: tuple[tuple[str, str], ...] = (
    ("грн", "UAH"),
    ("uah", "UAH"),
    ("$", "USD"),
    ("usd", "USD"),
    ("€", "EUR"),
    ("eur", "EUR"),
)


def _parse_price(raw: str) -> tuple[Optional[float], Optional[str]]:
    if not raw:
        return None, None
    s = raw.replace("\xa0", " ")
    num: Optional[float] = None
    m = PRICE_NUM_RE.search(s)
    if m:
        cleaned = m.group(0).strip(" .,").replace(" ", "")
        if "," in cleaned and "." in cleaned:
            cleaned = cleaned.replace(",", "")
        elif "," in cleaned:
            parts = cleaned.split(",")
            if len(parts) >= 2 and len(parts[-1]) == 3 and parts[-1].isdigit():
                cleaned = cleaned.replace(",", "")
            else:
                cleaned = cleaned.replace(",", ".")
        if cleaned.count(".") > 1:
            head, _, tail = cleaned.rpartition(".")
            cleaned = head.replace(".", "") + "." + tail
        try:
            num = float(cleaned)
        except ValueError:
            num = None
    cur: Optional[str] = None
    low = s.lower()
    for token, code in CURRENCY_TOKENS:
        if token in low:
            cur = code
            break
    return num, cur


def _parse_area(raw: str) -> Optional[float]:
    if not raw:
        return None
    m = AREA_RE.search(raw.replace(",", "."))
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _parse_int(raw: object) -> Optional[int]:
    if raw is None:
        return None
    m = re.search(r"\d+", str(raw))
    return int(m.group(0)) if m else None


# ---------------------------------------------------------------------------
# Catalog (requests + bs4)
# ---------------------------------------------------------------------------


def fetch_catalog_page(category_url: str, page: int) -> list[Listing]:
    url = category_url if page == 1 else f"{category_url.rstrip('/')}/?page={page}"
    log.info("catalog: GET %s", url)
    r = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "uk,en;q=0.8"},
        timeout=REQUEST_TIMEOUT,
    )
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "lxml")

    cards = soup.select('div[data-cy="l-card"]')
    log.info("catalog: page %d -> %d cards", page, len(cards))

    out: list[Listing] = []
    seen_urls: set[str] = set()
    for card in cards:
        link = card.select_one("a[href]")
        if not link:
            continue
        href = link.get("href", "") or ""
        if not href or href.startswith("#"):
            continue
        full_url = urljoin("https://www.olx.ua", href.split("?")[0])
        if "/d/uk/obyavlenie/" not in full_url and "/d/obyavlenie/" not in full_url:
            continue
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        title_el = card.select_one("h4, h6")
        title = title_el.get_text(strip=True) if title_el else None

        price_el = card.select_one('[data-testid="ad-price"]')
        price, currency = _parse_price(
            price_el.get_text(" ", strip=True) if price_el else ""
        )

        loc_el = card.select_one('[data-testid="location-date"]')
        city: Optional[str] = None
        district: Optional[str] = None
        posted_at: Optional[str] = None
        if loc_el:
            loc_text = loc_el.get_text(" ", strip=True)
            parts = [p.strip() for p in loc_text.split(" - ")]
            if parts:
                place = parts[0]
                if "," in place:
                    city_part, district_part = place.split(",", 1)
                    city = city_part.strip()
                    district = district_part.strip()
                else:
                    city = place
                if len(parts) > 1:
                    posted_at = parts[-1]

        area_el = card.select_one(
            'span.css-643j0o, p[data-testid="ad-card-area"], span[title*="м²"]'
        )
        area = _parse_area(area_el.get_text(" ", strip=True)) if area_el else None
        if area is None and title:
            area = _parse_area(title)

        rooms: Optional[int] = None
        if title:
            rm = ROOMS_RE.search(title)
            if rm:
                rooms = int(rm.group(1))

        out.append(
            Listing(
                url=full_url,
                title=title,
                price=price,
                currency=currency,
                city=city,
                district=district,
                area_m2=area,
                rooms=rooms,
                posted_at=posted_at,
            )
        )
    return out


# ---------------------------------------------------------------------------
# Detail scraper (selenium + JS)
# ---------------------------------------------------------------------------


def build_driver(headed: bool = False) -> webdriver.Chrome:
    opts = ChromeOptions()
    if not headed:
        opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--disable-blink-features=AutomationControlled")
    opts.add_argument("--window-size=1280,1000")
    opts.add_argument(f"--user-agent={USER_AGENT}")
    opts.add_argument("--lang=uk-UA")
    opts.set_capability("pageLoadStrategy", "eager")
    return webdriver.Chrome(options=opts)

DETAILS_JS = r"""
const out = {};
const sel = [
    '[data-testid="ad-parameters-container"] p',
    'ul.css-px2lod li',
    '[data-cy="ad_params"] li',
    '[data-cy="ad-parameters-container"] p'
];
const items = document.querySelectorAll(sel.join(', '));
items.forEach(el => {
    const txt = (el.innerText || el.textContent || '').trim();
    if (!txt) return;
    const idx = txt.indexOf(':');
    let key, val;
    if (idx >= 0) {
        key = txt.slice(0, idx).trim().toLowerCase();
        val = txt.slice(idx + 1).trim();
    } else {
        key = txt.toLowerCase();
        val = txt;
    }
    if (key) out[key] = val;
});
const priceEl = document.querySelector(
    '[data-testid="ad-price-container"], [data-testid="ad-price"], h3.css-12vqlj3'
);
if (priceEl) out['__price'] = (priceEl.innerText || '').trim();
const locEl = document.querySelector(
    '[data-testid="map-aside-section"] p, .css-1cju8pu, [data-testid="location-date"]'
);
if (locEl) out['__loc'] = (locEl.innerText || '').trim();
return out;
"""


def _pick(d: dict, *keys: str) -> Optional[str]:
    for needle in keys:
        for actual_key, val in d.items():
            if needle in actual_key:
                return val
    return None


def enrich_blocking(
    driver: webdriver.Chrome, stub: Listing, retries: int = 1
) -> Listing:
    """Відкрити сторінку оголошення, дочекатись параметрів і витягти дані."""
    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            driver.get(stub.url)
            WebDriverWait(driver, DETAIL_LOAD_TIMEOUT).until(
                EC.presence_of_element_located(
                    (
                        By.CSS_SELECTOR,
                        '[data-testid="ad-parameters-container"], '
                        "ul.css-px2lod, "
                        '[data-cy="ad_params"]',
                    )
                )
            )
            data: dict = driver.execute_script(DETAILS_JS) or {}
            log.debug("details(%s): %s", stub.url, data)

            stub.floor = stub.floor or _parse_int(_pick(data, "поверх", "этаж"))
            stub.total_floors = stub.total_floors or _parse_int(
                _pick(data, "поверховість", "этажность")
            )
            if stub.rooms is None:
                stub.rooms = _parse_int(
                    _pick(data, "кількість кімнат", "количество комнат")
                )
            if stub.area_m2 is None:
                area_raw = _pick(data, "загальна площа", "общая площадь", "площа")
                if area_raw:
                    stub.area_m2 = _parse_area(area_raw)
            if stub.price is None and "__price" in data:
                p, c = _parse_price(data["__price"])
                stub.price = p
                stub.currency = c or stub.currency
            return stub
        except (TimeoutException, WebDriverException) as e:
            last_exc = e
            log.warning(
                "enrich attempt %d failed for %s: %s",
                attempt + 1,
                stub.url,
                e.__class__.__name__,
            )
    log.error("giving up on %s: %s", stub.url, last_exc)
    return stub


# ---------------------------------------------------------------------------
# Async orchestration
# ---------------------------------------------------------------------------


async def _worker(
    name: str,
    driver: webdriver.Chrome,
    queue: "asyncio.Queue[Optional[Listing]]",
    csv_writer: csv.DictWriter,
    csv_lock: asyncio.Lock,
    counter: list[int],
) -> None:
    while True:
        stub = await queue.get()
        try:
            if stub is None:
                return
            log.info("[%s] -> %s", name, stub.url)
            enriched = await asyncio.to_thread(enrich_blocking, driver, stub)
            row = {k: v for k, v in asdict(enriched).items() if k in CSV_FIELDS}
            async with csv_lock:
                csv_writer.writerow(row)
                counter[0] += 1
        except Exception:
            log.exception("[%s] worker error", name)
        finally:
            queue.task_done()


async def run(args: argparse.Namespace) -> int:
    log.info(
        "config: pages=%d workers=%d output=%s headed=%s",
        args.pages,
        args.workers,
        args.output,
        args.headed,
    )

    stubs: list[Listing] = []
    for page in range(1, args.pages + 1):
        try:
            page_items = await asyncio.to_thread(
                fetch_catalog_page, args.category_url, page
            )
        except requests.RequestException:
            log.exception("catalog page %d failed", page)
            continue
        stubs.extend(page_items)
        if page < args.pages:
            await asyncio.sleep(CATALOG_DELAY_SEC)

    log.info("catalog: total stubs = %d", len(stubs))
    if not stubs:
        log.error("nothing parsed from catalog; check selectors / network")
        return 2

    log.info("starting %d driver(s)...", args.workers)
    drivers: list[webdriver.Chrome] = await asyncio.gather(
        *[asyncio.to_thread(build_driver, args.headed) for _ in range(args.workers)]
    )

    queue: "asyncio.Queue[Optional[Listing]]" = asyncio.Queue()
    for s in stubs:
        queue.put_nowait(s)
    for _ in drivers:
        queue.put_nowait(None)

    csv_lock = asyncio.Lock()
    counter = [0]

    with open(args.output, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        try:
            await asyncio.gather(
                *[
                    _worker(f"w{i}", drv, queue, writer, csv_lock, counter)
                    for i, drv in enumerate(drivers)
                ]
            )
        finally:
            for d in drivers:
                try:
                    await asyncio.to_thread(d.quit)
                except Exception:
                    log.exception("driver.quit failed")

    log.info("done: wrote %d rows to %s", counter[0], args.output)
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="OLX.ua apartment listings parser (Selenium + asyncio).",
    )
    p.add_argument(
        "--pages", type=int, default=1,
        help="Скільки сторінок каталогу обійти (default: 1).",
    )
    p.add_argument(
        "--workers", type=int, default=3,
        help="Скільки паралельних Selenium-драйверів (default: 3).",
    )
    p.add_argument(
        "--output", type=str, default="output.csv",
        help="Файл результату (default: output.csv).",
    )
    p.add_argument(
        "--category-url", type=str, default=DEFAULT_CATEGORY_URL,
        help="URL категорії OLX (default: квартири по всій Україні).",
    )
    p.add_argument(
        "--headed", action="store_true",
        help="Показувати вікно браузера (для дебагу).",
    )
    p.add_argument(
        "-v", "--verbose", action="store_true",
        help="DEBUG-логування.",
    )
    return p.parse_args(argv)


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        log.warning("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
