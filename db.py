from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Generator
from contextlib import contextmanager
import config

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS products (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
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
  status        TEXT NOT NULL DEFAULT 'new',
  scraped_at    TEXT NOT NULL,
  UNIQUE (shop_id, item_id)
);

CREATE TABLE IF NOT EXISTS images (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  position    INTEGER NOT NULL,
  remote_url  TEXT,
  local_path  TEXT,
  UNIQUE (product_id, position)
);

CREATE TABLE IF NOT EXISTS video_prompts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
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
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,
  product_id  INTEGER,
  payload     TEXT,
  status      TEXT NOT NULL DEFAULT 'queued',
  message     TEXT,
  created_at  TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE IF NOT EXISTS kalodata_cache (
  cache_key   TEXT PRIMARY KEY,
  response_json TEXT NOT NULL,
  created_at  INTEGER NOT NULL
);
"""


def get_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = db_path if db_path is not None else config.DB_PATH
    conn = sqlite3.connect(path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


@contextmanager
def db_session(db_target: Path | str | sqlite3.Connection | None = None) -> Generator[sqlite3.Connection, None, None]:
    if isinstance(db_target, sqlite3.Connection):
        try:
            yield db_target
            db_target.commit()
        except Exception:
            db_target.rollback()
            raise
    else:
        conn = get_connection(db_target)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db(db_target: Path | str | sqlite3.Connection | None = None) -> None:
    if isinstance(db_target, sqlite3.Connection):
        db_target.executescript(SCHEMA_SQL)
        return

    path = db_target if db_target is not None else config.DB_PATH
    if isinstance(path, (str, Path)) and str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        config.IMAGES_DIR.mkdir(parents=True, exist_ok=True)
        config.EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        config.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        config.BROWSER_PROFILE_DIR.mkdir(parents=True, exist_ok=True)

    with db_session(path) as conn:
        conn.executescript(SCHEMA_SQL)


def reset_interrupted_jobs(db_target: Path | str | sqlite3.Connection | None = None) -> int:
    with db_session(db_target) as conn:
        cursor = conn.execute(
            """
            UPDATE jobs
            SET status = 'failed',
                message = 'dihentikan saat server mati',
                finished_at = datetime('now')
            WHERE status = 'running'
            """
        )
        return cursor.rowcount
