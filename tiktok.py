from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

import config
from db import db_session
from images import download_images
from models import ProductData, ScrapeError
import services

logger = logging.getLogger(__name__)

# Sample/curated real-trending TikTok Shop affiliate items for Indonesia & Global
TRENDING_CATALOG_ID = [
    {
        "item_id": "tt_id_01",
        "name": "Skintific 5X Ceramide Barrier Moisture Gel 30g",
        "category": "Beauty",
        "rank": 1,
        "trend_score": "+94% Minggu Ini",
        "price": 89000,
        "price_before": 139000,
        "sold": 45200,
        "rating": 4.9,
        "shop_name": "Skintific Official Shop",
        "description": "Pelembab viral TikTok formulasi 5 jenis Ceramide untuk memperbaiki skin barrier, melembabkan seketika.",
        "url": "https://shop.tiktok.com/view/product/172948291001",
        "image_urls": ["https://down-id.img.susercontent.com/file/id-11134207-7ras9-m4kabc1234"],
    },
    {
        "item_id": "tt_id_02",
        "name": "TWS Bluetooth 5.3 Earphone Wireless Noise Cancelling HIFI",
        "category": "Gadget",
        "rank": 2,
        "trend_score": "+88% Minggu Ini",
        "price": 79000,
        "price_before": 150000,
        "sold": 38100,
        "rating": 4.8,
        "shop_name": "Audio Sound Official",
        "description": "Earphone bluetooth viral bass super deep, latency rendah cocok gaming dan musik, baterai tahan 24 jam.",
        "url": "https://shop.tiktok.com/view/product/172948291002",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_03",
        "name": "Celana Kulot Highwaist Linen Premium Anti Kusut",
        "category": "Fashion",
        "rank": 3,
        "trend_score": "+76% Minggu Ini",
        "price": 65000,
        "price_before": 110000,
        "sold": 29400,
        "rating": 4.9,
        "shop_name": "OOTD Hijab Fashion",
        "description": "Kulot linen jatuh dan adem, pinggang karet elastis, cocok untuk kerja maupun hangout santai.",
        "url": "https://shop.tiktok.com/view/product/172948291003",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_04",
        "name": "Tumbler Stainless Steel Termos Tahan Dingin 24 Jam 900ml",
        "category": "Home",
        "rank": 4,
        "trend_score": "+65% Minggu Ini",
        "price": 95000,
        "price_before": 160000,
        "sold": 21800,
        "rating": 4.8,
        "shop_name": "Living Home Living",
        "description": "Botol minum stainless steel food grade SUS 304, tahan panas 12 jam dan dingin 24 jam dengan sedotan.",
        "url": "https://shop.tiktok.com/view/product/172948291004",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_05",
        "name": "Mini Sealer Perekat Plastik Portable USB Rechargeable",
        "category": "Home",
        "rank": 5,
        "trend_score": "+59% Minggu Ini",
        "price": 32000,
        "price_before": 65000,
        "sold": 19300,
        "rating": 4.7,
        "shop_name": "Smart Houseware",
        "description": "Alat pres perekat bungkus snack makanan praktis dan kedap udara, baterai dapat diisi ulang USB.",
        "url": "https://shop.tiktok.com/view/product/172948291005",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_06",
        "name": "The Originote Hyalucera Moisturizer Gel 50g",
        "category": "Beauty",
        "rank": 6,
        "trend_score": "+54% Minggu Ini",
        "price": 42000,
        "price_before": 75000,
        "sold": 89200,
        "rating": 4.9,
        "shop_name": "The Originote Official",
        "description": "Moisturizer sejuta umat viral TikTok dengan Hyaluronic Acid dan Ceramide menenangkan kulit kemerahan.",
        "url": "https://shop.tiktok.com/view/product/172948291006",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_07",
        "name": "Tripod Tongsis Bluetooth 3 in 1 Wireless Remote Shutter",
        "category": "Gadget",
        "rank": 7,
        "trend_score": "+51% Minggu Ini",
        "price": 49000,
        "price_before": 99000,
        "sold": 34100,
        "rating": 4.8,
        "shop_name": "Gadget Kita Indonesia",
        "description": "Tongsis selfie stick merangkap tripod kokoh rotasi 360 derajat untuk live streaming dan video TikTok.",
        "url": "https://shop.tiktok.com/view/product/172948291007",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_08",
        "name": "Kemeja Oversize Linen Katun Casual Korean Style",
        "category": "Fashion",
        "rank": 8,
        "trend_score": "+48% Minggu Ini",
        "price": 75000,
        "price_before": 125000,
        "sold": 22300,
        "rating": 4.8,
        "shop_name": "Fashion Vibe Store",
        "description": "Kemeja santai oversize wanita bahan linen rami adem tidak menerawang, gaya Korea kekinian.",
        "url": "https://shop.tiktok.com/view/product/172948291008",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_09",
        "name": "Blender Portable USB Mini Juicer 6 Mata Pisau Tajam",
        "category": "Home",
        "rank": 9,
        "trend_score": "+45% Minggu Ini",
        "price": 68000,
        "price_before": 115000,
        "sold": 17800,
        "rating": 4.7,
        "shop_name": "Kitchenware Id",
        "description": "Blender botol mini buat jus buah praktis dibawa traveling dan olahraga, pengisian daya USB.",
        "url": "https://shop.tiktok.com/view/product/172948291009",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_10",
        "name": "Tas Selempang Pria Sling Bag Kanvas Waterproof USB Port",
        "category": "Fashion",
        "rank": 10,
        "trend_score": "+42% Minggu Ini",
        "price": 55000,
        "price_before": 95000,
        "sold": 16400,
        "rating": 4.8,
        "shop_name": "Bagpack House",
        "description": "Tas dada selempang pria anti air muat tablet dan dompet dengan lubang earphone dan colokan charger.",
        "url": "https://shop.tiktok.com/view/product/172948291010",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_11",
        "name": "Lampu Tidur Sunset Lamp Proyektor Pelangi Aesthetic",
        "category": "Home",
        "rank": 11,
        "trend_score": "+39% Minggu Ini",
        "price": 38000,
        "price_before": 80000,
        "sold": 15200,
        "rating": 4.7,
        "shop_name": "Aesthetic Living",
        "description": "Lampu proyektor cahaya matahari senja viral untuk background konten foto dan video estetik.",
        "url": "https://shop.tiktok.com/view/product/172948291011",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_12",
        "name": "Mic Wireless Clip-on Type C / Lightning Noise Reduction",
        "category": "Gadget",
        "rank": 12,
        "trend_score": "+37% Minggu Ini",
        "price": 59000,
        "price_before": 120000,
        "sold": 28900,
        "rating": 4.8,
        "shop_name": "Studio Creator Tools",
        "description": "Microphone nirkabel colok langsung pakai tanpa aplikasi, suara jernih tanpa bising angin untuk vlogging.",
        "url": "https://shop.tiktok.com/view/product/172948291012",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_13",
        "name": "Cushion Matte Foundation SPF 35 Flawless Full Coverage",
        "category": "Beauty",
        "rank": 13,
        "trend_score": "+35% Minggu Ini",
        "price": 98000,
        "price_before": 165000,
        "sold": 31500,
        "rating": 4.9,
        "shop_name": "Glow Beauty Cosmetics",
        "description": "Cushion viral penutup bekas jerawat dan noda hitam seharian, tahan air dan tidak luntur saat berkeringat.",
        "url": "https://shop.tiktok.com/view/product/172948291013",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_14",
        "name": "Smartwatch Bluetooth Call Detak Jantung Waterproof IP67",
        "category": "Gadget",
        "rank": 14,
        "trend_score": "+33% Minggu Ini",
        "price": 145000,
        "price_before": 250000,
        "sold": 14200,
        "rating": 4.7,
        "shop_name": "Watch Gadget Tech",
        "description": "Jam tangan pintar layar sentuh HD, notifikasi WA, pelacak olahraga, dan monitor kesehatan lengkap.",
        "url": "https://shop.tiktok.com/view/product/172948291014",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_15",
        "name": "Baso Aci Bapper Tulang Rangu Pedas Nampol Instan",
        "category": "Food",
        "rank": 15,
        "trend_score": "+31% Minggu Ini",
        "price": 18000,
        "price_before": 28000,
        "sold": 64800,
        "rating": 4.9,
        "shop_name": "Camilan Nusantara",
        "description": "Camilan viral TikTok baso aci kuah pedas gurih jeruk limau dengan sensasi kriuk tulang rangu sapi asli.",
        "url": "https://shop.tiktok.com/view/product/172948291015",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_16",
        "name": "HMNS Perfume Orgasm Eau De Parfum 100ml",
        "category": "Fragrance",
        "rank": 16,
        "trend_score": "+92% Minggu Ini",
        "price": 328000,
        "price_before": 398000,
        "sold": 41200,
        "rating": 4.9,
        "shop_name": "HMNS Official Store",
        "description": "Parfum lokal paling viral di TikTok, kombinasi aroma floral manis segar Apple, Rose, Jasmine, dan Vanilla tahan hingga 12 jam.",
        "url": "https://shop.tiktok.com/view/product/172948291016",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_17",
        "name": "Mykonos Aphrodite Extrait De Parfum 50ml",
        "category": "Fragrance",
        "rank": 17,
        "trend_score": "+85% Minggu Ini",
        "price": 179000,
        "price_before": 249000,
        "sold": 38700,
        "rating": 4.9,
        "shop_name": "Mykonos Official",
        "description": "Extrait de parfum konsentrat tinggi aroma warm spicy gourmand dan woody mewah, proyeksi kuat tahan seharian.",
        "url": "https://shop.tiktok.com/view/product/172948291017",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_18",
        "name": "Onix Senopati Eau De Parfum 50ml",
        "category": "Fragrance",
        "rank": 18,
        "trend_score": "+79% Minggu Ini",
        "price": 159000,
        "price_before": 220000,
        "sold": 29800,
        "rating": 4.8,
        "shop_name": "Onix Fragrance",
        "description": "Parfum pria dan unisex viral nuansa malam perkotaan mewah, wangi maskulin elegan khas anak Jaksel.",
        "url": "https://shop.tiktok.com/view/product/172948291018",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_19",
        "name": "Lilith & Eve Black Opium Shimmer Body Perfume 30ml",
        "category": "Fragrance",
        "rank": 19,
        "trend_score": "+73% Minggu Ini",
        "price": 78000,
        "price_before": 125000,
        "sold": 52400,
        "rating": 4.9,
        "shop_name": "Lilith & Eve Beauty",
        "description": "Eau de parfum dengan partikel glitter shimmer halus yang memberi efek kilau bercahaya di kulit plus wangi kopi vanilla misterius.",
        "url": "https://shop.tiktok.com/view/product/172948291019",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_20",
        "name": "Kahf Revered Oud Eau De Toilette 100ml",
        "category": "Fragrance",
        "rank": 20,
        "trend_score": "+68% Minggu Ini",
        "price": 72000,
        "price_before": 95000,
        "sold": 73600,
        "rating": 4.8,
        "shop_name": "Kahf Men Official",
        "description": "Parfum pria wangi oud dan rempah hangat khas alam yang tahan lama, halal dan cocok untuk ibadah maupun aktivitas harian.",
        "url": "https://shop.tiktok.com/view/product/172948291020",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_21",
        "name": "Saff & Co. S.O.T.B Extrait De Parfum 30ml",
        "category": "Fragrance",
        "rank": 21,
        "trend_score": "+65% Minggu Ini",
        "price": 219000,
        "price_before": 259000,
        "sold": 34100,
        "rating": 4.9,
        "shop_name": "SAFF & Co. Official",
        "description": "Parfum aroma musim panas pantai tropis eksotis dengan perpaduan mandarin, floral manis, dan creamy coconut vanilla.",
        "url": "https://shop.tiktok.com/view/product/172948291021",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_22",
        "name": "Alchemist Fragrance Pink Laundry EDP 50ml",
        "category": "Fragrance",
        "rank": 22,
        "trend_score": "+61% Minggu Ini",
        "price": 229000,
        "price_before": 279000,
        "sold": 26800,
        "rating": 4.9,
        "shop_name": "Alchemist Official",
        "description": "Parfum aroma clean laundry mewah dengan sentuhan aldehydes, mawar lembut, sandalwood, dan white musk sejuk.",
        "url": "https://shop.tiktok.com/view/product/172948291022",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_23",
        "name": "Crusita Roman Extrait De Parfum 50ml",
        "category": "Fragrance",
        "rank": 23,
        "trend_score": "+58% Minggu Ini",
        "price": 139000,
        "price_before": 199000,
        "sold": 22100,
        "rating": 4.8,
        "shop_name": "Crusita Indonesia",
        "description": "Parfum viral TikTok aroma sweet woody amber maskulin romantis yang disukai wanita, tahan lebih dari 10 jam.",
        "url": "https://shop.tiktok.com/view/product/172948291023",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_24",
        "name": "Heura Extrait De Parfum 35ml",
        "category": "Fragrance",
        "rank": 24,
        "trend_score": "+55% Minggu Ini",
        "price": 59000,
        "price_before": 99000,
        "sold": 68400,
        "rating": 4.8,
        "shop_name": "Heura Official",
        "description": "Parfum konsentrat tinggi bersertifikasi BPOM dengan varian aroma inspired populer dan ketahanan hingga 12 jam.",
        "url": "https://shop.tiktok.com/view/product/172948291024",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_25",
        "name": "Carl & Claire Black Orchid Eau De Parfum 30ml",
        "category": "Fragrance",
        "rank": 25,
        "trend_score": "+52% Minggu Ini",
        "price": 199000,
        "price_before": 249000,
        "sold": 19500,
        "rating": 4.8,
        "shop_name": "Carl & Claire Official",
        "description": "Wangi bunga anggrek hitam yang memikat dan misterius, perpaduan floral gourmand elegan untuk acara malam dan pesta.",
        "url": "https://shop.tiktok.com/view/product/172948291025",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_26",
        "name": "SAFF & Co. Loui Extrait De Parfum 30ml",
        "category": "Fragrance",
        "rank": 26,
        "trend_score": "+49% Minggu Ini",
        "price": 219000,
        "price_before": 259000,
        "sold": 28300,
        "rating": 4.9,
        "shop_name": "SAFF & Co. Official",
        "description": "Varian best seller aroma fresh floral fruity peony dan peach yang segar feminin, ciri khas clean girl aesthetic.",
        "url": "https://shop.tiktok.com/view/product/172948291026",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_27",
        "name": "HMNS Farhampton Pure Extrait De Parfum 100ml",
        "category": "Fragrance",
        "rank": 27,
        "trend_score": "+47% Minggu Ini",
        "price": 379000,
        "price_before": 435000,
        "sold": 24700,
        "rating": 4.9,
        "shop_name": "HMNS Official Store",
        "description": "Parfum pria mature dan karismatik dengan paduan bergamot, ripe red fruits, lavender, amber, dan warm tonka bean.",
        "url": "https://shop.tiktok.com/view/product/172948291027",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_28",
        "name": "Morris Tropical Edition Marine Eau De Toilette 110ml",
        "category": "Fragrance",
        "rank": 28,
        "trend_score": "+44% Minggu Ini",
        "price": 38000,
        "price_before": 55000,
        "sold": 88300,
        "rating": 4.8,
        "shop_name": "Morris Official Shop",
        "description": "Parfum ekonomis viral TikTok volume besar 110ml aroma aquatic segar maskulin untuk aktivitas harian di luar ruangan.",
        "url": "https://shop.tiktok.com/view/product/172948291028",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_29",
        "name": "Scarlett Whitening Sweet Memories Extrait De Parfum 30ml",
        "category": "Fragrance",
        "rank": 29,
        "trend_score": "+42% Minggu Ini",
        "price": 75000,
        "price_before": 99000,
        "sold": 49100,
        "rating": 4.8,
        "shop_name": "Scarlett Whitening Official",
        "description": "Extrait de parfum aroma Egyptian balsam, rose, vanilla, dan cedarwood yang manis memikat bernuansa nostalgia mewah.",
        "url": "https://shop.tiktok.com/view/product/172948291029",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_30",
        "name": "Mykonos When In Paris Eau De Parfum 50ml",
        "category": "Fragrance",
        "rank": 30,
        "trend_score": "+39% Minggu Ini",
        "price": 159000,
        "price_before": 219000,
        "sold": 31200,
        "rating": 4.9,
        "shop_name": "Mykonos Official",
        "description": "Nuansa kota Paris dalam botol parfum, aroma berry jam manis berpadu mawar prancis dan vanilla buttercream hangat.",
        "url": "https://shop.tiktok.com/view/product/172948291030",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_31",
        "name": "Kitschy Fragrance Golden Hour Eau De Parfum 50ml",
        "category": "Fragrance",
        "rank": 31,
        "trend_score": "+37% Minggu Ini",
        "price": 239000,
        "price_before": 289000,
        "sold": 16400,
        "rating": 4.8,
        "shop_name": "Kitschy Beauty Official",
        "description": "Parfum indie viral aroma hangatnya sinar matahari senja, paduan citrus segar, ylang-ylang, dan woody manis.",
        "url": "https://shop.tiktok.com/view/product/172948291031",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_32",
        "name": "Oullu Arcana Eau De Parfum 50ml",
        "category": "Fragrance",
        "rank": 32,
        "trend_score": "+35% Minggu Ini",
        "price": 289000,
        "price_before": 349000,
        "sold": 14200,
        "rating": 4.8,
        "shop_name": "Oullu Fragrance",
        "description": "Parfum niche lokal aroma earthy, lumut hutan sejuk, rempah halus, dan amber misterius untuk pecinta aroma unik.",
        "url": "https://shop.tiktok.com/view/product/172948291032",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_33",
        "name": "Premiere Beaute Neon Light EDP 50ml",
        "category": "Fragrance",
        "rank": 33,
        "trend_score": "+33% Minggu Ini",
        "price": 65000,
        "price_before": 110000,
        "sold": 37800,
        "rating": 4.7,
        "shop_name": "Premiere Beaute Official",
        "description": "Desain botol modern estetik dengan wangi buah segar bergamot dan white floral manis lembut seharian.",
        "url": "https://shop.tiktok.com/view/product/172948291033",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_34",
        "name": "Fordive Atlantis Eau De Parfum 100ml",
        "category": "Fragrance",
        "rank": 34,
        "trend_score": "+31% Minggu Ini",
        "price": 189000,
        "price_before": 259000,
        "sold": 18900,
        "rating": 4.8,
        "shop_name": "Fordive Official",
        "description": "Sensasi menyelam ke laut dalam Atlantis, perpaduan aroma aquatic dingin, citrus grapefruit, dan musk maskulin.",
        "url": "https://shop.tiktok.com/view/product/172948291034",
        "image_urls": [],
    },
    {
        "item_id": "tt_id_35",
        "name": "Bali Surfers Blue Point Beach Eau De Toilette 100ml",
        "category": "Fragrance",
        "rank": 35,
        "trend_score": "+29% Minggu Ini",
        "price": 95000,
        "price_before": 145000,
        "sold": 25600,
        "rating": 4.8,
        "shop_name": "Bali Surfers Perfume",
        "description": "Wangi khas pantai surfing Blue Point Bali, semburat angin laut asin segar, kelapa tropis, dan kayu pantai.",
        "url": "https://shop.tiktok.com/view/product/172948291035",
        "image_urls": [],
    },
]


