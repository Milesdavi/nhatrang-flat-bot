#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Бот-подборщик квартир в Нячанге (Вьетнам).

Умеет:
  * собирать объявления об аренде квартир из четырёх популярных вьетнамских
    сайтов:
      Chợ Tốt / Nhà Tốt (nhatot.com) — API,
      Mogi.vn, Alonhadat.com.vn, Phongtro123.com — HTML,
  * считать рейтинг 0-100 под задачу "4,5 месяца, до 6 млн VND/мес",
  * показывать в Telegram карточку с 3 фото, ценой, метры, расстояние до моря,
    картой, ссылкой на источник и избранным,
  * обновлять базу раз в сутки (по умолчанию в 09:00) и присылать дайджест
    подписчикам (/daily).

Запуск:
  1) pip install requests
  2) токен от @BotFather в token.txt (или TELEGRAM_BOT_TOKEN)
  3) python bot.py

Без Telegram:
  python bot.py --cli --budget 6000000 --top 10
  python bot.py --cli --budget 6000000 --top 10 --sources chotot,mogi
  python bot.py --svc
"""

import html as htmlmod
import json
import logging
import math
import os
import re
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote_plus

import requests

# ---------------------------------------------------------------- настройки

REGION_V2 = 7044        # провинция Khánh Hòa
AREA_V2 = 704401        # город Nha Trang

DEFAULT_BUDGET = 6_000_000
DEFAULT_HOUSE_BUDGET = 15_000_000
MAX_BUDGET = 25_000_000
MIN_PRICE = 1_500_000

# Только те сайты, которыми реально пользуются вьетнамцы для аренды:
# Chợ Tốt / Nhà Tốt (крупнейшая доска объявлений страны), Mogi.vn (крупный
# портал недвижимости), Alonhadat.com.vn и Phongtro123.com (популярные
# сайты по аренде жилья). Muaban.net и Homedy — старые/малопосещаемые,
# их убрали.
ALL_SOURCES = ["chotot", "mogi", "alonhadat", "phongtro123"]
SOURCE_TITLES = {
    "chotot": "Chợ Tốt",
    "mogi": "Mogi",
    "alonhadat": "Alonhadat",
    "phongtro123": "Phongtro123",
}

BEACH_LINE = [
    (12.2035, 109.1987),
    (12.2180, 109.2015),
    (12.2350, 109.1985),
    (12.2520, 109.1958),
    (12.2700, 109.1935),
    (12.2860, 109.1905),
]
CENTER = (12.2388, 109.1967)

WARD_HINTS = {
    # новые названия после реформы 2025 года
    "bac nha trang": 450,
    "nam nha trang": 650,
    "tay nha trang": 1500,
    "phuong nha trang": 400,
    # исторические кварталы
    "vinh nguyen": 350,
    "vinh hai": 450,
    "vinh phuoc": 350,
    "loc tho": 400,
    "tan lap": 600,
    "phuoc tien": 800,
    "van thanh": 600,
    "phuong sai": 1800,
    "vinh hoa": 700,
    "vinh hiep": 3000,
    "vinh diem trung": 3000,
    "phuoc long": 1200,
    "phuoc hai": 1300,
    "vinh truong": 900,
    "phuoc dong": 3500,
    "ngoc hiep": 2500,
}

CACHE_FILE = "cache_listings.json"
FAV_FILE = "favorites.json"
SUBS_FILE = "subs.json"
SEEN_FILE = "seen.json"
CACHE_VERSION = 6               # 6 = правильные метры и спальни с Chợ Tốt
CACHE_TTL = 24 * 60 * 60          # данные живут сутки
REFRESH_AT = os.environ.get("REFRESH_AT", "09:00")   # время ежедневного обновления

LOG = logging.getLogger("nhatrang")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(message)s",
    datefmt="%H:%M:%S",
)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 " \
     "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
HTTP = {
    "User-Agent": UA,
    "Accept-Language": "vi,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}
HTTP_SESSION = requests.Session()
HTTP_SESSION.headers.update(HTTP)

# ---------------------------------------------------------------- утилиты


def strip_accents(s):
    s = (s or "").replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFD", s)
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def norm(s):
    return strip_accents((s or "").lower())


def clean_text(s):
    s = re.sub(r"(?s)<script.*?</script>", " ", s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", htmlmod.unescape(s)).strip()


def dist_m(lat1, lon1, lat2, lon2):
    k = 111_320.0
    x = (lon2 - lon1) * k * math.cos(math.radians((lat1 + lat2) / 2.0))
    y = (lat2 - lat1) * k
    return math.hypot(x, y)


def point_seg_dist(p, a, b):
    lat, lon = p
    alat, alon = a
    blat, blon = b
    k = 111_320.0
    coslat = math.cos(math.radians(lat))
    px, py = lon * coslat * k, lat * k
    ax, ay = alon * coslat * k, alat * k
    bx, by = blon * coslat * k, blat * k
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    L2 = vx * vx + vy * vy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / L2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def beach_dist(lat, lon):
    if not lat or not lon:
        return None
    best = 1e9
    for i in range(len(BEACH_LINE) - 1):
        best = min(best, point_seg_dist((lat, lon), BEACH_LINE[i], BEACH_LINE[i + 1]))
    return best


def ward_hint(ward):
    w = norm(ward or "")
    for k, v in WARD_HINTS.items():
        if k in w:
            return v
    return None


def vnd(n):
    return "{:,}".format(int(n)).replace(",", " ")


def street_key(s):
    t = norm(s or "")
    t = re.sub(r"\b(duong|pho|street|so)\b", " ", t)
    t = re.sub(r"[^a-z ]", " ", t)
    return re.sub(r"\s+", "", t)[:14]


def parse_vn_date(s):
    """'17:47, 05/08/2026', 'Thứ 2, 09:57 30/12/2024', 'Hôm nay' -> timestamp мс."""
    if not s:
        return 0
    t = norm(s)
    now = time.time() * 1000
    if "hom nay" in t or "vua xong" in t:
        return int(now)
    if "hom qua" in t:
        return int(now - 86_400_000)
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        try:
            return int(datetime(int(m.group(3)), int(m.group(2)), int(m.group(1))).timestamp() * 1000)
        except Exception:
            return 0
    m = re.search(r"(\d{1,2})/(\d{1,2})", s)
    if m:
        try:
            now_dt = datetime.now()
            return int(datetime(now_dt.year, int(m.group(2)), int(m.group(1))).timestamp() * 1000)
        except Exception:
            return 0
    return 0


def parse_money(text):
    """'16 triệu/tháng', '4,5 tr', '850k/đêm', '2 tỷ' -> VND в месяц (или None)."""
    if not text:
        return None
    t = norm(text)
    if "/dem" in t or "/ngay" in t:
        # цена за ночь/сутки — это не помесячная аренда; оставляем, только если есть /thang
        if "/thang" not in t:
            return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ty|ti)\b", t)
    if m:
        return int(float(m.group(1).replace(",", ".")) * 1_000_000_000)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:trieu|tr\b|m\b)", t)
    if m:
        val = float(m.group(1).replace(",", "."))
        if val >= 100:          # "6 m" может значить 6 млн
            return int(val * 1_000_000)
        return int(val * 1_000_000)
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:nghin|ngan|k)\b", t)
    if m:
        return int(float(m.group(1).replace(",", ".")) * 1_000)
    digits = re.sub(r"[^\d]", "", text)
    if len(digits) >= 7:
        return int(digits)
    return None


AREA_RE = re.compile(r"(\d{2,3}(?:[.,]\d)?)\s*(?:m2|m²|m\s*2|met vuong)", re.I)
ROOM_RE = re.compile(r"(\d)\s*(?:pn|phong ngu|bedroom|br)\b", re.I)


def parse_area(text, limit_max=250):
    if not text:
        return None
    m = re.search(r"(?:dien tich|dien tich su dung|dt)\s*[:\-]?\s*(\d{2,3})", norm(text))
    if m and 10 <= int(m.group(1)) <= limit_max:
        return int(m.group(1))
    for m in AREA_RE.finditer(text):
        v = float(m.group(1).replace(",", "."))
        if 10 <= v <= limit_max:
            return int(v)
    return None


def parse_rooms(text):
    if not text:
        return None
    if re.search(r"studio", text, re.I):
        return 0
    m = ROOM_RE.search(text)
    return int(m.group(1)) if m else None


FLEX_WORDS = [
    "linh hoat", "ngan han", "1-3-6", "1 – 3 – 6", "3-6 thang", "3-12 thang",
    "3 – 12", "1-6 thang", "hop dong 3", "tu 1 thang", "thue thang", "1-3-12",
]
RIGID_WORDS = [
    "toi thieu 6 thang", "toi thieu 12", "tu 6 thang tro len", "6-12 thang",
    "6 – 12", "hop dong 6", "hd tu 6", "min 6 month", "tu 6 thang",
]
BALCONY = ["ban cong", "logia", "lo gia"]
AC = ["may lanh", "dieu hoa", "dieu hoà", "air conditioner", "aircon",
      "кондиционер", "кондей", "điều hòa"]
WASHER = ["may giat"]
ELEVATOR = ["thang may"]
NO_LIFT = ["thang bo", "khong co thang may", "walk-up"]
FURNITURE = ["full noi that", "noi that day du", "full nt", "noi that"]
PET = ["thu cung", "pet"]
POOLGYM = ["ho boi", "gym", "pool"]
NO_WINDOW = ["khong ban cong", "khong cua so", "khong co cua so"]
SEA_VIEW = ["view bien", "huong bien", "view pho bien"]
NIGHTLY = ["/dem", "/ngay", "theo dem"]

PHONE_RE = re.compile(r"(?:\+84|0)(?:[ .\-]?\d){9,10}\b")

# для «юг / центр / север», когда в объявлении нет координат
WARDS_NORTH = ("vinh hai", "vinh phuoc", "vinh tho", "vinh hoa", "vinh thanh",
               "bac nha trang")
WARDS_SOUTH = ("vinh truong", "vinh nguyen", "vinh hiep", "nam nha trang",
               "vinh diem", "phuoc dong", "phuoc long", "phuoc hai")
WARDS_CENTER = ("loc tho", "tan lap", "phuoc tien", "van thanh", "phuong sai",
                "phuoc hoa", "tay nha trang", "phuong nha trang", "ngoc hiep")


def has(text, words):
    t = norm(text)
    return any(w in t for w in words)


def parse_contract(*texts):
    t = norm(" ".join([x or "" for x in texts]))
    if any(w in t for w in FLEX_WORDS):
        return "flex"
    if any(w in t for w in RIGID_WORDS):
        return "rigid"
    return None


# ---------------------------------------------------------------- источники


_TL = threading.local()


def _http_session():
    s = getattr(_TL, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(HTTP)
        _TL.session = s
    return s


def http_get(url, timeout=30, tries=3):
    last = None
    for i in range(tries):
        try:
            r = _http_session().get(url, timeout=timeout)
            r.raise_for_status()
            if r.encoding in (None, "ISO-8859-1"):
                r.encoding = "utf-8"
            return r.text
        except Exception as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise last


def fetch_chotot(price_max, house=False):
    # Дома у Chợ Tốt — категория «Nhà ở» (cg=1020), ссылки вида
    # thue-nha-dat-<город>-<провинция>/<id>.htm (формат подсмотрен в Common Crawl).
    cg = 1020 if house else 1010
    slug = "thue-nha-dat" if house else "thue-can-ho-chung-cu"
    api = "https://gateway.chotot.com/v1/public/ad-listing"
    out = []
    offset = 0
    while True:
        params = {
            "cg": cg,
            "region_v2": REGION_V2,
            "area_v2": AREA_V2,
            "type": "u",
            "limit": 50,
            "price": "%d-%d" % (MIN_PRICE, price_max),
            "o": offset,
        }
        data = None
        for attempt in range(3):
            try:
                r = requests.get(api, params=params, timeout=25,
                                 headers={"User-Agent": UA, "Accept": "application/json"})
                data = r.json()
                break
            except Exception as e:
                LOG.warning("chotot попытка %d: %s", attempt + 1, e)
                time.sleep(1.5 * (attempt + 1))
        if data is None:
            break
        ads = data.get("ads") or []
        for a in ads:
            if a.get("type") != "u":
                continue
            body = a.get("body") or ""
            # у Chợ Tốt поле "area" — это id района, а метры лежат в "size"
            area_val = int(a.get("size") or 0) or parse_area((a.get("subject") or "") + " " + body)
            if not area_val or not (8 <= area_val <= 400):
                area_val = parse_area((a.get("subject") or "") + " " + body)
            rooms_val = parse_rooms((a.get("subject") or "") + " " + body)
            if rooms_val is None:
                rooms_val = a.get("rooms")
            out.append({
                "source": "chotot",
                "id": "chotot:%s" % a.get("list_id"),
                "title": (a.get("subject") or "").strip(),
                "price": int(a.get("price") or 0),
                "area": area_val,
                "rooms": rooms_val,
                "ward": a.get("ward_name") or "",
                "street": (a.get("street_name") or "").strip(),
                "address": ", ".join(x for x in ((a.get("street_name") or ""), (a.get("ward_name") or "")) if x),
                "body": body,
                "images": [u for u in (a.get("images") or [])][:6],
                "lat": a.get("latitude"),
                "lon": a.get("longitude"),
                "date_text": a.get("date") or "",
                "date_ts": a.get("list_time") or 0,
                "ptype": "house" if house else "flat",
                "link": "https://www.nhatot.com/%s-thanh-pho-nha-trang-khanh-hoa/%s.htm" % (slug, a.get("list_id")),
            })
        offset += len(ads)
        if not ads or offset >= (data.get("total") or 0) or offset >= 300:
            break
        time.sleep(0.4)
    return out


def fetch_mogi(price_max, pages=8, house=False):
    out = []
    path = "thue-nha-rieng" if house else "thue-can-ho-chung-cu"
    for p in range(1, pages + 1):
        url = "https://mogi.vn/khanh-hoa/%s?p=%d" % (path, p)
        try:
            t = http_get(url)
        except Exception as e:
            LOG.warning("mogi page %s: %s", p, e)
            break
        blocks = re.split(r'<li>\s*<div class="prop-img"', t)[1:]
        if not blocks:
            break
        for b in blocks:
            href = re.search(r'class="link-overlay" href="([^"]+)"', b)
            title = re.search(r'(?s)<h2 class="prop-title">(.*?)</h2>', b)
            addr = re.search(r'(?s)class="prop-addr">(.*?)<', b)
            price = re.search(r'(?s)class="price">(.*?)<', b)
            area = re.search(r'<li>\s*([\d.,]+)\s*m<sup>', b)
            rooms = re.search(r'<li>\s*(\d+)\s*PN</li>', b)
            img = re.search(r'srcset="([^" ]+)', b) or re.search(r'data-src="([^"]+)"', b)
            created = re.search(r'(?s)class="prop-created">(.*?)<', b)
            if not href:
                continue
            link = href.group(1)
            ident = re.search(r'-id(\d+)$', link)
            addr_txt = clean_text(addr.group(1)) if addr else ""
            if "nha trang" not in norm(addr_txt):
                continue
            out.append({
                "source": "mogi",
                "id": "mogi:%s" % (ident.group(1) if ident else link[-12:]),
                "title": clean_text(title.group(1)) if title else "",
                "price": parse_money(price.group(1) if price else ""),
                "area": int(float(area.group(1).replace(",", "."))) if area else None,
                "rooms": int(rooms.group(1)) if rooms else None,
                "ward": addr_txt.split(",")[0].replace("TP.", "").strip(),
                "street": "",
                "address": addr_txt,
                "body": clean_text(title.group(1)) if title else "",
                "images": [img.group(1)] if img else [],
                "lat": None,
                "lon": None,
                "date_text": clean_text(created.group(1)) if created else "",
                "date_ts": 0,
                "ptype": "house" if house else "flat",
                "link": link,
            })
        time.sleep(0.4)
    return out


def fetch_alonhadat(price_max, pages=7, house=False):
    """Alonhadat.com.vn — популярный вьетнамский сайт аренды жилья."""
    out = []
    path = "cho-thue-nha" if house else "cho-thue-can-ho-chung-cu"
    base = "https://alonhadat.com.vn/%s/khanh-hoa" % path
    for p in range(1, pages + 1):
        url = base if p == 1 else base + "/trang-%d" % p
        try:
            t = http_get(url)
        except Exception as e:
            LOG.warning("alonhadat page %s: %s", p, e)
            break
        blocks = t.split("<article class='property-item'")[1:]
        if not blocks:
            break
        for b in blocks:
            href = re.search(r"href='([^']+\.html)'", b)
            if not href:
                continue
            addr_old = re.search(r"(?s)class='old-address'>(.*?)</p>", b)
            street = re.search(r"itemprop='streetAddress'>(.*?)</span>", b)
            ward = re.search(r"itemprop='addressLocality'>(.*?)</span>", b)
            old_txt = clean_text(addr_old.group(1)) if addr_old else ""
            addr_txt = ", ".join([x for x in (clean_text(street.group(1)) if street else "",
                                              clean_text(ward.group(1)) if ward else "") if x])
            if "nha trang" not in norm(old_txt + " " + addr_txt + " " + (b or "")):
                continue
            if not addr_txt:
                addr_txt = old_txt
            price = re.search(r"itemprop='price'[^>]*content='(\d+)'", b)
            area = re.search(r"(?s)itemprop='floorSize'.*?itemprop='value'>([\d.,]+)</span>", b)
            beds = re.search(r"itemprop='value'>(\d+)</span>\s*ph[oò]ng ng[uủ]", b)
            ttl = re.search(r"property-title[^>]*>(.*?)</h3>", b, re.S)
            img = re.search(r"<img src='([^']+)'", b)
            brief = re.search(r"(?s)itemprop='description'>(.*?)<span class='view-detail'", b)
            dt = re.search(r"class='created-date' datetime='([\d\-]+)'", b)
            ts = 0
            if dt:
                try:
                    ts = int(datetime.strptime(dt.group(1), "%Y-%m-%d").timestamp() * 1000)
                except Exception:
                    pass
            link = "https://alonhadat.com.vn" + href.group(1)
            ident = re.search(r"-(\d+)\.html$", href.group(1))
            a = area.group(1) if area else ""
            a = a.replace(".", "").replace(",", ".")
            area_val = int(float(a)) if a else None
            out.append({
                "source": "alonhadat",
                "id": "alonhadat:%s" % (ident.group(1) if ident else link[-14:]),
                "title": clean_text(ttl.group(1)) if ttl else "",
                "price": int(price.group(1)) if price else None,
                "area": area_val if (area_val and 8 <= area_val <= 400) else None,
                "rooms": int(beds.group(1)) if beds else None,
                "ward": clean_text(ward.group(1)) if ward else "",
                "street": clean_text(street.group(1)) if street else "",
                "address": addr_txt,
                "body": clean_text(brief.group(1)) if brief else "",
                "images": [("https://alonhadat.com.vn" + img.group(1))
                           if img and img.group(1).startswith("/") else (img.group(1) if img else "")],
                "lat": None,
                "lon": None,
                "date_text": "Hôm nay" if dt and dt.group(1) >= time.strftime("%Y-%m-%d") else (dt.group(1) if dt else ""),
                "date_ts": ts,
                "ptype": "house" if house else "flat",
                "link": link,
            })
        time.sleep(0.6)
    return out


def fetch_phongtro123(price_max, pages=7, house=False):
    """Phongtro123.com — очень популярен для аренды жилья во Вьетнаме."""
    out = []
    if house:
        base = "https://phongtro123.com/cho-thue-nha-nguyen-can-thanh-pho-nha-trang-khanh-hoa"
    else:
        base = "https://phongtro123.com/cho-thue-can-ho-chung-cu-thanh-pho-nha-trang-khanh-hoa"
    for p in range(1, pages + 1):
        url = base if p == 1 else base + "?page=%d" % p
        try:
            t = http_get(url)
        except Exception as e:
            LOG.warning("phongtro123 page %s: %s", p, e)
            break
        blocks = re.split(r'<li class="d-flex bg-white', t)[1:]
        if not blocks:
            break
        for b in blocks:
            ld = re.search(r'(?s)<script type="application/ld\+json">\s*(\{.*?\})\s*</script>', b)
            if not ld:
                continue
            try:
                d = json.loads(ld.group(1))
            except Exception:
                continue
            addr = ((d.get("address") or {}).get("streetAddress") or "")
            if "nha trang" not in norm(addr):
                continue
            href = d.get("url") or ""
            ident = re.search(r"-pr(\d+)\.html", href)
            price_txt = re.search(r'class="text-green[^"]*">([^<]+)</span>', b)
            area_val = None
            try:
                area_val = int(float((d.get("floorSize") or {}).get("value") or 0)) or None
            except Exception:
                pass
            date_txt = ""
            dt = re.search(r'<time[^>]*datetime="([^"]+)"', b) or re.search(r'<time[^>]*title="([^"]+)"', b)
            if dt:
                date_txt = dt.group(1)[:10] if re.match(r"\d{4}-", dt.group(1)) else dt.group(1)
            street = addr.split(",")[0].strip()
            if re.search(r"^(phuong|xa|quan|tp\.|thanh pho)", norm(street)):
                street = ""
            out.append({
                "source": "phongtro123",
                "id": "phongtro123:%s" % (ident.group(1) if ident else href[-14:]),
                "title": d.get("name") or "",
                "price": parse_money(price_txt.group(1)) if price_txt else None,
                "area": area_val if (area_val and 8 <= area_val <= 400) else None,
                "rooms": parse_rooms((d.get("name") or "") + " " + (d.get("description") or "")),
                "ward": "",
                "street": street,
                "address": addr,
                "body": d.get("description") or "",
                "images": [d.get("image")] if d.get("image") else [],
                "lat": None,
                "lon": None,
                "date_text": date_txt,
                "date_ts": 0,
                "ptype": "house" if house else "flat",
                "link": href,
            })
        time.sleep(0.6)
    return out


FETCHERS = {
    "chotot": fetch_chotot,
    "mogi": fetch_mogi,
    "alonhadat": fetch_alonhadat,
    "phongtro123": fetch_phongtro123,
}


# ---------------------------------------------------------------- нормализация


def place_of(it):
    return it.get("address") or ", ".join(
        [x for x in (it.get("street"), it.get("ward")) if x])


def maps_url(it):
    """Ссылка на Google Maps: по координатам, а если их нет — по адресу."""
    lat, lon = it.get("lat"), it.get("lon")
    if lat and lon:
        return "https://www.google.com/maps/search/?api=1&query=%s,%s" % (lat, lon)
    place = place_of(it)
    if place:
        return ("https://www.google.com/maps/search/?api=1&query="
                + quote_plus(str(place) + ", Nha Trang"))
    return ""


def guess_ptype(link, default="flat"):
    """Тип жилья по слагу ссылки: на страницах домов иногда попадаются квартиры."""
    t = (link or "").lower()
    if "can-ho" in t or "chung-cu" in t:
        return "flat"
    if any(k in t for k in ("thue-nha", "cho-thue-nha", "nha-rieng",
                            "nha-mat-tien", "nha-nguyen-can")):
        return "house"
    return default


def district_of(it):
    """Юг / центр / север Нячанга — по координатам, иначе по названию района."""
    lat, lon = it.get("lat"), it.get("lon")
    if lat and lon:
        if lat > CENTER[0] + 0.017:
            return "север"
        if lat < CENTER[0] - 0.017:
            return "юг"
        return "центр"
    t = norm(" ".join([it.get("ward") or "", it.get("address") or ""]))
    if any(w in t for w in WARDS_NORTH):
        return "север"
    if any(w in t for w in WARDS_SOUTH):
        return "юг"
    if any(w in t for w in WARDS_CENTER):
        return "центр"
    return ""


def phone_of(it):
    """Телефон из текста объявления, если он там есть."""
    text = " ".join([it.get("title") or "", it.get("body") or ""])
    m = PHONE_RE.search(text)
    return m.group(0).strip() if m else ""


def enrich(raw):
    title = raw.get("title") or ""
    body = raw.get("body") or ""
    text = title + " " + body
    area = raw.get("area") or parse_area(text)
    rooms = raw.get("rooms")
    if rooms is None:
        rooms = parse_rooms(text)

    price = raw.get("price") or 0
    if not price:
        price = parse_money(title) or 0

    lat, lon = raw.get("lat"), raw.get("lon")
    bd = beach_dist(lat, lon)
    hint = ward_hint(raw.get("ward") or raw.get("address") or "")
    approx = False
    if bd is None and hint:
        bd, approx = hint, True
    elif bd is not None and hint is not None and bd > 4000:
        bd, approx = hint, True

    cd = dist_m(lat, lon, CENTER[0], CENTER[1]) if lat and lon else None

    flags = {
        "ac": has(text, AC),
        "balcony": has(text, BALCONY),
        "washer": has(text, WASHER),
        "elevator": has(text, ELEVATOR),
        "no_lift": has(text, NO_LIFT) and not has(text, ELEVATOR),
        "furniture": has(text, FURNITURE),
        "pet": has(text, PET),
        "poolgym": has(text, POOLGYM),
        "no_window": has(text, NO_WINDOW),
        "sea_view": has(text, SEA_VIEW),
        "russian": bool(re.search(r"[А-Яа-яЁё]", body + title)),
        "nightly": has(text, NIGHTLY),
        "nightly_only": has(text, NIGHTLY) and "/thang" not in norm(text),
    }

    it = dict(raw)
    it.update({
        "title": title.strip(),
        "body": body,
        "price": int(price or 0),
        "area": area,
        "rooms": rooms,
        "beach": bd,
        "beach_approx": approx,
        "center": cd,
        "contract": parse_contract(title, body),
        "flags": flags,
    })
    it["maps"] = maps_url(it)
    it["ptype"] = guess_ptype(it.get("link"), it.get("ptype") or "flat")
    if not it.get("date_ts"):
        it["date_ts"] = parse_vn_date(it.get("date_text"))
    return it


def dedupe(items):
    """Убираем перезаливы одного и того же объявления.

    Если известна улица — сравниваем улицу+цену+площадь (одна квартира,
    выложенная на нескольких сайтах, схлопывается). Если улицы нет,
    сравниваем только ссылку, чтобы не склеить разные квартиры одного дома.
    """
    seen = set()
    out = []
    for it in sorted(items, key=lambda x: -int(x.get("date_ts") or 0)):
        st = street_key(it.get("street") or "")
        ptype = it.get("ptype") or "flat"
        if st:
            key = ("st", st, it["price"], (it["area"] or 0) // 8, ptype)
        else:
            key = ("link", it.get("link"), ptype)
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return None, 0
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            obj = json.load(f)
        if obj.get("v") != CACHE_VERSION:
            # старый кэш без домов — пересоберём
            return None, obj.get("ts", 0)
        if time.time() - obj.get("ts", 0) > CACHE_TTL:
            return None, obj.get("ts", 0)
        return obj.get("items") or [], obj.get("ts", 0)
    except Exception:
        return None, 0


def save_cache(items):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump({"v": CACHE_VERSION, "ts": time.time(), "items": items},
                      f, ensure_ascii=False)
    except Exception as e:
        LOG.warning("cache save: %s", e)


def listings(refresh=False, price_max=MAX_BUDGET, sources=None):
    items, ts = (None, 0) if refresh else load_cache()
    if items:
        LOG.info("беру из кэша: %d объявлений (обновлено %s)",
                 len(items), datetime.fromtimestamp(ts).strftime("%d.%m %H:%M"))
        return items

    sources = [s for s in (sources or ALL_SOURCES) if s in FETCHERS]

    def fetch_one(s):
        # внутри одного сайта страницы идут по очереди (чтобы не получить 429),
        # а сами сайты опрашиваются параллельно — так база собирается в разы быстрее
        part = []
        for house in (False, True):
            label = s + (" дома" if house else "")
            t0 = time.time()
            try:
                got = FETCHERS[s](price_max, house=house)
            except Exception as e:
                LOG.warning("%s: %s", label, e)
                got = []
            LOG.info("%-14s %3d объявлений за %.1f c", label, len(got), time.time() - t0)
            part.extend(got)
        return part

    raw_all = []
    if sources:
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as ex:
            for part in ex.map(fetch_one, sources):
                raw_all.extend(part)

    items = []
    for r in raw_all:
        try:
            it = enrich(r)
        except Exception as e:
            LOG.warning("enrich %s: %s", r.get("id"), e)
            continue
        if it["price"] < MIN_PRICE or it["price"] > MAX_BUDGET:
            continue
        if it["flags"].get("nightly_only"):
            continue
        if it["flags"].get("nightly") and not it["area"]:
            continue
        items.append(it)

    items = dedupe(items)
    save_cache(items)
    LOG.info("всего %d уникальных объявлений", len(items))
    return items


# ---------------------------------------------------------------- рейтинг


def score(it, budget=DEFAULT_BUDGET):
    payment = it["price"]
    if payment <= 0 or payment > budget:
        return -1, [], []

    s = 0.0
    notes = []
    parts = []

    def add(label, value):
        nonlocal s
        s += value
        parts.append((label, value))

    add("Цена", 22 * (1 - (payment - MIN_PRICE) / max(1, budget - MIN_PRICE)))

    area = it["area"] or 0
    if area:
        add("Метры за деньги", 26 * min(1.0, (area / (payment / 1_000_000.0)) / 7.0))
    else:
        add("Площадь не указана", 8)
        notes.append("площадь не указана")

    bd = it["beach"]
    if bd is not None:
        if bd <= 250:
            add("Море (до 250 м)", 22)
        elif bd <= 500:
            add("Море (до 500 м)", 18)
        elif bd <= 1000:
            add("Море (до 1 км)", 12)
        elif bd <= 2000:
            add("Море (до 2 км)", 5)
        else:
            add("Море (далеко)", 1)
    else:
        # расстояние до моря неизвестно — не наказываем дважды, даём нейтральные баллы
        add("Море (не указано)", 8)
        notes.append("море: не указано")

    if it["contract"] == "flex":
        add("Гибкий договор", 14)
        notes.append("гибкий договор")
    elif it["contract"] == "rigid":
        add("Договор 6+ месяцев", -14)
        notes.append("просят 6+ месяцев")

    f = it["flags"]
    for key, label, value in (("furniture", "Мебель", 5), ("balcony", "Балкон", 5),
                              ("washer", "Стиралка", 4), ("elevator", "Лифт", 3),
                              ("no_lift", "Без лифта", -5), ("no_window", "Без окна", -9),
                              ("sea_view", "Вид на море", 3),
                              ("poolgym", "Бассейн/спортзал", 3),
                              ("pet", "Можно с питомцем", 2),
                              ("russian", "Русский текст", 3)):
        if f.get(key):
            add(label, value)
            if key == "no_window":
                notes.append("без окна")

    if it.get("date_ts"):
        age = (time.time() * 1000 - it["date_ts"]) / 86_400_000.0
        if age <= 3:
            add("Свежесть (до 3 дней)", 6)
        elif age <= 10:
            add("Свежесть (до 10 дней)", 3)
        elif age <= 60:
            pass
        elif age <= 180:
            add("Висит больше 2 месяцев", -6)
            notes.append("висит больше 2 месяцев")
        elif age <= 365:
            add("Висит больше полугода", -12)
            notes.append("висит больше полугода")
        else:
            add("Старше года", -20)
            notes.append("объявление старше года")

    if area and area < 15:
        add("Очень маленькая площадь", -6)

    return max(0, min(100, s)), notes, parts


def rank(items, budget=DEFAULT_BUDGET, min_area=0, near=False, flex_only=False,
         rooms=None, ptype="flat"):
    out = []
    stale_ms = 420 * 86_400_000      # объявления старше ~14 месяцев не показываем
    now_ms = time.time() * 1000
    for it in items:
        if (it.get("ptype") or "flat") != ptype:
            continue
        if it["price"] > budget or it["price"] < MIN_PRICE:
            continue
        if it.get("date_ts") and now_ms - it["date_ts"] > stale_ms:
            continue
        if it["area"] and it["area"] < min_area:
            continue
        if near and (it["beach"] is None or it["beach"] > 700):
            continue
        if flex_only and it["contract"] != "flex":
            continue
        if rooms == 0 and it["rooms"] not in (0, None):
            continue
        if rooms == 1 and it["rooms"] != 1:
            continue
        sc, notes, parts = score(it, budget)
        if sc < 0:
            continue
        it = dict(it)
        it["score"] = round(sc)
        it["notes"] = notes
        it["score_parts"] = parts
        out.append(it)
    out.sort(key=lambda x: -x["score"])
    return out


# ---------------------------------------------------------------- карточки


RU_UNITS = {
    "giây": ("секунду", "секунды", "секунд"),
    "phút": ("минуту", "минуты", "минут"),
    "giờ": ("час", "часа", "часов"),
    "ngày": ("день", "дня", "дней"),
    "tuần": ("неделю", "недели", "недель"),
    "tháng": ("месяц", "месяца", "месяцев"),
    "năm": ("год", "года", "лет"),
}
VN_NUM_WORDS = {"một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5, "sáu": 6,
                "bảy": 7, "tám": 8, "chín": 9, "mười": 10}


def ru_plural(n, forms):
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def ru_date_text(s):
    """'1 tuần trước' -> 'неделю назад'. Что не распознали — оставляем как есть."""
    if not s:
        return ""
    t = str(s).strip()
    low = t.lower()
    if not low:
        return ""
    if "hôm qua" in low:
        return "вчера"
    if "hôm nay" in low or "vừa xong" in low:
        return "сегодня"
    m = re.search(r"(\d+)\s*(giây|phút|giờ|ngày|tuần|tháng|năm)", low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
    else:
        m = re.search(r"(một|hai|ba|bốn|năm|sáu|bảy|tám|chín|mười)\s*"
                      r"(giây|phút|giờ|ngày|tuần|tháng|năm)", low)
        if not m:
            return t
        n, unit = VN_NUM_WORDS[m.group(1)], m.group(2)
    forms = RU_UNITS.get(unit)
    if not forms:
        return t
    if n == 1 and unit in ("tuần", "tháng", "năm"):
        return "%s назад" % forms[0]
    return "%d %s назад" % (n, ru_plural(n, forms))


def when_text(it):
    """Когда опубликовано: считаем от даты объявления, иначе переводим текст сайта."""
    ts = it.get("date_ts")
    if ts:
        days = (time.time() * 1000 - ts) / 86_400_000.0
        if days < 1:
            return "сегодня"
        if days < 2:
            return "вчера"
        if days < 30:
            d = int(days)
            return "%d %s назад" % (d, ru_plural(d, ("день", "дня", "дней")))
        if days < 365:
            m = max(1, int(days // 30))
            return "%d %s назад" % (m, ru_plural(m, ("месяц", "месяца", "месяцев")))
        y = max(1, int(days // 365))
        return "%d %s назад" % (y, ru_plural(y, ("год", "года", "лет")))
    return ru_date_text(it.get("date_text"))


def ru_description(it):
    """Описание по-русски: русские фрагменты объявления, иначе — факты из данных."""
    body = (it.get("body") or "").strip()
    if body:
        sents = re.split(r"(?<=[.!?])\s+|\n+", body)
        ru = " ".join(s.strip() for s in sents if re.search(r"[А-Яа-яЁё]", s)).strip()
        # чистим эмодзи и маркеры объявления, чтобы не было визуального мусора
        ru = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]", "", ru)
        ru = ru.replace("•", "·").replace("|", "·")
        ru = re.sub(r"\s+", " ", ru)
        ru = ru.strip(" ·-—–")
        ru = ru.replace("VND", "₫").replace("VNĐ", "₫")
        if len(ru) >= 40:
            out = ru[:220].rstrip()
            if len(ru) > 220:
                out += "…"
            return htmlmod.escape(out)

    kind = "Дом" if (it.get("ptype") or "flat") == "house" else "Квартира"
    head = kind
    if it["area"]:
        head += ", %d м²" % it["area"]
    if it["rooms"] == 0:
        head += ", студия"
    elif it["rooms"]:
        head += ", %d %s" % (it["rooms"], ru_plural(it["rooms"], ROOM_FORMS))
    tail = []

    f = it["flags"]
    good = []
    for key, label in (("ac", "кондиционер"), ("balcony", "балкон"),
                       ("furniture", "мебель"), ("elevator", "лифт"),
                       ("washer", "стиральная машина"), ("poolgym", "бассейн/спортзал"),
                       ("sea_view", "вид на море"), ("pet", "можно с питомцем")):
        if f.get(key):
            good.append(label)
    if good:
        tail.append("есть " + ", ".join(good))
    if it["contract"] == "flex":
        tail.append("договор гибкий — под 4,5 месяца")
    elif it["contract"] == "rigid":
        tail.append("договор от 6 месяцев")
    if it["beach"] is not None:
        tail.append("до моря %s%d м" % ("≈" if it["beach_approx"] else "",
                                       int(round(it["beach"] / 10.0) * 10)))
    if tail:
        head += ", " + ", ".join(tail)
    return htmlmod.escape(head + ".")


def _amenity_bits(it):
    f = it["flags"]
    if not f.get("ac") and not f.get("balcony"):
        bits = ["❓ кондиционер и балкон — нет данных"]
    else:
        bits = ["✅ кондиционер" if f.get("ac") else "❓ кондиционер — нет данных",
                "✅ балкон" if f.get("balcony") else "❓ балкон — нет данных"]
    for key, label in (("furniture", "мебель"), ("elevator", "лифт"),
                       ("washer", "стиралка"), ("poolgym", "бассейн"),
                       ("sea_view", "вид на море"), ("pet", "с питомцем")):
        if f.get(key):
            bits.append(label)
    return bits


def card_hero(it):
    """Заголовок карточки: цена, метры, спальни, район, море — подпись к фото."""
    icon = "🏠" if (it.get("ptype") or "flat") == "house" else "🏢"
    parts = ["<b>%s ₫/мес</b>" % vnd(it["price"])]
    if it["area"]:
        parts.append("%d м²" % it["area"])
    if it["rooms"] == 0:
        parts.append("студия")
    elif it["rooms"]:
        parts.append("%d %s" % (it["rooms"], ru_plural(it["rooms"], ROOM_FORMS)))
    line1 = "%s %s" % (icon, " · ".join(parts))

    loc = []
    district = district_of(it)
    if district:
        loc.append(district.capitalize())
    street = (it.get("street") or "").strip()
    if street:
        loc.append("ул. " + htmlmod.escape(street))
    elif it.get("ward"):
        loc.append("кв. " + htmlmod.escape(str(it["ward"])))
    if it["beach"] is not None:
        loc.append("🌊 %s%d м" % ("≈" if it["beach_approx"] else "",
                                  int(round(it["beach"] / 10.0) * 10)))
    line2 = "📍 " + " · ".join(loc) if loc else ""
    return "\n".join(x for x in (line1, line2) if x)


def card_details(it):
    """Детали под фото: удобства, договор, описание, контакты, рейтинг."""
    lines = [" · ".join(_amenity_bits(it)[:5])]
    if it["contract"] == "flex":
        lines.append("📅 гибкий договор — под 4,5 месяца")
    elif it["contract"] == "rigid":
        lines.append("⚠️ договор от 6 месяцев")
    lines.append("📝 " + ru_description(it))
    phone = phone_of(it)
    lines.append("☎️ " + (htmlmod.escape(phone) if phone else "Контакты — в объявлении"))

    tail = "⭐ %d/100" % it.get("score", 0)
    src = htmlmod.escape(SOURCE_TITLES.get(it["source"], it["source"]))
    if it.get("link"):
        src = "<a href=\"%s\">%s</a>" % (htmlmod.escape(it["link"], quote=True), src)
    tail += " · " + src
    when = when_text(it)
    if when:
        tail = "🕐 %s · %s" % (htmlmod.escape(when), tail)
    lines.append(tail)
    return "\n".join(lines)


def card_text(it, pos=None, total=None):
    """Вся карточка одним текстом — когда нет альбома фото."""
    return card_hero(it) + "\n" + card_details(it)


def why_text(it, budget):
    """Понятная расшифровка рейтинга: из чего сложился балл."""
    lines = ["<b>Рейтинг %d/100</b> — из чего сложился:" % it.get("score", 0), ""]
    for label, value in (it.get("score_parts") or []):
        lines.append("%s: <b>%+d</b>" % (label, round(value)))
    lines.append("")
    lines.append("Считаю от бюджета %s ₫/мес: цена, метры за деньги, расстояние до моря, "
                 "договор, удобства и свежесть. Итог ограничен 0–100." % vnd(budget))
    return "\n".join(lines)


ROOM_FORMS = ("спальня", "спальни", "спален")


def short_place(it):
    """Короткий адрес для списка: улица, иначе квартал, иначе первый кусок адреса."""
    p = it.get("street") or it.get("ward")
    if p:
        return str(p).strip()
    return str(place_of(it) or "").split(",")[0].strip()


def short_flags(it, limit=2):
    """2–3 главные особенности для списка топ-10."""
    f = it["flags"]
    out = []
    if it["contract"] == "flex":
        out.append("гибкий договор")
    elif it["contract"] == "rigid":
        out.append("от 6 мес")
    for key, label in (("furniture", "мебель"), ("balcony", "балкон"),
                       ("elevator", "лифт"), ("washer", "стиралка")):
        if f.get(key):
            out.append(label)
    if f.get("no_window"):
        out.append("без окна")
    return ", ".join(out[:limit])


# ---------------------------------------------------------------- Telegram

TG_API = "https://api.telegram.org/bot%s/"

TELEGRAM_IPS = ["149.154.167.220", "149.154.167.198", "149.154.166.110"]


def pin_telegram_dns(ip):
    import socket
    orig = socket.getaddrinfo

    def gai(host, port, *a, **kw):
        if host == "api.telegram.org":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
        return orig(host, port, *a, **kw)

    socket.getaddrinfo = gai


def tg_proxy():
    p = os.environ.get("TELEGRAM_PROXY", "").strip()
    if not p and os.path.exists("proxy.txt"):
        try:
            p = open("proxy.txt", "r", encoding="utf-8").read().strip().splitlines()[0]
        except Exception:
            p = ""
    return p or None


def connect_telegram(token):
    s = requests.Session()
    proxy = tg_proxy()
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
        LOG.info("Telegram через прокси %s", proxy)
    url = (TG_API % token) + "getMe"
    try:
        d = s.get(url, timeout=12).json()
        if d.get("ok"):
            return s, d["result"], "напрямую"
    except Exception as e:
        LOG.info("прямое подключение к Telegram не вышло: %s", e)
    for ip in TELEGRAM_IPS:
        pin_telegram_dns(ip)
        try:
            d = s.get(url, timeout=12).json()
            if d.get("ok"):
                return s, d["result"], "через IP " + ip
        except Exception:
            continue
    return s, None, None


DETAIL_IMG_CACHE = {}
IMG_CACHE_FILE = "images_cache.json"
_img_cache_loaded = False
_host_last = {}
_host_block = {}


def _img_cache_load():
    global _img_cache_loaded
    if _img_cache_loaded:
        return
    _img_cache_loaded = True
    try:
        if os.path.exists(IMG_CACHE_FILE):
            with open(IMG_CACHE_FILE, "r", encoding="utf-8") as f:
                DETAIL_IMG_CACHE.update(json.load(f))
    except Exception:
        pass


def _img_cache_save():
    try:
        with open(IMG_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(DETAIL_IMG_CACHE, f, ensure_ascii=False)
    except Exception:
        pass


def _throttle(host, gap=None):
    if gap is None:
        gap = 5.0 if host in ("alonhadat.com.vn", "mogi.vn") else 2.0
    now = time.time()
    last = _host_last.get(host, 0)
    if now - last < gap:
        time.sleep(gap - (now - last))
    _host_last[host] = time.time()


def detail_images(source, link, want=3):
    """Достаёт до want фото со страницы объявления (для карточки с 3 снимками)."""
    if not link:
        return []
    _img_cache_load()
    cached = DETAIL_IMG_CACHE.get(link)
    if cached:
        return cached[:want]
    imgs = []
    host = link.split("/")[2] if "//" in link else ""
    if _host_block.get(host, 0) > time.time():
        return []
    for attempt in range(2):
        try:
            _throttle(host)
            t = http_get(link, timeout=25, tries=1)
            if source == "mogi":
                imgs = re.findall(r"https?://cloud\.mogi\.vn/images/[^\"'\s<>]+?\.(?:jpg|jpeg|png|webp)", t)
            elif source == "alonhadat":
                rel = re.findall(r"['\"](/files/properties/[^'\"]+/images/[^'\"]+?\.(?:jpg|jpeg|png|webp))['\"]", t)
                imgs = ["https://alonhadat.com.vn" + x for x in rel]
            elif source == "phongtro123":
                imgs = re.findall(r'property="og:image"\s+content="([^"]+)"', t)
                imgs += re.findall(r'content="([^"]+)"\s+property="og:image"', t)
            break
        except Exception as e:
            if "429" in str(e):
                # сайт временно ограничил запросы — 10 минут не трогаем его
                _host_block[host] = time.time() + 600
                LOG.info("фото %s: сайт ограничил запросы, пауза 10 мин", source)
                break
            if attempt == 0:
                time.sleep(3)
                continue
            LOG.info("фото %s: %s", source, str(e)[:120])
            break
    uniq = []
    for u in imgs:
        if u and u not in uniq:
            uniq.append(u)
    if uniq:
        DETAIL_IMG_CACHE[link] = uniq
        _img_cache_save()
    return uniq[:want]


def ensure_images(item, want=3):
    imgs = [u for u in (item.get("images") or []) if u]
    if len(imgs) < want:
        for u in detail_images(item.get("source"), item.get("link"), want + 3):
            if u not in imgs:
                imgs.append(u)
    # полноразмерные фото — первыми, превью-миниатюры — в конец
    imgs.sort(key=lambda u: 0 if "thumb" not in u.lower() else 1)
    item["images"] = imgs[:6]
    return item["images"]


def prefetch_images(items, limit=12, max_price=9_000_000):
    """Заранее тянет фото со страниц объявлений, чтобы карточки открывались быстро."""
    n = 0
    for it in items:
        if n >= limit:
            break
        if it.get("source") == "chotot" or len(it.get("images") or []) >= 3:
            continue
        if it.get("price", 0) > max_price:
            continue
        try:
            ensure_images(it, 3)
            n += 1
        except Exception:
            continue


class Tg(object):
    def __init__(self, token, session=None):
        self.base = TG_API % token
        if session is not None:
            self.session = session
        else:
            self.session = requests.Session()
            proxy = tg_proxy()
            if proxy:
                self.session.proxies = {"http": proxy, "https": proxy}

    def call(self, method, **params):
        """Запрос в Bot API. Если Telegram ответил лимитом (429) — ждём и повторяем."""
        for attempt in range(2):
            try:
                r = self.session.post(self.base + method, json=params, timeout=35)
                data = r.json()
            except Exception as e:
                LOG.warning("tg %s failed: %s", method, e)
                return {"ok": False}
            if data.get("ok"):
                if method in ("sendMessage", "sendPhoto", "sendMediaGroup"):
                    res = data.get("result") or {}
                    if isinstance(res, list):
                        res = res[0] if res else {}
                    LOG.info("tg %s ok: чат=%s, сообщение=%s, кнопки=%s", method,
                             params.get("chat_id"), res.get("message_id"),
                             "да" if params.get("reply_markup") else "нет")
                return data
            desc = data.get("description") or ""
            if attempt == 0 and "Too Many Requests" in desc:
                wait = int((data.get("parameters") or {}).get("retry_after") or 3)
                wait = min(max(wait, 1), 30)
                LOG.info("tg %s: лимит Telegram, пауза %d c и повтор", method, wait)
                time.sleep(wait)
                continue
            LOG.warning("tg %s: %s", method, desc)
            return data
        return {"ok": False}

    def send(self, chat_id, text, kb=None, preview=False):
        return self.call("sendMessage", chat_id=chat_id, text=text,
                         parse_mode="HTML", reply_markup=kb,
                         disable_web_page_preview=not preview)

    def photo(self, chat_id, photo, caption, kb=None):
        """Одно фото с подписью и кнопками. Подпись к фото — максимум 1024 знака."""
        if isinstance(caption, str) and len(caption) > 1024:
            res = self.call("sendPhoto", chat_id=chat_id, photo=photo)
            if not res.get("ok"):
                return {"ok": False}
            return self.text_card(chat_id, caption, kb)
        return self.call("sendPhoto", chat_id=chat_id, photo=photo, caption=caption,
                         parse_mode="HTML", reply_markup=kb)

    def text_card(self, chat_id, caption, kb=None):
        """Текст карточки с кнопками; один повтор, если с первого раза не приняли."""
        res = self.send(chat_id, caption, kb)
        if not res.get("ok"):
            time.sleep(1.5)
            res = self.send(chat_id, caption, kb)
        return res

    def album(self, chat_id, photos, caption=None):
        """Фото одним альбомом; заголовок карточки — подписью к первому фото.

        У альбома в Telegram не показываются inline-кнопки, поэтому кнопки
        и детали идут отдельным сообщением сразу под фото.
        """
        photos = [p for p in photos if p][:3]
        if len(photos) < 2:
            return {"ok": False}
        media = []
        for i, u in enumerate(photos):
            m = {"type": "photo", "media": u}
            if i == 0 and caption:
                m["caption"] = caption[:1024]
                m["parse_mode"] = "HTML"
            media.append(m)
        return self.call("sendMediaGroup", chat_id=chat_id, media=media)

    def card(self, chat_id, item, pos, kb=None, total=None):
        """Карточка: альбом фото с заголовком + детали и кнопки под ним."""
        photos = ensure_images(item, 3)
        hero = card_hero(item)
        details = card_details(item)
        if len(photos) > 1:
            res = self.album(chat_id, photos[:3], hero)
            if res.get("ok"):
                return self.text_card(chat_id, details, kb)
        if photos:
            # одно фото — подпись и кнопки прямо на нём, совсем одна карточка
            res = self.photo(chat_id, photos[0], hero + "\n" + details, kb)
            if res.get("ok"):
                return res
        return self.text_card(chat_id, hero + "\n" + details, kb)


def kb(rows):
    return {"inline_keyboard": rows}


# ---------------------------------------------------------------- состояние

USERS = {}
FAVS = {}
SUBS = set()
SEEN = {}


def load_json(path, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default


def save_json(path, obj):
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
    except Exception as e:
        LOG.warning("%s save: %s", path, e)


def load_state():
    global FAVS, SUBS, SEEN
    FAVS = load_json(FAV_FILE, {})
    SUBS = set(load_json(SUBS_FILE, []))
    SEEN = load_json(SEEN_FILE, {})


def mark_seen(uid, item_id):
    """Запоминаем показанные варианты: одно и то же дважды не показываем."""
    key = str(uid)
    ids = SEEN.setdefault(key, [])
    item_id = str(item_id)
    if item_id in ids:
        return
    ids.append(item_id)
    if len(ids) > 2000:
        del ids[:500]
    save_json(SEEN_FILE, SEEN)


def forget_seen(uid):
    """Стереть историю просмотров: бот снова покажет всё как в первый раз."""
    if str(uid) in SEEN:
        SEEN.pop(str(uid), None)
        save_json(SEEN_FILE, SEEN)


def state(uid):
    if uid not in USERS:
        USERS[uid] = {
            "budget": DEFAULT_BUDGET,
            "budgets": {"flat": DEFAULT_BUDGET, "house": DEFAULT_HOUSE_BUDGET},
            "min_area": 0,
            "near": False,
            "flex": False,
            "rooms": None,
            "list": [],
            "pos": 0,
            "ptype": "flat",
            "current": None,
            "current_msg": None,
        }
    st = USERS[uid]
    st.setdefault("budgets", {"flat": DEFAULT_BUDGET, "house": DEFAULT_HOUSE_BUDGET})
    st.setdefault("ptype", "flat")
    return st


def build_list(uid, refresh=False):
    st = state(uid)
    items = listings(refresh=refresh)
    st["list"] = rank(items, budget=st["budget"], min_area=st["min_area"],
                      near=st["near"], flex_only=st["flex"], rooms=st["rooms"],
                      ptype=st.get("ptype") or "flat")
    st["pos"] = 0
    return st["list"]


def updated_text():
    items, ts = load_cache()
    if not items or not ts:
        return "база ещё не собрана"
    flats = sum(1 for x in items if (x.get("ptype") or "flat") == "flat")
    houses = sum(1 for x in items if x.get("ptype") == "house")
    return "база: %s · %d квартир и %d домов" % (
        datetime.fromtimestamp(ts).strftime("%d.%m %H:%M"), flats, houses)


def filters_text(st):
    ptype = st.get("ptype") or "flat"
    return (
        "<b>Фильтры</b>\n"
        "Тип: <b>%s</b>\n"
        "Бюджет: <b>%s ₫/мес</b>\n"
        "Мин. площадь: <b>%s</b>\n"
        "Только у моря (≤700 м): <b>%s</b>\n"
        "Только гибкий договор: <b>%s</b>\n\n"
        "Город: Нячанг · срок 4,5 месяца\n"
        "%s"
    ) % (
        "🏠 дома" if ptype == "house" else "🏢 квартиры",
        vnd(st["budget"]),
        ("%d м²" % st["min_area"]) if st["min_area"] else "любая",
        "да" if st["near"] else "нет",
        "да" if st["flex"] else "нет",
        updated_text(),
    )


def filters_kb(st):
    def mark(cond, label):
        return ("✅ " if cond else "") + label

    budgets = [4, 5, 6, 7, 8, 10, 15]
    brows = []
    for i in range(0, len(budgets), 3):
        brows.append([{"text": mark(st["budget"] == b * 1_000_000, "%d млн" % b),
                       "callback_data": "b:%d" % (b * 1_000_000)}
                      for b in budgets[i:i + 3]])
    areas = [0, 20, 30, 40]
    arow = [{"text": mark(st["min_area"] == a, ("любая" if a == 0 else "от %d м²" % a)),
             "callback_data": "a:%d" % a} for a in areas]
    flags = [
        {"text": mark(st["near"], "у моря"), "callback_data": "t:near"},
        {"text": mark(st["flex"], "гибкий договор"), "callback_data": "t:flex"},
    ]
    types = [{"text": mark(st.get("ptype") != "house", "🏢 Квартиры"), "callback_data": "pt:flat"},
             {"text": mark(st.get("ptype") == "house", "🏠 Дома"), "callback_data": "pt:house"}]
    go = [{"text": "🔥 Показать варианты", "callback_data": "go"}]
    again = [{"text": "🧹 Смотреть всё заново", "callback_data": "again"}]
    reset = [{"text": "🔄 Сбросить фильтр — показать всё", "callback_data": "resetf"}]
    return kb(brows + [types, arow, flags, go, again, reset])


def onboarding_budget_kb():
    budgets = [4, 5, 6, 8, 10, 15, 25]
    rows = []
    for i in range(0, len(budgets), 3):
        rows.append([{"text": "%d млн ₫" % b,
                      "callback_data": "ob:b:%d" % (b * 1_000_000)}
                     for b in budgets[i:i + 3]])
    rows.append([{"text": "🔄 Показать всё без фильтра", "callback_data": "resetf"}])
    return kb(rows)


def main_kb():
    return kb([
        [{"text": "🔥 Лучшие сейчас", "callback_data": "go"}],
        [{"text": "⚙️ Фильтры", "callback_data": "menu"},
         {"text": "⭐ Избранное", "callback_data": "fav"}],
        [{"text": "🏢 Квартиры", "callback_data": "pt:flat"},
         {"text": "🏠 Дома", "callback_data": "pt:house"}],
        [{"text": "📊 Топ-10 списком", "callback_data": "top"},
         {"text": "🔄 Обновить базу", "callback_data": "refresh"}],
    ])


def card_kb(it, no_more=False):
    """Кнопки под подписью карточки: карта, объявление, избранное, далее."""
    top = []
    url = it.get("maps") or maps_url(it)
    if url:
        top.append({"text": "📍 Карта", "url": url})
    if it.get("link"):
        top.append({"text": "🔗 Объявление", "url": it["link"]})
    second = [{"text": "⭐ В избранное", "callback_data": "s:%s" % it["id"]}]
    if no_more:
        second.append({"text": "🔄 Сбросить фильтр", "callback_data": "resetf"})
    else:
        second.append({"text": "➡️ Далее", "callback_data": "next"})
    rows = [top, second]
    if (it.get("ptype") or "flat") == "house":
        rows.append([{"text": "🏢 Квартиры", "callback_data": "pt:flat"},
                     {"text": "❓ Рейтинг", "callback_data": "why"},
                     {"text": "⚙️ Фильтры", "callback_data": "menu"}])
    else:
        rows.append([{"text": "🏠 Дома", "callback_data": "pt:house"},
                     {"text": "❓ Рейтинг", "callback_data": "why"},
                     {"text": "⚙️ Фильтры", "callback_data": "menu"}])
    return kb([r for r in rows if r])


def auto_refresh_async(chat_id, uid, tg):
    """Обновляет базу в фоне, чтобы не подвешивать чат на пару минут."""
    st = state(uid)
    if st.get("refreshing"):
        return False
    if time.time() - st.get("auto_refresh_at", 0) < 1800:
        return False
    st["auto_refresh_at"] = time.time()
    st["refreshing"] = True

    def worker():
        try:
            listings(refresh=True)
            st["list"] = build_list(uid)
            threading.Thread(target=prefetch_images, args=(st["list"],),
                             daemon=True).start()
            seen = set(SEEN.get(str(uid), ()))
            idx = next((i for i, x in enumerate(st["list"])
                        if str(x["id"]) not in seen), None)
            if idx is not None:
                it = st["list"][idx]
                st["pos"] = idx + 1
                st["current"] = it
                mark_seen(uid, it["id"])
                tg.card(chat_id, it, st["pos"], card_kb(it), total=len(st["list"]))
                prefetch_next_images(uid)
                tg.send(chat_id, "Нашёл новые варианты в интернете 👆")
            else:
                tg.send(chat_id, "Свежих объявлений в интернете пока нет — "
                                 "можно поднять бюджет или сбросить фильтр.")
        except Exception as e:
            LOG.warning("фоновое обновление базы: %s", e)
        finally:
            st["refreshing"] = False

    threading.Thread(target=worker, daemon=True).start()
    return True


def prefetch_next_images(uid, count=3):
    """Заранее качаем фото следующих карточек, чтобы «Далее» открывалось мгновенно."""
    st = state(uid)
    seen = set(SEEN.get(str(uid), ()))
    nxt = [x for x in st.get("list", [])[st.get("pos", 0):]
           if str(x["id"]) not in seen][:count]
    if not nxt:
        return

    def worker():
        for x in nxt:
            try:
                ensure_images(x, 3)
            except Exception:
                pass

    threading.Thread(target=worker, daemon=True).start()


def show_next(chat_id, uid, tg, from_msg=None):
    st = state(uid)
    lst = st["list"] or build_list(uid)
    if not lst:
        tg.send(chat_id, "Ничего не нашлось. Ослабьте фильтры — например, поднимите бюджет "
                         "или уберите «только у моря».",
                kb([[{"text": "⚙️ Фильтры", "callback_data": "menu"}]]))
        return
    seen = set(SEEN.get(str(uid), ()))
    idx = None
    for i in range(st.get("pos", 0), len(lst)):
        if str(lst[i]["id"]) not in seen:
            idx = i
            break
    if idx is None:
        # всё по этому фильтру просмотрено: чат не подвешиваем,
        # свежие объявления ищем в фоне и пришлём, если появятся
        searching = auto_refresh_async(chat_id, uid, tg)
        if from_msg:
            cur = st.get("current")
            if cur:
                tg.call("editMessageReplyMarkup", chat_id=chat_id, message_id=from_msg,
                        reply_markup=card_kb(cur, no_more=True))
        if time.time() - st.get("no_more_at", 0) > 120:
            st["no_more_at"] = time.time()
            rows = []
            nxt = min(max(st["budget"] + 2_000_000, int(st["budget"] * 1.5)), MAX_BUDGET)
            if nxt > st["budget"]:
                rows.append([{"text": "💰 Показать до %s ₫/мес" % vnd(nxt),
                              "callback_data": "raise:%d" % nxt}])
            rows.append([{"text": "🧹 Смотреть всё заново", "callback_data": "again"}])
            rows.append([{"text": "⚙️ Фильтры", "callback_data": "menu"}])
            text = ("На %s ₫/мес больше нет вариантов — все %d просмотрены."
                    % (vnd(st["budget"]), len(lst)))
            if searching:
                text += "\nИщу свежие объявления в интернете — пришлю, если найду."
            tg.send(chat_id, text, kb(rows))
        return
    it = lst[idx]
    st["pos"] = idx + 1
    st["current"] = it
    mark_seen(uid, it["id"])
    res = tg.card(chat_id, it, st["pos"], card_kb(it), total=len(lst))
    msgs = res.get("result")
    if isinstance(msgs, list) and msgs:
        st["current_msg"] = (msgs[0] or {}).get("message_id")
    elif isinstance(msgs, dict):
        st["current_msg"] = msgs.get("message_id")
    else:
        st["current_msg"] = None
    prefetch_next_images(uid)


def top_text(uid, limit=10):
    st = state(uid)
    ptype = st.get("ptype") or "flat"
    lst = st["list"] or build_list(uid)
    if not lst:
        return "Пусто. Попробуйте поднять бюджет в фильтрах."
    lst = lst[:limit]
    medals = ["🥇", "🥈", "🥉"]
    lines = [
        "🏆 <b>Топ-%d</b> под ваши фильтры%s" % (
            len(lst), " · 🏠 дома" if ptype == "house" else " · 🏢 квартиры"),
        "бюджет до %s ₫/мес · срок 4,5 месяца" % vnd(st["budget"]),
        "",
    ]
    for i, it in enumerate(lst, 1):
        mark = medals[i - 1] if i <= 3 else "<b>%d.</b>" % i
        head = "%s <a href=\"%s\">%s ₫/мес</a>" % (
            mark, htmlmod.escape(it["link"], quote=True), vnd(it["price"]))
        spec = []
        if it["area"]:
            spec.append("%d м²" % it["area"])
        if it["rooms"] == 0:
            spec.append("студия")
        elif it["rooms"]:
            spec.append("%d %s" % (it["rooms"], ru_plural(it["rooms"], ROOM_FORMS)))
        if spec:
            head += " · " + " · ".join(spec)
        head += " · ⭐ %d/100" % it["score"]
        lines.append(head)

        row = []
        place = short_place(it)
        if place:
            row.append("📍 " + htmlmod.escape(place))
        if it.get("beach") is not None:
            row.append("🌊 %s%d м" % ("≈" if it["beach_approx"] else "",
                                      int(round(it["beach"] / 10.0) * 10)))
        feat = short_flags(it)
        if feat:
            row.append(htmlmod.escape(feat))
        row.append(htmlmod.escape(SOURCE_TITLES.get(it["source"], it["source"])))
        lines.append(" · ".join(row))
        lines.append("")
    lines.append("Подробнее — с фото и картой: /best")
    return "\n".join(lines).strip()


def restart_feed(tg, chat_id, uid):
    """Стереть историю просмотров и начать показывать с начала."""
    forget_seen(uid)
    st = state(uid)
    st["pos"] = 0
    st["auto_refresh_at"] = 0
    st["no_more_at"] = 0
    build_list(uid)
    tg.send(chat_id, "История просмотров очищена — показываю всё заново.")
    show_next(chat_id, uid, tg)


# ---------------------------------------------------------------- обработчики


def cmd_start(tg, msg):
    uid = msg["from"]["id"]
    chat_id = msg["chat"]["id"]
    state(uid)
    tg.send(chat_id,
            "<b>Нячанг · аренда жилья</b> 🇻🇳\n"
            "Собираю квартиры и дома с четырёх сайтов и показываю по одному: "
            "фото, цена, район, удобства, описание и контакты.\n\n"
            "<i>➡️ листает дальше, ⭐ сохраняет и сразу листает, "
            "❓ объясняет рейтинг.</i>\n\n"
            "<i>%s</i>\n\n"
            "<b>Что ищем?</b>" % updated_text(),
            kb([[{"text": "🏢 Квартиры", "callback_data": "ob:flat"},
                 {"text": "🏠 Дома", "callback_data": "ob:house"}],
                [{"text": "🔥 Показать всё без фильтра", "callback_data": "resetf"}]]))


def cmd_help(tg, msg):
    tg.send(msg["chat"]["id"],
            "<b>Команды</b>\n"
            "/start — выбрать тип жилья и бюджет\n"
            "/best — варианты по одному (3 фото + подпись и кнопки под ними)\n"
            "/top — топ-10 одним списком\n"
            "/filters — фильтры\n"
            "/fav — избранное\n"
            "/refresh — пересобрать базу сейчас\n"
            "/daily — включить/выключить ежедневный дайджест\n"
            "/reset — сбросить фильтры\n"
            "/again — стереть историю просмотров и смотреть всё заново\n\n"
            "<b>Тип жилья</b>\n"
            "🏢 Квартиры / 🏠 Дома — кнопка на карточке, в /start и /filters\n\n"
            "<b>Что на карточке</b>\n"
            "📍 Район: юг/центр/север · Улица: … (названия улиц — как в объявлении)\n"
            "✅ кондиционер / балкон — если в объявлении написано\n"
            "❓ кондиционер — хз / балкон — хз — если не сказано\n"
            "📝 описание, ☎️ контакты, 🕐 когда опубликовано\n"
            "⭐ рейтинг 0–100: цена, метры, море, мебель, срок договора\n\n"
            "Когда новые заканчиваются, бот сам ищет свежие в интернете, "
            "а если их нет — предлагает сменить или сбросить фильтр.",
            main_kb())


def do_refresh(uid, chat_id, tg):
    st = state(uid)
    tg.send(chat_id, "Обновляю базу из 4 источников, это около минуты…")
    items = listings(refresh=True)
    threading.Thread(target=prefetch_images, args=(items,), daemon=True).start()
    st["list"] = rank(items, budget=st["budget"], min_area=st["min_area"],
                      near=st["near"], flex_only=st["flex"], rooms=st["rooms"],
                      ptype=st.get("ptype") or "flat")
    st["pos"] = 0
    tg.send(chat_id, "Готово. %s" % updated_text(), main_kb())
    show_next(chat_id, uid, tg)


def show_favs(tg, chat_id, uid):
    favs = FAVS.get(str(uid), [])
    if not favs:
        tg.send(chat_id, "Пока пусто. Листайте варианты и жмите «⭐ В избранное».")
        return
    txt = "<b>Избранное</b>\n\n" + "\n\n".join(
        "• <a href=\"%s\">%s ₫</a> · %s" % (
            htmlmod.escape(x["link"], quote=True), vnd(x["price"]),
            htmlmod.escape(str(x.get("place") or "")))
        for x in favs)
    tg.send(chat_id, txt, main_kb())


def handle_callback(tg, cb):
    uid = cb["from"]["id"]
    chat_id = cb["message"]["chat"]["id"]
    msg_id = cb["message"]["message_id"]
    data = cb.get("data") or ""
    st = state(uid)
    tg.call("answerCallbackQuery", callback_query_id=cb["id"])

    if data == "menu":
        tg.send(chat_id, filters_text(st), filters_kb(st))
    elif data.startswith("b:"):
        st["budget"] = int(data.split(":")[1])
        st.setdefault("budgets", {})[st.get("ptype") or "flat"] = st["budget"]
        st["no_more_at"] = 0
        build_list(uid)
        tg.call("editMessageText", chat_id=chat_id, message_id=msg_id,
                text=filters_text(st), parse_mode="HTML", reply_markup=filters_kb(st))
    elif data.startswith("a:"):
        st["min_area"] = int(data.split(":")[1])
        build_list(uid)
        tg.call("editMessageText", chat_id=chat_id, message_id=msg_id,
                text=filters_text(st), parse_mode="HTML", reply_markup=filters_kb(st))
    elif data.startswith("t:"):
        if data.split(":")[1] == "near":
            st["near"] = not st["near"]
        else:
            st["flex"] = not st["flex"]
        build_list(uid)
        tg.call("editMessageText", chat_id=chat_id, message_id=msg_id,
                text=filters_text(st), parse_mode="HTML", reply_markup=filters_kb(st))
    elif data.startswith("pt:"):
        want = "house" if data.split(":", 1)[1] == "house" else "flat"
        old = st.get("ptype") or "flat"
        if old != want:
            budgets = st.setdefault("budgets", {})
            budgets[old] = st.get("budget", DEFAULT_BUDGET)
            st["ptype"] = want
            st["budget"] = budgets.get(want, DEFAULT_BUDGET)
            build_list(uid)
        st["pos"] = 0
        show_next(chat_id, uid, tg)
    elif data.startswith("ob:"):
        parts = data.split(":")
        kind = parts[1] if len(parts) > 1 else ""
        if kind in ("flat", "house"):
            st["ptype"] = kind
            st["budget"] = st.setdefault("budgets", {}).get(kind, DEFAULT_BUDGET)
            tg.send(chat_id, "Бюджет на месяц?", onboarding_budget_kb())
        elif kind == "b" and len(parts) > 2:
            st["budget"] = int(parts[2])
            st.setdefault("budgets", {})[st.get("ptype") or "flat"] = st["budget"]
            st["no_more_at"] = 0
            build_list(uid)
            show_next(chat_id, uid, tg)
    elif data == "resetf":
        ptype = st.get("ptype") or "flat"
        st["budget"] = MAX_BUDGET
        st.setdefault("budgets", {})[ptype] = MAX_BUDGET
        st["min_area"] = 0
        st["near"] = False
        st["flex"] = False
        st["auto_refresh_at"] = 0
        st["no_more_at"] = 0
        build_list(uid)
        st["pos"] = 0
        show_next(chat_id, uid, tg)
    elif data == "again":
        restart_feed(tg, chat_id, uid)
    elif data == "why":
        cur = st.get("current")
        if cur:
            tg.send(chat_id, why_text(cur, st.get("budget", DEFAULT_BUDGET)),
                    kb([[{"text": "⚙️ Фильтры", "callback_data": "menu"}]]))
    elif data.startswith("raise:"):
        nxt = int(data.split(":", 1)[1])
        st["budget"] = nxt
        st.setdefault("budgets", {})[st.get("ptype") or "flat"] = nxt
        st["no_more_at"] = 0
        build_list(uid)
        st["pos"] = 0
        show_next(chat_id, uid, tg)
    elif data == "go":
        st["pos"] = 0
        show_next(chat_id, uid, tg)
    elif data == "next":
        show_next(chat_id, uid, tg, from_msg=msg_id)
    elif data == "top":
        tg.send(chat_id, top_text(uid), main_kb())
    elif data == "refresh":
        do_refresh(uid, chat_id, tg)
    elif data == "fav":
        show_favs(tg, chat_id, uid)
    elif data.startswith("s:"):
        idx = data.split(":", 1)[1]
        item = next((x for x in st["list"] if str(x["id"]) == idx), None)
        if item:
            lst = FAVS.setdefault(str(uid), [])
            if not any(str(x["id"]) == idx for x in lst):
                lst.append({
                    "id": item["id"], "price": item["price"],
                    "place": item.get("address") or ", ".join(
                        [x for x in (item.get("street"), item.get("ward")) if x]),
                    "link": item["link"],
                })
                save_json(FAV_FILE, FAVS)
                tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="Сохранено ⭐")
            else:
                tg.call("answerCallbackQuery", callback_query_id=cb["id"], text="Уже в избранном")
            # после «в избранное» сразу показываем следующий вариант — как лайк в ленте
            show_next(chat_id, uid, tg)


def handle_message(tg, msg):
    text = (msg.get("text") or "").strip()
    chat_id = msg["chat"]["id"]
    uid = msg["from"]["id"]
    st = state(uid)
    low = text.lower()

    if low.startswith("/start"):
        cmd_start(tg, msg)
    elif low.startswith("/help"):
        cmd_help(tg, msg)
    elif low.startswith("/best"):
        build_list(uid)
        if st["list"]:
            n = len(st["list"])
            unseen = sum(1 for x in st["list"]
                         if str(x["id"]) not in set(SEEN.get(str(uid), ())))
            type_word = "домов" if (st.get("ptype") or "flat") == "house" else "квартир"
            tg.send(chat_id, "Нашёл <b>%d %s</b>, новых — <b>%d</b>. Показываю по одному."
                    % (n, type_word, unseen),
                    {"remove_keyboard": True})
        show_next(chat_id, uid, tg)
    elif low.startswith("/top"):
        build_list(uid)
        tg.send(chat_id, top_text(uid), main_kb())
    elif low.startswith("/filters"):
        tg.send(chat_id, filters_text(st), filters_kb(st))
    elif low.startswith("/refresh"):
        do_refresh(uid, chat_id, tg)
    elif low.startswith("/daily"):
        if str(chat_id) in SUBS:
            SUBS.discard(str(chat_id))
            tg.send(chat_id, "Ежедневный дайджест выключен.")
        else:
            SUBS.add(str(chat_id))
            tg.send(chat_id, "Включил. Каждый день в %s буду присылать новые варианты." % REFRESH_AT)
        save_json(SUBS_FILE, sorted(SUBS))
    elif low.startswith("/reset"):
        USERS[uid] = {"budget": DEFAULT_BUDGET, "min_area": 0, "near": False,
                      "flex": False, "rooms": None, "list": [], "pos": 0,
                      "ptype": "flat",
                      "budgets": {"flat": DEFAULT_BUDGET,
                                  "house": DEFAULT_HOUSE_BUDGET},
                      "current": None, "current_msg": None}
        tg.send(chat_id, "Фильтры сброшены.", main_kb())
    elif low.startswith("/again") or low.startswith("/forget"):
        restart_feed(tg, chat_id, uid)
    elif low.startswith("/fav"):
        show_favs(tg, chat_id, uid)
    else:
        tg.send(chat_id, "Я ищу квартиры и дома в Нячанге. Нажмите кнопку ниже.", main_kb())


# ---------------------------------------------------------------- обновление раз в сутки

_worker_started = False


def next_refresh_time():
    try:
        hh, mm = [int(x) for x in REFRESH_AT.split(":")]
    except Exception:
        hh, mm = 9, 0
    now = datetime.now()
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def digest(tg, new_items, old_count):
    if not SUBS:
        return
    top = sorted(new_items, key=lambda x: -x["score"] if "score" in x else 0)[:3]
    if not top:
        text = "🌅 Обновил базу (%d объявлений). Новых подходящих за сутки нет." % len(new_items)
        for chat in SUBS:
            tg.send(chat, text)
        return
    for chat in SUBS:
        tg.send(chat, "🌅 <b>Обновление базы</b>\nНовых вариантов: %d. Лучшие:" % len(new_items))
        for i, it in enumerate(top, 1):
            tg.card(chat, it, i)
            mark_seen(chat, it["id"])


def daily_worker(tg):
    while True:
        target = next_refresh_time()
        wait = (target - datetime.now()).total_seconds()
        LOG.info("следующее обновление базы: %s (через %.1f ч)", target.strftime("%d.%m %H:%M"), wait / 3600.0)
        time.sleep(max(60, wait))
        try:
            old, _ = load_cache()
            old_ids = set(x["id"] for x in (old or []))
            items = listings(refresh=True)
            threading.Thread(target=prefetch_images, args=(items,), daemon=True).start()
            fresh = [x for x in items if x["id"] not in old_ids]
            for x in fresh:
                sc, _, _ = score(x)
                x["score"] = round(max(0, sc))
            fresh.sort(key=lambda x: -x["score"])
            LOG.info("дневное обновление: +%d новых", len(fresh))
            digest(tg, fresh, len(items))
        except Exception as e:
            LOG.exception("дневное обновление упало: %s", e)
        time.sleep(65)


# ---------------------------------------------------------------- запуск


def run_bot(token):
    # лог пишем в файл сами: при перенаправлении вывода через PowerShell
    # кириллица превращается в кракозябры
    try:
        from logging.handlers import RotatingFileHandler
        fh = RotatingFileHandler("bot.log", mode="a", encoding="utf-8",
                                 maxBytes=2 * 1024 * 1024, backupCount=3)
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s",
                                          "%H:%M:%S"))
        LOG.addHandler(fh)
    except Exception as e:
        LOG.warning("файловый лог не открылся: %s", e)

    session, info, how = connect_telegram(token)
    if not info:
        print("\nНе удалось подключиться к Telegram.")
        print("Похоже, провайдер блокирует api.telegram.org.")
        print("Варианты:\n"
              "  1) включить VPN и запустить снова;\n"
              "  2) указать прокси в proxy.txt (socks5://127.0.0.1:1080 или "
              "http://127.0.0.1:8080), для socks5: pip install \"requests[socks]\".")
        sys.exit(2)
    tg = Tg(token, session)
    load_state()
    LOG.info("подключён как @%s «%s», %s", info.get("username"), info.get("first_name"), how)

    # меню команд у кнопки «Меню», как у @leomatchbot
    tg.call("setMyDescription", description=(
        "Квартиры и дома в Нячанге: собираю объявления с Chợ Tốt, Mogi, "
        "Alonhadat и Phongtro123, считаю рейтинг 0–100 и показываю по одному — "
        "фото, цена, район, удобства, описание и контакты. Нажмите «Начать»."))
    tg.call("setMyShortDescription", short_description=(
        "Аренда жилья в Нячанге: квартиры и дома с 4 сайтов, рейтинг и карта"))
    tg.call("setMyCommands", commands=[
        {"command": "best", "description": "Лучшие варианты по одному"},
        {"command": "top", "description": "Топ-10 списком"},
        {"command": "filters", "description": "Бюджет, площадь, у моря"},
        {"command": "fav", "description": "Избранное"},
        {"command": "refresh", "description": "Обновить базу сейчас"},
        {"command": "daily", "description": "Ежедневный дайджест"},
        {"command": "reset", "description": "Сбросить фильтры"},
        {"command": "again", "description": "Смотреть всё заново"},
        {"command": "help", "description": "Справка"},
    ])

    global _worker_started
    if not _worker_started:
        _worker_started = True
        threading.Thread(target=daily_worker, args=(tg,), daemon=True).start()

    LOG.info("бот запущен, слушаю Telegram…")
    offset = 0
    while True:
        try:
            r = tg.session.get(tg.base + "getUpdates",
                               params={"offset": offset, "timeout": 30,
                                       "allowed_updates": json.dumps(["message", "callback_query"])},
                               timeout=45)
            data = r.json()
            if not data.get("ok"):
                LOG.warning("getUpdates: %s", data.get("description"))
                time.sleep(3)
                continue
            for upd in data.get("result") or []:
                offset = upd["update_id"] + 1
                try:
                    if "message" in upd:
                        m = upd["message"]
                        LOG.info("→ сообщение из чата %s: %s",
                                 m.get("chat", {}).get("id"), (m.get("text") or "")[:60])
                        handle_message(tg, m)
                    elif "callback_query" in upd:
                        c = upd["callback_query"]
                        LOG.info("→ кнопка %s из чата %s", c.get("data"),
                                 (c.get("message") or {}).get("chat", {}).get("id"))
                        handle_callback(tg, c)
                except Exception as e:
                    LOG.exception("ошибка обработки апдейта: %s", e)
        except requests.exceptions.ReadTimeout:
            continue
        except KeyboardInterrupt:
            LOG.info("выключаюсь")
            return
        except Exception as e:
            LOG.warning("сеть: %s", e)
            time.sleep(3)


def cli(argv):
    budget = DEFAULT_BUDGET
    top = 10
    sources = ALL_SOURCES
    for i, a in enumerate(argv):
        if a == "--budget" and i + 1 < len(argv):
            budget = int(argv[i + 1])
        if a == "--top" and i + 1 < len(argv):
            top = int(argv[i + 1])
        if a == "--sources" and i + 1 < len(argv):
            sources = [x.strip() for x in argv[i + 1].split(",") if x.strip()]

    items = listings(refresh="--refresh" in argv, sources=sources)
    res = rank(items, budget=budget)
    by_src = {}
    for it in items:
        by_src[it["source"]] = by_src.get(it["source"], 0) + 1
    LOG.info("по источникам: %s", by_src)
    print("\nБюджет: %s VND/мес | в базе: %d | подходит: %d\n" % (vnd(budget), len(items), len(res)))
    for i, it in enumerate(res[:top], 1):
        f = it["flags"]
        marks = []
        if it["contract"] == "flex":
            marks.append("гибкий")
        if it["contract"] == "rigid":
            marks.append("6+ мес")
        if f["balcony"]:
            marks.append("балкон")
        if f["no_lift"]:
            marks.append("без лифта")
        if f["russian"]:
            marks.append("RU")
        print("%2d. %3d  %s VND  %s  %s  %s" % (
            i, it["score"], vnd(it["price"]),
            (str(it["area"]) + " м²") if it["area"] else "  ?  ",
            (it.get("address") or it["title"])[:46],
            ("· " + ", ".join(marks)) if marks else ""))
        if it["beach"] is not None:
            print("      море %s%d м · %s · %s" % (
                "≈" if it["beach_approx"] else "", int(it["beach"]),
                SOURCE_TITLES.get(it["source"], it["source"]), it.get("date_text") or ""))
        print("      " + it["link"])


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        # иначе эмодзи в логах на Windows-консоли дают UnicodeEncodeError
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = sys.argv[1:]

    if "--svc" in args:
        for s in ALL_SOURCES:
            try:
                got = FETCHERS[s](DEFAULT_BUDGET)
                print("%-8s OK, %d объявлений" % (s, len(got)))
            except Exception as e:
                print("%-8s FAIL: %s" % (s, e))
        return
    if "--cli" in args:
        cli(args)
        return

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token and os.path.exists("token.txt"):
        token = open("token.txt", "r", encoding="utf-8").read().strip()
    if not token:
        print("Нет токена.\n"
              "1) @BotFather -> /newbot -> получите токен\n"
              "2) положите его в token.txt рядом с bot.py")
        sys.exit(1)
    run_bot(token)


# состояние читаем сразу при импорте: иначе любой внешний скрипт,
# сохранивший избранное, затрёт файл пустым словарём
load_state()


if __name__ == "__main__":
    main()
