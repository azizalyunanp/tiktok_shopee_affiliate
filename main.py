from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import config
import db
from models import BotAffiliateError, ValidationError, ScrapeError, GenerationError
import services


def cmd_init(args: argparse.Namespace) -> int:
    db.init_db()
    print("Database dan folder data berhasil diinisialisasi.")
    return 0


def cmd_add_manual(args: argparse.Namespace) -> int:
    images: list[Path] = []
    if args.images:
        for p in args.images.split(","):
            p_strip = p.strip()
            if p_strip:
                images.append(Path(p_strip))

    data = {
        "name": args.name,
        "price": args.price,
        "price_before": args.price_before,
        "sold": args.sold,
        "rating": args.rating,
        "rating_count": args.rating_count,
        "description": args.desc,
        "shop_name": args.shop_name,
        "url": args.url,
    }

    try:
        product_id = services.add_manual_product(data, images)
        print(f"Produk manual berhasil ditambahkan dengan ID: {product_id}")
        return 0
    except ValidationError as e:
        print(f"Kesalahan input: {e}", file=sys.stderr)
        return 1


def cmd_list(args: argparse.Namespace) -> int:
    products = services.list_products(status=args.status, q=args.q)
    if not products:
        print("Tidak ada produk ditemukan.")
        return 0

    print(f"{'ID':<5} | {'Status':<11} | {'Harga (Rp)':<12} | {'Terjual':<8} | {'Versi':<6} | {'Nama'}")
    print("-" * 80)
    for p in products:
        p_id = p["id"]
        status = p["status"]
        price = f"{p['price']:,}" if p["price"] is not None else "-"
        sold = f"{p['sold']:,}" if p["sold"] is not None else "-"
        version = f"v{p['latest_version']}" if p["latest_version"] else "-"
        name = p["name"][:35] + ("..." if len(p["name"]) > 35 else "")
        print(f"{p_id:<5} | {status:<11} | {price:<12} | {sold:<8} | {version:<6} | {name}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    prod = services.get_product(args.id)
    if not prod:
        print(f"Produk dengan ID {args.id} tidak ditemukan.", file=sys.stderr)
        return 1

    print(f"=== Detail Produk #{prod['id']} ===")
    print(f"Nama         : {prod['name']}")
    print(f"Sumber       : {prod['source']}")
    print(f"Harga        : Rp {prod['price']:,}" if prod['price'] is not None else "Harga        : -")
    print(f"Terjual      : {prod['sold']}")
    print(f"Rating       : {prod['rating']} ({prod['rating_count']} ulasan)")
    print(f"Status       : {prod['status']}")
    print(f"Link Affil   : {prod['affiliate_url'] or '-'}")
    print(f"Toko         : {prod['shop_name'] or '-'}")
    print(f"Deskripsi    : {(prod['description'] or '')[:120]}...")
    print(f"Gambar Lokal : {len(prod['images'])} file")
    print(f"Versi Prompt : {len(prod['prompts'])}")

    prompt_rec = services.get_prompt(args.id, version=args.version)
    if prompt_rec:
        print(f"\n=== Video Plan (Versi {prompt_rec['version']}) ===")
        print(json.dumps(prompt_rec["plan"], indent=2, ensure_ascii=False))
    else:
        print("\nBelum ada prompt yang di-generate.")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    try:
        if args.all:
            out_file = services.export_all()
            print(f"Semua prompt berhasil diekspor ke: {out_file}")
            return 0
        elif args.id is not None:
            out_file = services.export_prompt(args.id, version=args.version)
            print(f"Prompt produk #{args.id} berhasil diekspor ke: {out_file}")
            return 0
        else:
            print("Tentukan <id> produk atau gunakan flag --all.", file=sys.stderr)
            return 1
    except ValidationError as e:
        print(f"Gagal ekspor: {e}", file=sys.stderr)
        return 1


def cmd_status(args: argparse.Namespace) -> int:
    try:
        services.set_status(args.id, args.status)
        print(f"Status produk #{args.id} diubah menjadi '{args.status}'.")
        return 0
    except ValidationError as e:
        print(f"Kesalahan: {e}", file=sys.stderr)
        return 1


def cmd_set_affiliate(args: argparse.Namespace) -> int:
    try:
        services.set_affiliate(args.id, args.url)
        print(f"Link affiliate produk #{args.id} berhasil diperbarui.")
        return 0
    except Exception as e:
        print(f"Kesalahan: {e}", file=sys.stderr)
        return 1


def cmd_scrape(args: argparse.Namespace) -> int:
    # Forward to scraper (akan dihubungkan di Milestone 3)
    try:
        import scraper

        urls: list[str] = []
        if args.file:
            path = Path(args.file)
            if not path.exists():
                print(f"File {args.file} tidak ditemukan.", file=sys.stderr)
                return 1
            urls.extend([line.strip() for line in path.read_text().splitlines() if line.strip()])
        if args.urls:
            urls.extend(args.urls)

        if not urls:
            print("Tidak ada URL yang diberikan.", file=sys.stderr)
            return 1

        for url in urls:
            try:
                prod_id = scraper.scrape_and_save(url, refresh=args.refresh, headless=not args.headed)
                print(f"Berhasil scrape URL {url} -> Produk ID: {prod_id}")
            except ScrapeError as se:
                print(f"Gagal scrape {url}: {se}. Gunakan 'add-manual' sebagai alternatif.", file=sys.stderr)
                return 2
        return 0
    except ImportError:
        print("Modul scraper belum tersedia (Milestone 3).", file=sys.stderr)
        return 2


def cmd_generate(args: argparse.Namespace) -> int:
    # Forward to generator (akan dihubungkan di Milestone 2)
    try:
        import generator

        if args.all_new:
            new_prods = services.list_products(status="new")
            if not new_prods:
                print("Tidak ada produk berstatus 'new'.")
                return 0
            for p in new_prods:
                v = generator.generate_for_product(
                    p["id"],
                    style=args.style,
                    duration=args.duration,
                    use_vision=getattr(args, "vision", False),
                    has_voiceover=getattr(args, "voiceover", False),
                )
                print(f"Produk #{p['id']} berhasil generate prompt versi {v}.")
            return 0

        if args.id is None:
            print("Tentukan <id> produk atau gunakan flag --all-new.", file=sys.stderr)
            return 1

        v = generator.generate_for_product(
            args.id,
            style=args.style,
            duration=args.duration,
            use_vision=getattr(args, "vision", False),
            has_voiceover=getattr(args, "voiceover", False),
        )
        print(f"Produk #{args.id} berhasil generate prompt versi {v}.")
        return 0
    except GenerationError as ge:
        print(f"Kegagalan generate: {ge}", file=sys.stderr)
        return 2
    except ImportError:
        print("Modul generator belum tersedia (Milestone 2).", file=sys.stderr)
        return 2


def cmd_tiktok_login(args: argparse.Namespace) -> int:
    import tiktok

    ok = tiktok.login_tiktok_affiliate()
    return 0 if ok else 1


def cmd_tiktok_sync(args: argparse.Namespace) -> int:
    import tiktok

    items = tiktok.sync_tiktok_affiliate_products(category=args.category, pages=args.pages)
    print(f"Berhasil sinkronisasi {len(items)} produk trending (Kategori: {args.category}).")
    return 0


def cmd_tiktok_schedule(args: argparse.Namespace) -> int:
    try:
        res = services.create_schedule_batch(
            product_id=args.id,
            slot_count=args.slots,
            start_time=args.start,
            interval_hours=args.interval,
            post_mode=args.mode,
        )
        print(f"✓ Batch jadwal dibuat: {res['batch_id']} ({res['slot_count']} slot)")
        for s in res["slots"]:
            print(f"  Slot #{s['slot_no']}: {s['scheduled_time']} -> {s['video_path']}")
        return 0
    except ValidationError as e:
        print(f"Kesalahan: {e}", file=sys.stderr)
        return 1


def cmd_tiktok_post(args: argparse.Namespace) -> int:
    try:
        res = services.execute_scheduled_post(args.post_id)
        print(f"✓ Status: {res.get('status')} — {res.get('message')}")
        return 0
    except Exception as e:
        print(f"Gagal post: {e}", file=sys.stderr)
        return 2


def cmd_set_tiktok(args: argparse.Namespace) -> int:
    prod = services.get_product(args.id)
    if not prod:
        print(f"Produk #{args.id} tidak ditemukan.", file=sys.stderr)
        return 1
    title = args.link_title or (prod["name"][:30] if args.product_id else None)
    services.update_product_tiktok_info(args.id, args.product_id, title)
    print(f"✓ Info TikTok produk #{args.id} disimpan (Product ID: {args.product_id}).")
    return 0


def cmd_kalodata_rank(args: argparse.Namespace) -> int:
    import kalodata

    if not kalodata.is_kalodata_configured():
        print("KaloData API key belum dikonfigurasi.", file=sys.stderr)
        return 1

    try:
        items, _, err = kalodata.fetch_trending_products(
            region=args.region,
            date_range=args.range,
            keyword=args.q,
            limit=args.limit,
        )
        if err:
            print(f"Peringatan: {err}", file=sys.stderr)
        if not items:
            print("Tidak ada produk trending ditemukan.")
            return 0

        print(f"\n🔥 Top Trending TikTok Shop [{args.region.upper()}] ({args.range}):")
        print(f"{'Rank':<5} | {'Product ID':<20} | {'Omset / Revenue':<16} | {'Terjual':<10} | {'Nama Produk'}")
        print("-" * 90)
        for it in items:
            p_id = str(it["item_id"])
            rev = it.get("trend_score", "-")
            sold = f"{it.get('sold', 0):,}"
            name = it["name"][:36] + ("..." if len(it["name"]) > 36 else "")
            print(f"#{it['rank']:<4} | {p_id:<20} | {rev:<16} | {sold:<10} | {name}")
        print("\nTip: Jalankan `python main.py kalodata-import <product_id>` untuk mengimpor produk lengkap.")
        return 0
    except Exception as e:
        print(f"Gagal mengambil data Kalodata: {e}", file=sys.stderr)
        return 2


def cmd_kalodata_import(args: argparse.Namespace) -> int:
    import kalodata

    if not kalodata.is_kalodata_configured():
        print("KaloData API key belum dikonfigurasi.", file=sys.stderr)
        return 1

    try:
        print(f"Mengimpor produk #{args.product_id} dari KaloData (foto HD, ulasan & video viral)...")
        prod_id = kalodata.import_kalodata_product(args.product_id, region=args.region)
        print(f"✓ Berhasil mengimpor ke database lokal! Produk ID: #{prod_id}")
        print(f"Ketik `python main.py show {prod_id}` untuk melihat detail produk.")
        return 0
    except Exception as e:
        print(f"Gagal impor produk Kalodata: {e}", file=sys.stderr)
        return 2


def cmd_flow(args: argparse.Namespace) -> int:
    if getattr(args, "status", False) or args.id is None:
        st = services.check_flow_status()
        print("=== STATUS GOOGLE FLOW CONNECTOR ===")
        print(f"Installed: {'Ya' if st.get('installed') else 'Tidak'}")
        print(f"Connected: {'Ya' if st.get('connected') else 'Tidak'}")
        print(f"Logged in: {'Ya' if st.get('logged_in') else 'Tidak'}")
        print(f"Tab visible: {'Ya' if st.get('tab_visible') else 'Tidak (bawa ke depan)'}")
        print(f"Plan: {st.get('plan')}")
        if st.get("error"):
            print(f"Pesan: {st.get('error')}")
        return 0

    try:
        print(f"Memulai render video Google Flow untuk produk #{args.id}...")
        res = services.render_flow(
            product_id=args.id,
            version=args.version,
            model=args.model,
        )
        print("✓ Render Google Flow Selesai!")
        print(f"  Jumlah scene: {res.get('scene_count')}")
        print(f"  Video final: {res.get('final_video')}")
        return 0
    except Exception as e:
        print(f"Gagal render video Flow: {e}", file=sys.stderr)
        return 2


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        port = args.port or config.WEB_PORT
        print(f"Menjalankan web UI di http://127.0.0.1:{port}")
        # Default auto reload on code change
        uvicorn.run("web.app:app", host="127.0.0.1", port=port, reload=True, log_level="info")
        return 0
    except ImportError:
        print("Modul web belum tersedia (Milestone 4).", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Bot Affiliate: Shopee to Faceless TikTok Video Prompts")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    # init
    p_init = subparsers.add_parser("init", help="Inisialisasi database dan folder data")
    p_init.set_defaults(func=cmd_init)

    # add-manual
    p_manual = subparsers.add_parser("add-manual", help="Tambah produk manual tanpa scraping")
    p_manual.add_argument("--name", required=True, help="Nama produk")
    p_manual.add_argument("--price", type=int, help="Harga dalam rupiah")
    p_manual.add_argument("--price-before", type=int, help="Harga sebelum diskon")
    p_manual.add_argument("--sold", type=int, help="Jumlah terjual")
    p_manual.add_argument("--rating", type=float, help="Nilai rating (contoh: 4.8)")
    p_manual.add_argument("--rating-count", type=int, help="Jumlah ulasan rating")
    p_manual.add_argument("--desc", help="Deskripsi produk")
    p_manual.add_argument("--shop-name", help="Nama toko")
    p_manual.add_argument("--url", help="URL asli produk")
    p_manual.add_argument("--images", help="Daftar path gambar dipisah koma (a.jpg,b.jpg)")
    p_manual.set_defaults(func=cmd_add_manual)

    # list
    p_list = subparsers.add_parser("list", help="Daftar produk")
    p_list.add_argument("--status", help="Filter berdasarkan status (new|prompted|video_done|posted)")
    p_list.add_argument("-q", help="Pencarian nama produk atau toko")
    p_list.set_defaults(func=cmd_list)

    # show
    p_show = subparsers.add_parser("show", help="Tampilkan detail produk dan prompt")
    p_show.add_argument("id", type=int, help="ID produk")
    p_show.add_argument("--version", type=int, help="Nomor versi prompt tertentu")
    p_show.set_defaults(func=cmd_show)

    # export
    p_export = subparsers.add_parser("export", help="Ekspor prompt ke file JSON")
    p_export.add_argument("id", type=int, nargs="?", help="ID produk")
    p_export.add_argument("--version", type=int, help="Versi prompt tertentu")
    p_export.add_argument("--all", action="store_true", help="Ekspor semua prompt terbaru")
    p_export.set_defaults(func=cmd_export)

    # status
    p_status = subparsers.add_parser("status", help="Ubah status produk")
    p_status.add_argument("id", type=int, help="ID produk")
    p_status.add_argument("status", help="Status baru (new|prompted|video_done|posted)")
    p_status.set_defaults(func=cmd_status)

    # set-affiliate
    p_aff = subparsers.add_parser("set-affiliate", help="Set link affiliate produk")
    p_aff.add_argument("id", type=int, help="ID produk")
    p_aff.add_argument("url", help="URL affiliate")
    p_aff.set_defaults(func=cmd_set_affiliate)

    # scrape
    p_scrape = subparsers.add_parser("scrape", help="Scrape satu atau banyak URL Shopee")
    p_scrape.add_argument("urls", nargs="*", help="URL produk Shopee")
    p_scrape.add_argument("--file", help="File teks berisi daftar URL (satu per baris)")
    p_scrape.add_argument("--headed", action="store_true", help="Tampilkan jendela browser")
    p_scrape.add_argument("--refresh", action="store_true", help="Timpa produk jika sudah ada")
    p_scrape.set_defaults(func=cmd_scrape)

    # generate
    p_gen = subparsers.add_parser("generate", help="Generate prompt video dengan AI")
    p_gen.add_argument("id", type=int, nargs="?", help="ID produk")
    p_gen.add_argument("--style", default="santai", help="Gaya narasi (santai|informatif|storytelling|hard_selling)")
    p_gen.add_argument("--duration", type=int, default=24, help="Target total durasi dalam detik")
    p_gen.add_argument("--vision", action="store_true", help="Analisis foto produk dengan Vision sebelum menyusun prompt")
    p_gen.add_argument(
        "--voiceover",
        action="store_true",
        default=False,
        help="Sertakan voiceover Bahasa Indonesia (default: tanpa voiceover / musik marketing profesional)",
    )
    p_gen.add_argument("--all-new", action="store_true", help="Generate semua produk berstatus 'new'")
    p_gen.set_defaults(func=cmd_generate)

    # serve
    p_serve = subparsers.add_parser("serve", help="Jalankan Web UI lokal")
    p_serve.add_argument("--port", type=int, help="Port web server (default 8000)")
    p_serve.add_argument("--reload", action="store_true", help="Auto reload on code change")
    p_serve.set_defaults(func=cmd_serve)

    # tiktok-login
    p_tt_login = subparsers.add_parser(
        "tiktok-login", help="Login ke akun TikTok Affiliate Center (menyimpan sesi browser)"
    )
    p_tt_login.set_defaults(func=cmd_tiktok_login)

    # tiktok-sync
    p_tt_sync = subparsers.add_parser(
        "tiktok-sync", help="Tarik katalog produk trending dari TikTok Affiliate Center"
    )
    p_tt_sync.add_argument("--category", default="all", help="Kategori produk (default: all)")
    p_tt_sync.add_argument("--pages", type=int, default=1, help="Jumlah halaman yang ditarik")
    p_tt_sync.set_defaults(func=cmd_tiktok_sync)

    # tiktok-schedule
    p_tt_sched = subparsers.add_parser(
        "tiktok-schedule", help="Buat batch jadwal post TikTok Studio untuk satu produk"
    )
    p_tt_sched.add_argument("id", type=int, help="ID produk")
    p_tt_sched.add_argument("--slots", type=int, default=3, help="Jumlah slot (default: 3)")
    p_tt_sched.add_argument("--start", help="Waktu mulai slot 1 (YYYY-MM-DD HH:MM), default +1 jam")
    p_tt_sched.add_argument("--interval", type=float, default=4.0, help="Jarak antar slot (jam, default 4)")
    p_tt_sched.add_argument(
        "--mode", default="schedule", choices=["schedule", "draft", "post"], help="Mode submit TikTok"
    )
    p_tt_sched.set_defaults(func=cmd_tiktok_schedule)

    # tiktok-post
    p_tt_post = subparsers.add_parser("tiktok-post", help="Eksekusi upload satu jadwal post TikTok")
    p_tt_post.add_argument("post_id", type=int, help="ID scheduled_posts")
    p_tt_post.set_defaults(func=cmd_tiktok_post)

    # set-tiktok
    p_set_tt = subparsers.add_parser("set-tiktok", help="Set TikTok Product ID & judul link untuk produk")
    p_set_tt.add_argument("id", type=int, help="ID produk")
    p_set_tt.add_argument("--product-id", required=True, help="TikTok Product ID (dari Showcase products)")
    p_set_tt.add_argument("--link-title", help="Judul link keranjang kuning (maks 30 karakter)")
    p_set_tt.set_defaults(func=cmd_set_tiktok)

    # kalodata-rank
    p_kalo_rank = subparsers.add_parser(
        "kalodata-rank", help="Lihat ranking produk trending real-time dari KaloData Open API"
    )
    p_kalo_rank.add_argument("--region", default="ID", help="Kode negara (ID, US, MY, TH, VN, dll)")
    p_kalo_range = p_kalo_rank.add_argument(
        "--range", default="last7Day", choices=["last7Day", "last30Day"], help="Rentang waktu"
    )
    p_kalo_rank.add_argument("-q", help="Pencarian kata kunci")
    p_kalo_rank.add_argument("--limit", type=int, default=10, help="Jumlah produk (default: 10)")
    p_kalo_rank.set_defaults(func=cmd_kalodata_rank)

    # kalodata-import
    p_kalo_import = subparsers.add_parser(
        "kalodata-import", help="Impor produk TikTok langsung dari KaloData beserta foto HD & review insights"
    )
    p_kalo_import.add_argument("product_id", help="Product ID TikTok dari KaloData")
    p_kalo_import.add_argument("--region", default="ID", help="Kode negara produk (default: ID)")
    p_kalo_import.set_defaults(func=cmd_kalodata_import)

    # flow
    p_flow = subparsers.add_parser(
        "flow", help="Render otomatis scene video ke Google Flow (Veo/Omni Flash) via Flow Connector"
    )
    p_flow.add_argument("id", type=int, nargs="?", help="ID produk")
    p_flow.add_argument("--version", type=int, help="Versi prompt (default: versi terbaru)")
    p_flow.add_argument(
        "--model",
        default="omni-flash",
        choices=["omni-flash", "veo-3.1-lite", "veo-3.1-fast"],
        help="Model video Google Flow (default: omni-flash)",
    )
    p_flow.add_argument("--status", action="store_true", help="Cek status koneksi Google Flow")
    p_flow.set_defaults(func=cmd_flow)

    return parser


def main() -> None:
    config.setup_logging()
    parser = build_parser()
    args = parser.parse_args()
    code = args.func(args)
    sys.exit(code)


if __name__ == "__main__":
    main()
