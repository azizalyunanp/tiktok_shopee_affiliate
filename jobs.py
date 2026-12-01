from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import config
from db import db_session

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=1)
_lock = threading.Lock()
_futures: dict[int, Future[Any]] = {}
_cancelled: set[int] = set()


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_job(job_id: int, fn: Callable[..., Any], payload: dict[str, Any], db_path: Path | str | None = None) -> None:
    with _lock:
        if job_id in _cancelled:
            return

    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ? AND status = 'queued'",
            (job_id,),
        )

    try:
        # Strip internal keys before passing to fn
        exec_payload = {k: v for k, v in payload.items() if k not in ("kind",)}
        result = fn(**exec_payload)
        now_done = _now_iso()

        with _lock:
            if job_id in _cancelled:
                return

        with db_session(db_path) as conn:
            # Result could be product_id or version
            prod_id = payload.get("product_id")
            if isinstance(result, int) and payload.get("kind") == "scrape":
                prod_id = result

            conn.execute(
                """
                UPDATE jobs
                SET status = 'done',
                    product_id = COALESCE(?, product_id),
                    message = ?,
                    finished_at = ?
                WHERE id = ? AND status != 'stopped'
                """,
                (prod_id, f"Selesai: {result}", now_done, job_id),
            )
    except Exception as e:
        with _lock:
            if job_id in _cancelled:
                return
        logger.exception("Job #%d gagal: %s", job_id, e)
        now_fail = _now_iso()
        clean_msg = str(e).strip() or "Terjadi kesalahan internal."
        with db_session(db_path) as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    message = ?,
                    finished_at = ?
                WHERE id = ? AND status != 'stopped'
                """,
                (clean_msg, now_fail, job_id),
            )
    finally:
        with _lock:
            _futures.pop(job_id, None)


def submit(
    kind: str,
    fn: Callable[..., Any],
    payload: dict[str, Any],
    db_path: Path | str | None = None,
) -> int:
    created_at = _now_iso()
    payload_copy = dict(payload)
    payload_copy["kind"] = kind

    with db_session(db_path) as conn:
        cursor = conn.execute(
            """
            INSERT INTO jobs (kind, product_id, payload, status, created_at)
            VALUES (?, ?, ?, 'queued', ?)
            """,
            (kind, payload.get("product_id"), json.dumps(payload, ensure_ascii=False), created_at),
        )
        job_id = int(cursor.lastrowid)

    fut = _executor.submit(_run_job, job_id, fn, payload_copy, db_path)
    with _lock:
        _futures[job_id] = fut
    return job_id


def get(job_id: int, db_path: Path | str | None = None) -> dict[str, Any] | None:
    with db_session(db_path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        res = dict(row)
        if res.get("payload"):
            try:
                res["payload_data"] = json.loads(res["payload"])
            except Exception:
                res["payload_data"] = {}
        return res


def list_jobs(
    status: str | None = None,
    limit: int = 100,
    db_path: Path | str | None = None,
) -> list[dict[str, Any]]:
    query = """
        SELECT j.*, p.name AS product_name
        FROM jobs j
        LEFT JOIN products p ON p.id = j.product_id
        WHERE 1=1
    """
    params: list[Any] = []
    if status:
        query += " AND j.status = ?"
        params.append(status)
    query += " ORDER BY j.id DESC LIMIT ?"
    params.append(limit)

    with db_session(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def stop_job(job_id: int, db_path: Path | str | None = None) -> bool:
    with _lock:
        _cancelled.add(job_id)
        fut = _futures.get(job_id)
        if fut is not None:
            fut.cancel()

    now_stop = _now_iso()
    with db_session(db_path) as conn:
        cur = conn.execute(
            """
            UPDATE jobs
            SET status = 'stopped',
                message = 'Dihentikan oleh pengguna.',
                finished_at = ?
            WHERE id = ? AND status IN ('queued', 'running')
            """,
            (now_stop, job_id),
        )
        return cur.rowcount > 0


def stop_all_active(db_path: Path | str | None = None) -> int:
    with db_session(db_path) as conn:
        rows = conn.execute(
            "SELECT id FROM jobs WHERE status IN ('queued', 'running')"
        ).fetchall()
    count = 0
    for r in rows:
        if stop_job(int(r["id"]), db_path=db_path):
            count += 1
    return count


def delete_job(job_id: int, db_path: Path | str | None = None) -> bool:
    stop_job(job_id, db_path=db_path)
    with db_session(db_path) as conn:
        cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        return cur.rowcount > 0