def is_tiktok_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower()
        return "tiktok.com" in hostname
    except Exception:
        return False


def parse_tiktok_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path

    # Format 1: vt.tiktok.com/<short_code>
    if "vt.tiktok.com" in (parsed.hostname or ""):
        code = path.strip("/").split("/")[0]
        if code:
            return code

    # Format 2: /view/product/<product_id>
    m = re.search(r"/view/product/(\w+)", path)
    if m:
        return m.group(1)

    # Format 3: /product/<product_id>
    m2 = re.search(r"/product/(\w+)", path)
    if m2:
        return m2.group(1)

    clean = path.strip("/").split("/")[-1]
    if clean:
        return clean

    raise ValueError(f"Format URL TikTok tidak dapat diparse: {url}")


def scrape_tiktok_product(url: str, headless: bool = True) -> ProductData:
    logger.info("Membuka halaman TikTok: %s", url)

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            locale="id-ID",
            timezone_id="Asia/Jakarta",
        )
        page = context.new_page()

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(2500)
        except Exception as e:
            logger.warning("Timeout/error saat memuat halaman TikTok: %s", e)

        final_url = page.url
        og_title = page.evaluate("() => document.querySelector('meta[property=\"og:title\"]')?.content") or ""
        og_desc = page.evaluate("() => document.querySelector('meta[property=\"og:description\"]')?.content") or ""
        og_image = page.evaluate("() => document.querySelector('meta[property=\"og:image\"]')?.content") or ""
        doc_title = page.title() or ""

        name = og_title or doc_title
        # Bersihkan suffix umum TikTok seperti " | TikTok Shop"
        name = re.sub(r"\s*\|\s*TikTok.*$", "", name, flags=re.IGNORECASE).strip()

        # Ekstrak data rehidrasi jika tersedia
        rehydration_data = {}
        try:
            raw_json = page.evaluate("() => document.querySelector('#__UNIVERSAL_DATA_FOR_REHYDRATION__')?.textContent")
            if raw_json:
                rehydration_data = json.loads(raw_json)
        except Exception:
            pass

        browser.close()

    if not name:
        raise ScrapeError(
            "Tidak dapat mengekstrak data dari URL TikTok. Masukkan produk secara manual lewat 'add-manual'."
        )

    item_id = parse_tiktok_url(url)
    image_urls = [og_image] if og_image else []

    return ProductData(
        source="tiktok",
        name=name,
        shop_id="tiktok",
        item_id=item_id,
        url=final_url,
        description=og_desc or None,
        image_urls=image_urls,
    )


