from __future__ import annotations

import argparse
import shutil
import sys

import config
import db


def migrate_fresh(with_files: bool = False) -> None:
    """Hapus seluruh tabel PostgreSQL lalu bangun ulang skema dari awal."""
    with db.db_session() as conn:
        for table in db.ALL_TABLES:
            conn.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
    db.init_db()

    if with_files:
        for folder in (config.IMAGES_DIR, config.VIDEOS_DIR, config.EXPORTS_DIR):
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True, exist_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reset & migrate fresh semua tabel PostgreSQL dari awal."
    )
    parser.add_argument(
        "--yes",
        "-y",
        action="store_true",
        help="Lewati konfirmasi interaktif.",
    )
    parser.add_argument(
        "--with-files",
        action="store_true",
        help="Sekalian hapus file gambar, video, dan export di folder data/.",
    )
    args = parser.parse_args()

    if not args.yes:
        target = config.DATABASE_URL.split("@")[-1]
        try:
            ans = input(
                f"PERINGATAN: Semua data di DB ({target}) akan DIHAPUS permanen! Lanjut? [y/N]: "
            ).strip().lower()
        except EOFError:
            print("Tidak ada input interaktif. Jalankan dengan flag --yes untuk konfirmasi.")
            return 1
        if ans not in ("y", "yes"):
            print("Dibatalkan.")
            return 1

    migrate_fresh(with_files=args.with_files)
    print("Migrate fresh selesai. Semua tabel berhasil dibuat ulang.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
