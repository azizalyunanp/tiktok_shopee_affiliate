from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Generator

import psycopg
from psycopg.rows import dict_row

import config

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
  id            SERIAL PRIMARY KEY,
  source        TEXT NOT NULL,
  shop_id       TEXT,
  item_id       TEXT,
  url           TEXT,
  name          TEXT NOT NULL,
  price         INTEGER,
  price_before  INTEGER,
  sold          INTEGER,
  rating        REAL,
  rating_count  INTEGER,
  description   TEXT,
  shop_name     TEXT,
  affiliate_url TEXT,
  tiktok_product_id TEXT,
  tiktok_link_title TEXT,
  status        TEXT NOT NULL DEFAULT 'new',
  scraped_at    TEXT NOT NULL,
  UNIQUE (shop_id, item_id)
);

CREATE TABLE IF NOT EXISTS images (
  id          SERIAL PRIMARY KEY,
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  position    INTEGER NOT NULL,
  remote_url  TEXT,
  local_path  TEXT,
  UNIQUE (product_id, position)
);

CREATE TABLE IF NOT EXISTS video_prompts (
  id          SERIAL PRIMARY KEY,
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  version     INTEGER NOT NULL,
  style       TEXT,
  duration    INTEGER,
  model       TEXT,
  plan_json   TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  UNIQUE (product_id, version)
);

CREATE TABLE IF NOT EXISTS checklist (
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  step        TEXT NOT NULL,
  done        INTEGER NOT NULL DEFAULT 0,
  updated_at  TEXT NOT NULL,
  PRIMARY KEY (product_id, step)
);