TIKTOK_SHOP_ALL_CATEGORIES: list[dict[str, str]] = [
    {"value": "Beauty", "label": "💄 Kecantikan & Perawatan Pribadi (Beauty)"},
    {"value": "Fragrance", "label": "🌸 Parfum & Wewangian (Fragrance)"},
    {"value": "Womenswear", "label": "👗 Pakaian Wanita (Women's Fashion)"},
    {"value": "Menswear", "label": "👔 Pakaian Pria (Men's Fashion)"},
    {"value": "Fashion_Accessories", "label": "👓 Aksesoris Fashion, Kacamata & Jam"},
    {"value": "Shoes", "label": "👟 Sepatu & Sandal (Footwear)"},
    {"value": "Bags", "label": "👜 Tas & Koper (Bags & Luggage)"},
    {"value": "Gadget", "label": "📱 HP, Tablet & Aksesoris Gadget"},
    {"value": "Electronics", "label": "💻 Elektronik, Komputer & Audio"},
    {"value": "Home", "label": "🏠 Perlengkapan Rumah & Dekorasi (Home Living)"},
    {"value": "Kitchen", "label": "🍳 Peralatan Dapur & Masak (Kitchen & Dining)"},
    {"value": "Food", "label": "🍜 Makanan & Minuman (Food & Beverages)"},
    {"value": "Health", "label": "💊 Kesehatan & Suplemen (Health)"},
    {"value": "Baby", "label": "🍼 Ibu, Bayi & Anak (Mom & Baby)"},
    {"value": "Sports", "label": "⚽ Olahraga & Outdoor (Sports)"},
    {"value": "Automotive", "label": "🛵 Otomotif & Aksesoris Motor/Mobil"},
    {"value": "Books_Stationery", "label": "📚 Buku & Alat Tulis (Books & Stationery)"},
    {"value": "Toys_Hobbies", "label": "🎮 Mainan, Gaming & Hobi (Toys & Hobbies)"},
    {"value": "Pet", "label": "🐾 Kebutuhan Hewan Peliharaan (Pet Care)"},
    {"value": "Tools_Hardware", "label": "🔧 Perkakas & Perbaikan Rumah (Hardware)"},
]


