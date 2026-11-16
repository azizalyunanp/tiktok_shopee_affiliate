from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import config
from db import db_session

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=1)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _run_job(job_id: int, fn: Callable[..., Any], payload: dict[str, Any], db_path: Path | str | None = None) -> None:
    now_run = _now_iso()
    with db_session(db_path) as conn:
        conn.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ?",
            (job_id,),
        )

    try:
        # Strip internal keys before passing to fn
        exec_payload = {k: v for k, v in payload.items() if k not in ("kind",)}
        result = fn(**exec_payload)
        now_done = _now_iso()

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
                WHERE id = ?
                """,
                (prod_id, f"Selesai: {result}", now_done, job_id),
            )
    except Exception as e:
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
                WHERE id = ?
                """,
                (clean_msg, now_fail, job_id),
            )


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

    _executor.submit(_run_job, job_id, fn, payload_copy, db_path)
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
