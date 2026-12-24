from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_TASK_KINDS = {
    "video_build",
    "ppt_ingest",
    "ai_narrate",
    "ai_highlight",
    "ai_polish",
    "ai_director",
}
VALID_TASK_STATUSES = {"queued", "running", "succeeded", "failed", "cancelled"}
RESTART_INTERRUPTED_ERROR = "服务重启导致上次任务中断，已完成部分可命中缓存续传"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'video_build',
    slug TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    progress_pct INTEGER NOT NULL DEFAULT 0,
    step INTEGER NOT NULL DEFAULT 0,
    total_steps INTEGER NOT NULL DEFAULT 1,
    step_label TEXT NOT NULL DEFAULT '',
    logs_json TEXT NOT NULL DEFAULT '[]',
    outputs_json TEXT NOT NULL DEFAULT '{}',
    qa_report_json TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_slug ON tasks(slug);
CREATE INDEX IF NOT EXISTS idx_tasks_kind ON tasks(kind);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""


def _clamp_pct(val: Any) -> int:
    try:
        num = int(round(float(val)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, num))


def _encode_json(val: Any, default_json: str) -> str:
    if isinstance(val, str):
        return val
    if val is None:
        return default_json
    return json.dumps(val, ensure_ascii=False)


def _decode_json(raw: Optional[str], default: Any) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except ValueError:
        return default


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "slug": row["slug"],
        "title": row["title"],
        "status": row["status"],
        "progress_pct": int(row["progress_pct"]),
        "step": int(row["step"]),
        "total_steps": int(row["total_steps"]),
        "step_label": row["step_label"],
        "logs": _decode_json(row["logs_json"], []),
        "outputs": _decode_json(row["outputs_json"], {}),
        "qa_report": _decode_json(row["qa_report_json"], None),
        "error": row["error"] or "",
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
        "finished_at": float(row["finished_at"]) if row["finished_at"] is not None else None,
        "cancel_requested": bool(row["cancel_requested"]),
    }


class TaskStore:
    """Thread-safe SQLite (WAL) unified task store with startup stale-task recovery."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.state_dir = self.root_dir / ".factory_state"
        self.db_path = self.state_dir / "tasks.db"
        self._lock = threading.RLock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.executescript(_SCHEMA_SQL)
                now = time.time()
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'failed',
                        step_label = '服务重启中断',
                        error = ?,
                        updated_at = ?,
                        finished_at = COALESCE(finished_at, ?)
                    WHERE status IN ('queued', 'running')
                    """,
                    (RESTART_INTERRUPTED_ERROR, now, now),
                )
                conn.commit()
            finally:
                conn.close()

    def upsert(self, task_dict: Dict[str, Any]) -> Dict[str, Any]:
        if not isinstance(task_dict, dict) or not str(task_dict.get("id") or "").strip():
            raise ValueError("task_dict 必须包含非空字段 'id'")

        now = time.time()
        task_id = str(task_dict["id"]).strip()
        kind = str(task_dict.get("kind") or "video_build").strip() or "video_build"
        slug = str(task_dict.get("slug") or "")
        title = str(task_dict.get("title") or "")
        status = str(task_dict.get("status") or "queued").strip()
        if status not in VALID_TASK_STATUSES:
            status = "queued"
        progress_pct = _clamp_pct(task_dict.get("progress_pct", 0))
        step = int(task_dict.get("step") or 0)
        total_steps = max(1, int(task_dict.get("total_steps") or 1))
        step_label = str(task_dict.get("step_label") or "")

        if "logs_json" in task_dict and "logs" not in task_dict:
            logs_json = _encode_json(task_dict.get("logs_json"), "[]")
        else:
            logs_json = _encode_json(task_dict.get("logs", []), "[]")

        if "outputs_json" in task_dict and "outputs" not in task_dict:
            outputs_json = _encode_json(task_dict.get("outputs_json"), "{}")
        else:
            outputs_json = _encode_json(task_dict.get("outputs", {}), "{}")

        if "qa_report_json" in task_dict and "qa_report" not in task_dict:
            qa_raw = task_dict.get("qa_report_json")
            qa_report_json = None if qa_raw is None else _encode_json(qa_raw, "null")
        else:
            qa_val = task_dict.get("qa_report")
            qa_report_json = None if qa_val is None else json.dumps(qa_val, ensure_ascii=False)

        error = str(task_dict.get("error") or "")
        created_at = float(task_dict.get("created_at") or now)
        updated_at = float(task_dict.get("updated_at") or now)
        finished_raw = task_dict.get("finished_at")
        finished_at = float(finished_raw) if finished_raw is not None else None
        cancel_requested = 1 if task_dict.get("cancel_requested") else 0

        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO tasks (
                        id, kind, slug, title, status, progress_pct,
                        step, total_steps, step_label,
                        logs_json, outputs_json, qa_report_json,
                        error, created_at, updated_at, finished_at, cancel_requested
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        kind = excluded.kind,
                        slug = excluded.slug,
                        title = excluded.title,
                        status = excluded.status,
                        progress_pct = excluded.progress_pct,
                        step = excluded.step,
                        total_steps = excluded.total_steps,
                        step_label = excluded.step_label,
                        logs_json = excluded.logs_json,
                        outputs_json = excluded.outputs_json,
                        qa_report_json = excluded.qa_report_json,
                        error = excluded.error,
                        updated_at = excluded.updated_at,
                        finished_at = excluded.finished_at,
                        cancel_requested = excluded.cancel_requested
                    """,
                    (
                        task_id,
                        kind,
                        slug,
                        title,
                        status,
                        progress_pct,
                        step,
                        total_steps,
                        step_label,
                        logs_json,
                        outputs_json,
                        qa_report_json,
                        error,
                        created_at,
                        updated_at,
                        finished_at,
                        cancel_requested,
                    ),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                return _row_to_dict(row)
            finally:
                conn.close()

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        tid = str(task_id or "").strip()
        if not tid:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone()
                return _row_to_dict(row) if row is not None else None
            finally:
                conn.close()

    def list_tasks(
        self,
        *,
        slug: str = "",
        kind: str = "",
        status: str = "",
        q: str = "",
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if slug:
            clauses.append("slug = ?")
            params.append(str(slug))
        if kind:
            clauses.append("kind = ?")
            params.append(str(kind))
        if status:
            clauses.append("status = ?")
            params.append(str(status))
        if q:
            like = f"%{str(q).strip()}%"
            clauses.append("(slug LIKE ? OR title LIKE ? OR step_label LIKE ?)")
            params.extend([like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(0, int(limit))
        sql = f"SELECT * FROM tasks {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        params.append(safe_limit)

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
                return [_row_to_dict(r) for r in rows]
            finally:
                conn.close()

    def stats(self) -> Dict[str, Any]:
        counts = {
            "total": 0,
            "queued": 0,
            "running": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
            "active": 0,
            "by_kind": {},
        }
        with self._lock:
            conn = self._connect()
            try:
                for row in conn.execute("SELECT status, COUNT(*) AS cnt FROM tasks GROUP BY status").fetchall():
                    st = str(row["status"])
                    cnt = int(row["cnt"])
                    counts["total"] += cnt
                    if st in counts:
                        counts[st] = cnt
                for row in conn.execute("SELECT kind, COUNT(*) AS cnt FROM tasks GROUP BY kind").fetchall():
                    counts["by_kind"][str(row["kind"])] = int(row["cnt"])
            finally:
                conn.close()
        counts["active"] = counts["queued"] + counts["running"]
        return counts