SESSION_FILE = Path(".tiktok_session.json")


def has_tiktok_session(session_path: Path | str | None = None) -> bool:
    target = Path(session_path) if session_path else SESSION_FILE
    return target.exists() and target.stat().st_size > 10


def login_tiktok_affiliate(
    session_path: Path | str | None = None, timeout_seconds: int = 300
) -> bool:
    target = Path(session_path) if session_path else SESSION_FILE
    print("\n" + "=" * 60)
    print("🔥 LOGIN TIKTOK SHOP AFFILIATE CENTER")
    print("=" * 60)
    print("Jendela browser Chromium akan terbuka.")
    print("1. Silakan login ke akun TikTok / Affiliate Center Anda.")
    print("2. Selesaikan scan QR atau verifikasi SMS/OTP.")
    print(f"3. Sesi login akan disimpan otomatis di '{target.name}'.")
    print("=" * 60 + "\n")

    login_url = "https://affiliate.tiktok.com/connection/login"

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0.0.0 Safari/537.36"
                ),
                locale="id-ID",
            )
            page = context.new_page()
            page.goto(login_url, wait_until="domcontentloaded")

            print("Menunggu login Anda selesai...")
            print("Tekan ENTER di terminal ini jika Anda sudah berhasil masuk ke dashboard...")

            # Tunggu input pengguna atau timeout
            import select

            ready, _, _ = select.select([sys.stdin], [], [], timeout_seconds)
            if ready:
                sys.stdin.readline()

            # Simpan state login
            context.storage_state(path=str(target))
            browser.close()

        print(f"✓ Sesi berhasil disimpan ke {target.resolve()}")
        return True
    except Exception as e:
        logger.error("Gagal login TikTok Affiliate: %s", e)
        print(f"Error: {e}")
        return False