CREATE TABLE IF NOT EXISTS jobs (
  id          SERIAL PRIMARY KEY,
  kind        TEXT NOT NULL,
  product_id  INTEGER,
  payload     TEXT,
  status      TEXT NOT NULL DEFAULT 'queued',
  message     TEXT,
  created_at  TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS kalodata_cache (
  cache_key     TEXT PRIMARY KEY,
  response_json TEXT NOT NULL,
  created_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
  id            SERIAL PRIMARY KEY,
  product_id    INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  batch_id      TEXT NOT NULL,
  slot_no       INTEGER NOT NULL,
  scheduled_time TEXT NOT NULL,
  caption       TEXT NOT NULL,
  video_path    TEXT NOT NULL,
  tiktok_product_id TEXT,
  tiktok_link_title TEXT,
  post_mode     TEXT NOT NULL DEFAULT 'schedule',
  status        TEXT NOT NULL DEFAULT 'pending',
  result_message TEXT,
  tiktok_video_id TEXT,
  ai_label_applied BOOLEAN,
  retry_count   INTEGER NOT NULL DEFAULT 0,
  posted_at     TEXT,
  created_at    TEXT NOT NULL,
  executed_at   TEXT
);

ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS tiktok_video_id TEXT;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS ai_label_applied BOOLEAN;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE scheduled_posts ADD COLUMN IF NOT EXISTS posted_at TEXT;

CREATE TABLE IF NOT EXISTS post_metrics (
  id          SERIAL PRIMARY KEY,
  post_id     INTEGER NOT NULL REFERENCES scheduled_posts(id) ON DELETE CASCADE,
  views       INTEGER NOT NULL DEFAULT 0,
  fetched_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_scheduled_posts_status ON scheduled_posts (status, scheduled_time);
CREATE INDEX IF NOT EXISTS idx_video_prompts_product ON video_prompts (product_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_post_metrics_post ON post_metrics (post_id, fetched_at DESC);
"""

ALL_TABLES = (
    "post_metrics",
    "scheduled_posts",
    "jobs",
    "kalodata_cache",
    "checklist",
    "video_prompts",
    "images",
    "products",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Cursor:
    """
    Pembungkus kursor psycopg supaya SQL gaya SQLite tetap jalan:
    placeholder `?` -> `%s`, dan `.lastrowid` diisi lewat `RETURNING id`.
    """

    def __init__(self, cur: psycopg.Cursor) -> None:
        self._cur = cur
        self.lastrowid: int | None = None

    def execute(self, sql: str, params: Any = None) -> "Cursor":
        query = sql.replace("?", "%s")
        upper = query.upper()
        needs_id = (
            upper.lstrip().startswith("INSERT")
            and "RETURNING" not in upper
            and "ON CONFLICT" not in upper
        )
        if needs_id:
            query = query.rstrip().rstrip(";") + " RETURNING id"
            self._cur.execute(query, params or ())
            row = self._cur.fetchone()
            self.lastrowid = int(row["id"]) if row else None
            return self
        self._cur.execute(query, params or ())
        return self

    def executemany(self, sql: str, seq: Any) -> "Cursor":
        self._cur.executemany(sql.replace("?", "%s"), seq)
        return self

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> Any:
        return self._cur.fetchall()

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class Connection:
    """Pembungkus koneksi psycopg yang mengembalikan `Cursor` di atas."""

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Any = None) -> Cursor:
        return Cursor(self._conn.cursor()).execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> Cursor:
        return Cursor(self._conn.cursor()).executemany(sql, seq)

    def cursor(self) -> Cursor:
        return Cursor(self._conn.cursor())

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Connection":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            if exc_type is None:
                self._conn.commit()
            else:
                self._conn.rollback()
        finally:
            self._conn.close()


def get_connection(db_target: Any = None) -> Connection:
    # ponytail: argumen db_target dipertahankan agar pemanggil lama tidak pecah; diabaikan.
    # Hapus saat semua pemanggil sudah bersih dari sisa era SQLite.
    return Connection(psycopg.connect(config.DATABASE_URL, row_factory=dict_row))


@contextmanager
def db_session(db_target: Any = None) -> Generator[Connection, None, None]:
    if isinstance(db_target, Connection):
        try:
            yield db_target
            db_target.commit()
        except Exception:
            db_target.rollback()
            raise
        return

    conn = get_connection(db_target)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_target: Any = None) -> None:
    for folder in (
        config.IMAGES_DIR,
        config.VIDEOS_DIR,
        config.EXPORTS_DIR,
        config.LOGS_DIR,
        config.BROWSER_PROFILE_DIR,
        config.TIKTOK_PROFILE_DIR,
    ):
        folder.mkdir(parents=True, exist_ok=True)

    if isinstance(db_target, Connection):
        db_target.execute(SCHEMA_SQL)
        _migrate_legacy_statuses(db_target)
        return

    with db_session() as conn:
        conn.execute(SCHEMA_SQL)
        _migrate_legacy_statuses(conn)


def _migrate_legacy_statuses(conn: Connection) -> None:
    """Migrasikan status lama (pending/posting/scheduled) ke skema status baru secara idempoten."""
    conn.execute(
        "UPDATE scheduled_posts SET status = 'uploaded_scheduled' "
        "WHERE status = 'scheduled' AND executed_at IS NOT NULL"
    )
    conn.execute("UPDATE scheduled_posts SET status = 'scheduled' WHERE status = 'pending'")
    conn.execute("UPDATE scheduled_posts SET status = 'uploading' WHERE status = 'posting'")


def truncate_all() -> None:
    """Kosongkan semua tabel (dipakai fixture tes). Tidak menyentuh folder data di disk."""
    with db_session() as conn:
        conn.execute(f"TRUNCATE TABLE {', '.join(ALL_TABLES)} RESTART IDENTITY CASCADE")


def reset_interrupted_jobs(db_target: Any = None) -> int:
    with db_session(db_target) as conn:
        cursor = conn.execute(
            """
            UPDATE jobs
            SET status = 'failed',
                message = 'dihentikan saat server mati',
                finished_at = ?
            WHERE status = 'running'
            """,
            (_now_iso(),),
        )
        return cursor.rowcount
