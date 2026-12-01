from __future__ import annotations

import psycopg
import pytest
from db import init_db, get_connection, reset_interrupted_jobs


@pytest.fixture
def test_db():
    conn = get_connection()
    init_db(conn)
    yield conn
    conn.rollback()
    conn.close()


def test_schema_creation(test_db):
    tables = [
        row["table_name"]
        for row in test_db.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
    ]
    assert "products" in tables
    assert "images" in tables
    assert "video_prompts" in tables
    assert "checklist" in tables
    assert "jobs" in tables
    assert "scheduled_posts" in tables


def test_unique_shop_and_item_id(test_db):
    test_db.execute(
        """
        INSERT INTO products (source, shop_id, item_id, name, scraped_at)
        VALUES ('shopee', '123', '456', 'Product A', now())
        """
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        test_db.execute("SAVEPOINT dup")
        test_db.execute(
            """
            INSERT INTO products (source, shop_id, item_id, name, scraped_at)
            VALUES ('shopee', '123', '456', 'Product B', now())
            """
        )
    test_db.execute("ROLLBACK TO SAVEPOINT dup")


def test_manual_products_no_conflict_on_null_shop_item(test_db):
    test_db.execute(
        """
        INSERT INTO products (source, shop_id, item_id, name, scraped_at)
        VALUES ('manual', NULL, NULL, 'Manual 1', now())
        """
    )
    test_db.execute(
        """
        INSERT INTO products (source, shop_id, item_id, name, scraped_at)
        VALUES ('manual', NULL, NULL, 'Manual 2', now())
        """
    )
    count = test_db.execute("SELECT count(*) as c FROM products WHERE source='manual'").fetchone()["c"]
    assert count == 2


def test_video_prompts_versioning_and_cascade_delete(test_db):
    cursor = test_db.execute(
        """
        INSERT INTO products (source, name, scraped_at)
        VALUES ('manual', 'Test Product', now())
        """
    )
    prod_id = cursor.lastrowid

    test_db.execute(
        """
        INSERT INTO video_prompts (product_id, version, plan_json, created_at)
        VALUES (?, 1, '{"version": 1}', now())
        """,
        (prod_id,),
    )
    test_db.execute(
        """
        INSERT INTO video_prompts (product_id, version, plan_json, created_at)
        VALUES (?, 2, '{"version": 2}', now())
        """,
        (prod_id,),
    )

    with pytest.raises(psycopg.errors.UniqueViolation):
        test_db.execute("SAVEPOINT dup")
        test_db.execute(
            """
            INSERT INTO video_prompts (product_id, version, plan_json, created_at)
            VALUES (?, 1, '{"duplicate": 1}', now())
            """,
            (prod_id,),
        )
    test_db.execute("ROLLBACK TO SAVEPOINT dup")

    prompts = test_db.execute(
        "SELECT version FROM video_prompts WHERE product_id=? ORDER BY version",
        (prod_id,),
    ).fetchall()
    assert [p["version"] for p in prompts] == [1, 2]

    # Test foreign key cascade delete
    test_db.execute("DELETE FROM products WHERE id=?", (prod_id,))
    remaining = test_db.execute(
        "SELECT count(*) as c FROM video_prompts WHERE product_id=?", (prod_id,)
    ).fetchone()["c"]
    assert remaining == 0


def test_reset_interrupted_jobs(test_db):
    test_db.execute(
        "INSERT INTO jobs (kind, status, created_at) VALUES ('scrape', 'running', now())"
    )
    test_db.execute(
        "INSERT INTO jobs (kind, status, created_at) VALUES ('generate', 'queued', now())"
    )
    reset_count = reset_interrupted_jobs(test_db)
    assert reset_count == 1
    job = test_db.execute("SELECT * FROM jobs WHERE kind='scrape'").fetchone()
    assert job["status"] == "failed"
    assert "dihentikan saat server mati" in job["message"]


def test_migrate_fresh_recreates_empty_tables():
    import db
    import migrate_fresh

    with db.db_session() as conn:
        conn.execute(
            "INSERT INTO products (source, name, scraped_at) VALUES ('manual', 'Produk Lama', '2026-12-01')"
        )
        assert conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"] == 1

    migrate_fresh.migrate_fresh(with_files=False)
    with db.db_session() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM products").fetchone()["c"] == 0