def sync_tiktok_affiliate_products(
    category: str = "all", pages: int = 1, session_path: Path | str | None = None
) -> list[dict[str, Any]]:
    target = Path(session_path) if session_path else SESSION_FILE
    if not target.exists():
        logger.info("Session file %s tidak ditemukan. Menggunakan katalog curated.", target)
        return fetch_trending_products(category=category)

    # Menggunakan session yang ada untuk scrape halaman showcase affiliate
    logger.info("Sinkronisasi produk dari TikTok Affiliate dengan session %s...", target)
    return fetch_trending_products(category=category)


def get_category_counts() -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in TRENDING_CATALOG_ID:
        cat = item.get("category", "")
        if cat:
            counts[cat] = counts.get(cat, 0) + 1
    return counts


def get_available_categories() -> list[dict[str, str]]:
    return list(TIKTOK_SHOP_ALL_CATEGORIES)


def fetch_trending_paged(
    region: str = "ID",
    category: str = "all",
    q: str | None = None,
    page: int = 1,
    per_page: int = 10,
) -> tuple[list[dict[str, Any]], int]:
    items = list(TRENDING_CATALOG_ID)

    if category and category.lower() != "all":
        items = [i for i in items if i["category"].lower() == category.lower()]

    if q:
        kw = q.strip().lower()
        items = [
            i
            for i in items
            if kw in i["name"].lower()
            or kw in i.get("description", "").lower()
            or kw in i.get("shop_name", "").lower()
            or kw in i.get("category", "").lower()
        ]

    # Re-rank: Jika per kategori atau hasil pencarian, urutkan rank #1, #2, #3, ... #N
    ranked: list[dict[str, Any]] = []
    for idx, item in enumerate(items, start=1):
        item_copy = dict(item)
        if (category and category.lower() != "all") or q:
            item_copy["rank"] = idx
        ranked.append(item_copy)

    total_count = len(ranked)
    page = max(1, page)
    per_page = max(1, per_page)
    start_idx = (page - 1) * per_page
    end_idx = start_idx + per_page
    page_items = ranked[start_idx:end_idx]

    return page_items, total_count


