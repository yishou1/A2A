from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AsyncTaskStore:
    """Small durable task store used by the A2A async receipt path."""

    def __init__(self, database_path: str | Path, namespace: str):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.namespace = namespace
        self._lock = threading.RLock()
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(str(self.database_path), timeout=10)
        try:
            connection.execute("PRAGMA busy_timeout=10000")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS a2a_async_tasks (
                    namespace TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    work_item TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    response_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    completed_at TEXT,
                    PRIMARY KEY(namespace, task_id),
                    UNIQUE(namespace, work_item)
                )
                """
            )

    @staticmethod
    def _decode(row) -> dict | None:
        if row is None:
            return None
        return {
            "task_id": row[0],
            "work_item": row[1],
            "payload": json.loads(row[2]),
            "status": row[3],
            "response": json.loads(row[4]) if row[4] else None,
            "created_at": row[5],
            "updated_at": row[6],
            "started_at": row[7],
            "completed_at": row[8],
        }

    def _select(self, connection, *, task_id: str | None = None, work_item: str | None = None):
        if task_id is not None:
            return connection.execute(
                """
                SELECT task_id, work_item, payload_json, status, response_json,
                       created_at, updated_at, started_at, completed_at
                FROM a2a_async_tasks WHERE namespace=? AND task_id=?
                """,
                (self.namespace, task_id),
            ).fetchone()
        return connection.execute(
            """
            SELECT task_id, work_item, payload_json, status, response_json,
                   created_at, updated_at, started_at, completed_at
            FROM a2a_async_tasks WHERE namespace=? AND work_item=?
            """,
            (self.namespace, work_item),
        ).fetchone()

    def create_or_get(self, work_item: str, payload: dict) -> tuple[dict, bool]:
        now = utc_now_iso()
        with self._lock, self._connect() as connection:
            existing = self._select(connection, work_item=work_item)
            if existing is not None:
                return self._decode(existing), False
            task_id = f"task-{uuid.uuid4().hex}"
            connection.execute(
                """
                INSERT INTO a2a_async_tasks(
                    namespace, task_id, work_item, payload_json, status,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'submitted', ?, ?)
                """,
                (
                    self.namespace,
                    task_id,
                    work_item,
                    json.dumps(deepcopy(payload), ensure_ascii=False, separators=(",", ":")),
                    now,
                    now,
                ),
            )
            return self._decode(self._select(connection, task_id=task_id)), True

    def get(self, task_id: str) -> dict | None:
        with self._lock, self._connect() as connection:
            return self._decode(self._select(connection, task_id=task_id))

    def get_by_work_item(self, work_item: str) -> dict | None:
        with self._lock, self._connect() as connection:
            return self._decode(self._select(connection, work_item=work_item))

    def pending(self, limit: int = 64) -> list[dict]:
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                """
                SELECT task_id, work_item, payload_json, status, response_json,
                       created_at, updated_at, started_at, completed_at
                FROM a2a_async_tasks
                WHERE namespace=? AND status IN ('submitted', 'working')
                ORDER BY created_at ASC LIMIT ?
                """,
                (self.namespace, max(1, int(limit))),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def mark_working(self, task_id: str) -> dict | None:
        now = utc_now_iso()
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE a2a_async_tasks
                SET status='working', started_at=coalesce(started_at, ?), updated_at=?
                WHERE namespace=? AND task_id=?
                """,
                (now, now, self.namespace, task_id),
            )
            return self._decode(self._select(connection, task_id=task_id))

    def finish(self, task_id: str, status: str, response: dict) -> dict | None:
        now = utc_now_iso()
        with self._lock, self._connect() as connection:
            connection.execute(
                """
                UPDATE a2a_async_tasks
                SET status=?, response_json=?, updated_at=?, completed_at=?
                WHERE namespace=? AND task_id=?
                """,
                (
                    status,
                    json.dumps(deepcopy(response), ensure_ascii=False, separators=(",", ":")),
                    now,
                    now,
                    self.namespace,
                    task_id,
                ),
            )
            return self._decode(self._select(connection, task_id=task_id))