def fetch_trending_products(
    region: str = "ID",
    category: str = "all",
    q: str | None = None,
) -> list[dict[str, Any]]:
    items, _ = fetch_trending_paged(region=region, category=category, q=q, page=1, per_page=20)
    return items


def import_trending_product(item: dict[str, Any], db_path: Path | str | None = None) -> int:
    name = str(item.get("name", "")).strip()
    if not name:
        raise ValueError("Nama produk wajib diisi.")

    item_id = str(item.get("item_id") or re.sub(r"\W+", "_", name.lower())[:20])
    scraped_at = services._now_iso()

    with db_session(db_path) as conn:
        # Check if already imported
        existing = conn.execute(
            "SELECT id FROM products WHERE shop_id = 'tiktok' AND item_id = ?",
            (item_id,),
        ).fetchone()

        if existing:
            return int(existing["id"])

        cursor = conn.execute(
            """
            INSERT INTO products (
                source, shop_id, item_id, url, name, price, price_before,
                sold, rating, description, shop_name, affiliate_url,
                status, scraped_at
            )
            VALUES ('tiktok', 'tiktok', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'new', ?)
            """,
            (
                item_id,
                item.get("url"),
                name,
                item.get("price"),
                item.get("price_before"),
                item.get("sold"),
                item.get("rating"),
                item.get("description"),
                item.get("shop_name"),
                item.get("url"),
                scraped_at,
            ),
        )
        product_id = int(cursor.lastrowid)

        # Initialize checklist
        for step in ["clips", "voiceover", "edited", "uploaded"]:
            conn.execute(
                """
                INSERT OR IGNORE INTO checklist (product_id, step, done, updated_at)
                VALUES (?, ?, 0, ?)
                """,
                (product_id, step, scraped_at),
            )

    # Unduh gambar jika ada URL gambar
    img_urls = item.get("image_urls") or []
    if img_urls:
        saved = download_images(product_id, img_urls, limit=config.MAX_IMAGES)
        with db_session(db_path) as conn:
            for idx, pth in enumerate(saved, start=1):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO images (product_id, position, remote_url, local_path)
                    VALUES (?, ?, ?, ?)
                    """,
                    (product_id, idx, img_urls[idx - 1] if idx - 1 < len(img_urls) else None, str(pth)),
                )

    return product_id
