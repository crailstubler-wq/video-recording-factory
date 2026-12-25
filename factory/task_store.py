from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Collection, Dict, List, Optional, Tuple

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

_SLIM_TASK_COLUMNS = (
    "id, kind, slug, title, status, progress_pct, "
    "step, total_steps, step_label, "
    "outputs_json, qa_report_json, "
    "error, created_at, updated_at, finished_at, cancel_requested, log_count"
)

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
    log_count INTEGER NOT NULL DEFAULT 0,
    outputs_json TEXT NOT NULL DEFAULT '{}',
    qa_report_json TEXT,
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_updated_at ON tasks(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_slug ON tasks(slug);
CREATE INDEX IF NOT EXISTS idx_tasks_slug_updated ON tasks(slug, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_tasks_kind ON tasks(kind);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);

CREATE TABLE IF NOT EXISTS project_summaries (
    slug TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    project_type TEXT NOT NULL DEFAULT 'ppt',
    skill_id TEXT NOT NULL DEFAULT '',
    has_script INTEGER NOT NULL DEFAULT 0,
    has_video INTEGER NOT NULL DEFAULT 0,
    qa_passed INTEGER,
    updated_at REAL NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_project_summaries_updated_at ON project_summaries(updated_at DESC);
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


def _count_logs_json(raw: Optional[str]) -> int:
    parsed = _decode_json(raw, [])
    return len(parsed) if isinstance(parsed, list) else 0


def _row_to_dict(row: sqlite3.Row, *, include_logs: bool = True) -> Dict[str, Any]:
    row_keys = row.keys()
    if include_logs and "logs_json" in row_keys:
        logs = _decode_json(row["logs_json"], [])
        if not isinstance(logs, list):
            logs = []
        log_count = len(logs)
    else:
        logs = []
        log_count = int(row["log_count"]) if "log_count" in row_keys and row["log_count"] is not None else 0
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
        "logs": logs,
        "log_count": log_count,
        "outputs": _decode_json(row["outputs_json"], {}),
        "qa_report": _decode_json(row["qa_report_json"], None),
        "error": row["error"] or "",
        "created_at": float(row["created_at"]),
        "updated_at": float(row["updated_at"]),
        "finished_at": float(row["finished_at"]) if row["finished_at"] is not None else None,
        "cancel_requested": bool(row["cancel_requested"]),
    }


def _build_task_where(
    *,
    slug: str = "",
    kind: str = "",
    status: str = "",
    q: str = "",
    matching_slugs: Optional[Collection[str]] = None,
    allowed_slugs: Optional[Collection[str]] = None,
    include_system: bool = True,
) -> Tuple[str, List[Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if allowed_slugs is not None:
        valid_allowed = list(dict.fromkeys(str(s).strip() for s in allowed_slugs if str(s or "").strip()))
        allowed_parts: List[str] = []
        if include_system:
            allowed_parts.append("TRIM(slug) = ''")
        if valid_allowed:
            if len(valid_allowed) <= 500:
                placeholders = ", ".join("?" for _ in valid_allowed)
                allowed_parts.append(f"slug IN ({placeholders})")
                params.extend(valid_allowed)
            else:
                allowed_parts.append("slug IN (SELECT value FROM json_each(?))")
                params.append(json.dumps(valid_allowed, ensure_ascii=False))
        if allowed_parts:
            clauses.append(f"({' OR '.join(allowed_parts)})")
        else:
            clauses.append("1 = 0")
    if slug:
        slug_str = str(slug).strip()
        if slug_str == "_system":
            clauses.append("TRIM(slug) = ''")
        else:
            clauses.append("slug = ?")
            params.append(slug_str)
    if kind:
        clauses.append("kind = ?")
        params.append(str(kind))
    if status:
        clauses.append("status = ?")
        params.append(str(status))
    q_clean = str(q or "").strip()
    if q_clean:
        like = f"%{q_clean}%"
        search_parts = ["slug LIKE ?", "title LIKE ?", "step_label LIKE ?"]
        params.extend([like, like, like])
        extra_slugs = [str(s).strip() for s in (matching_slugs or ()) if str(s or "").strip()]
        if extra_slugs:
            # Deduplicate while preserving deterministic order; keep well below SQLite variable limit
            deduped = list(dict.fromkeys(extra_slugs))
            if len(deduped) <= 500:
                placeholders = ", ".join("?" for _ in deduped)
                search_parts.append(f"slug IN ({placeholders})")
                params.extend(deduped)
            else:
                search_parts.append("slug IN (SELECT value FROM json_each(?))")
                params.append(json.dumps(deduped, ensure_ascii=False))
        clauses.append(f"({' OR '.join(search_parts)})")
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    return where_sql, params


class TaskStore:
    """Thread-safe SQLite (WAL) unified task store and project summary cache."""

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
                # Safe ALTER TABLE migration + one-time backfill for pre-existing DBs without log_count
                cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
                if "log_count" not in cols:
                    conn.execute("ALTER TABLE tasks ADD COLUMN log_count INTEGER NOT NULL DEFAULT 0;")
                    rows = conn.execute("SELECT id, logs_json FROM tasks").fetchall()
                    updates = [(_count_logs_json(r["logs_json"]), r["id"]) for r in rows]
                    if updates:
                        conn.executemany("UPDATE tasks SET log_count = ? WHERE id = ?", updates)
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
            log_count = _count_logs_json(logs_json)
        else:
            raw_logs = task_dict.get("logs", [])
            if isinstance(raw_logs, (list, tuple)):
                logs_json = json.dumps(list(raw_logs), ensure_ascii=False)
                log_count = len(raw_logs)
            else:
                logs_json = _encode_json(raw_logs, "[]")
                log_count = _count_logs_json(logs_json)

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
                        logs_json, log_count, outputs_json, qa_report_json,
                        error, created_at, updated_at, finished_at, cancel_requested
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                        log_count = excluded.log_count,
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
                        log_count,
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
                return _row_to_dict(row, include_logs=True)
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
                return _row_to_dict(row, include_logs=True) if row is not None else None
            finally:
                conn.close()

    def delete_tasks_by_slug(self, slug: str) -> int:
        s = str(slug or "").strip()
        if not s:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM tasks WHERE slug = ?", (s,))
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                conn.close()

    def list_tasks(
        self,
        *,
        slug: str = "",
        kind: str = "",
        status: str = "",
        q: str = "",
        matching_slugs: Optional[Collection[str]] = None,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
        limit: int = 100,
        offset: int = 0,
        include_logs: bool = True,
    ) -> List[Dict[str, Any]]:
        where_sql, params = _build_task_where(
            slug=slug,
            kind=kind,
            status=status,
            q=q,
            matching_slugs=matching_slugs,
            allowed_slugs=allowed_slugs,
            include_system=include_system,
        )
        safe_limit = max(0, int(limit))
        safe_offset = max(0, int(offset))
        cols_sql = "*" if include_logs else _SLIM_TASK_COLUMNS
        sql = f"SELECT {cols_sql} FROM tasks {where_sql} ORDER BY created_at DESC, rowid DESC LIMIT ? OFFSET ?"
        params.extend([safe_limit, safe_offset])

        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
                return [_row_to_dict(r, include_logs=include_logs) for r in rows]
            finally:
                conn.close()

    def list_project_groups(
        self,
        *,
        slug: str = "",
        kind: str = "",
        status: str = "",
        q: str = "",
        matching_slugs: Optional[Collection[str]] = None,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
        limit_groups: int = 50,
        offset_groups: int = 0,
        per_group_limit: int = 50,
        include_logs: bool = False,
    ) -> Dict[str, Any]:
        safe_limit_groups = max(1, int(limit_groups))
        safe_offset_groups = max(0, int(offset_groups))
        safe_per_group = max(0, int(per_group_limit))
        where_sql, params = _build_task_where(
            slug=slug,
            kind=kind,
            status=status,
            q=q,
            matching_slugs=matching_slugs,
            allowed_slugs=allowed_slugs,
            include_system=include_system,
        )
        group_expr = "CASE WHEN TRIM(slug) = '' THEN '_system' ELSE TRIM(slug) END"
        ts_expr = "CASE WHEN updated_at >= created_at THEN updated_at ELSE created_at END"

        with self._lock:
            conn = self._connect()
            try:
                totals_row = conn.execute(
                    f"""
                    SELECT
                        COUNT(DISTINCT {group_expr}) AS total_groups,
                        COUNT(*) AS total_matching_tasks
                    FROM tasks
                    {where_sql}
                    """,
                    params,
                ).fetchone()
                total_groups = int(totals_row["total_groups"] or 0) if totals_row else 0
                total_matching_tasks = int(totals_row["total_matching_tasks"] or 0) if totals_row else 0

                if total_groups == 0:
                    return {
                        "groups": [],
                        "total_groups": 0,
                        "total_matching_tasks": 0,
                        "limit_groups": safe_limit_groups,
                        "offset_groups": safe_offset_groups,
                        "per_group_limit": safe_per_group,
                    }

                grp_rows = conn.execute(
                    f"""
                    SELECT
                        {group_expr} AS group_slug,
                        COUNT(*) AS total,
                        SUM(CASE WHEN status IN ('queued', 'running') THEN 1 ELSE 0 END) AS active,
                        SUM(CASE WHEN status = 'succeeded' THEN 1 ELSE 0 END) AS succeeded,
                        SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                        SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled,
                        MAX({ts_expr}) AS latest_updated_at
                    FROM tasks
                    {where_sql}
                    GROUP BY group_slug
                    ORDER BY (CASE WHEN active > 0 THEN 0 ELSE 1 END) ASC, latest_updated_at DESC, group_slug ASC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, safe_limit_groups, safe_offset_groups],
                ).fetchall()

                if not grp_rows:
                    return {
                        "groups": [],
                        "total_groups": total_groups,
                        "total_matching_tasks": total_matching_tasks,
                        "limit_groups": safe_limit_groups,
                        "offset_groups": safe_offset_groups,
                        "per_group_limit": safe_per_group,
                    }

                page_slugs = [str(r["group_slug"]) for r in grp_rows]
                if len(page_slugs) <= 500:
                    g_placeholders = ", ".join("?" for _ in page_slugs)
                    group_in_sql = f"{group_expr} IN ({g_placeholders})"
                    group_in_params: List[Any] = list(page_slugs)
                else:
                    group_in_sql = f"{group_expr} IN (SELECT value FROM json_each(?))"
                    group_in_params = [json.dumps(page_slugs, ensure_ascii=False)]

                detail_where = f"{where_sql} AND {group_in_sql}" if where_sql else f"WHERE {group_in_sql}"
                cols_sql = "*" if include_logs else _SLIM_TASK_COLUMNS

                ranked_rows = conn.execute(
                    f"""
                    WITH ranked AS (
                        SELECT
                            {cols_sql},
                            rowid AS _rowid,
                            {group_expr} AS group_slug,
                            ROW_NUMBER() OVER (
                                PARTITION BY {group_expr}
                                ORDER BY created_at DESC, rowid DESC
                            ) AS rn,
                            ROW_NUMBER() OVER (
                                PARTITION BY {group_expr}
                                ORDER BY {ts_expr} DESC, rowid DESC
                            ) AS latest_rn
                        FROM tasks
                        {detail_where}
                    )
                    SELECT * FROM ranked
                    WHERE rn <= ? OR latest_rn = 1
                    ORDER BY created_at DESC, _rowid DESC
                    """,
                    [*params, *group_in_params, safe_per_group],
                ).fetchall()
            finally:
                conn.close()

        tasks_by_group: Dict[str, List[Dict[str, Any]]] = {gs: [] for gs in page_slugs}
        latest_status_by_group: Dict[str, str] = {}
        for r in ranked_rows:
            gs = str(r["group_slug"])
            if int(r["latest_rn"]) == 1:
                latest_status_by_group[gs] = str(r["status"])
            if int(r["rn"]) <= safe_per_group:
                tasks_by_group.setdefault(gs, []).append(_row_to_dict(r, include_logs=include_logs))

        groups: List[Dict[str, Any]] = []
        for gr in grp_rows:
            gs = str(gr["group_slug"])
            counts = {
                "total": int(gr["total"] or 0),
                "active": int(gr["active"] or 0),
                "succeeded": int(gr["succeeded"] or 0),
                "failed": int(gr["failed"] or 0),
                "cancelled": int(gr["cancelled"] or 0),
            }
            latest_status = latest_status_by_group.get(gs, "queued")
            if counts["active"] > 0:
                overall_status = "running"
            elif counts["failed"] > 0 and latest_status == "failed":
                overall_status = "failed"
            else:
                overall_status = latest_status
            groups.append(
                {
                    "slug": gs,
                    "latest_status": latest_status,
                    "overall_status": overall_status,
                    "latest_updated_at": float(gr["latest_updated_at"] or 0.0),
                    "counts": counts,
                    "tasks": tasks_by_group.get(gs, []),
                }
            )

        return {
            "groups": groups,
            "total_groups": total_groups,
            "total_matching_tasks": total_matching_tasks,
            "limit_groups": safe_limit_groups,
            "offset_groups": safe_offset_groups,
            "per_group_limit": safe_per_group,
        }

    def stats(
        self,
        *,
        allowed_slugs: Optional[Collection[str]] = None,
        include_system: bool = True,
    ) -> Dict[str, Any]:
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
        where_sql, params = _build_task_where(
            allowed_slugs=allowed_slugs,
            include_system=include_system,
        )
        with self._lock:
            conn = self._connect()
            try:
                for row in conn.execute(
                    f"SELECT status, COUNT(*) AS cnt FROM tasks {where_sql} GROUP BY status",
                    params,
                ).fetchall():
                    st = str(row["status"])
                    cnt = int(row["cnt"])
                    counts["total"] += cnt
                    if st in counts:
                        counts[st] = cnt
                for row in conn.execute(
                    f"SELECT kind, COUNT(*) AS cnt FROM tasks {where_sql} GROUP BY kind",
                    params,
                ).fetchall():
                    counts["by_kind"][str(row["kind"])] = int(row["cnt"])
            finally:
                conn.close()
        counts["active"] = counts["queued"] + counts["running"]
        return counts

    # ------------------------------------------------------------------
    # Project summary index (reuses tasks.db, zero extra DB file)
    # ------------------------------------------------------------------
    def load_project_summary_cache(self) -> Dict[str, Tuple[str, str]]:
        """Return {slug: (fingerprint, summary_json)} in a single query."""
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT slug, fingerprint, summary_json FROM project_summaries").fetchall()
                return {str(r["slug"]): (str(r["fingerprint"]), str(r["summary_json"])) for r in rows}
            finally:
                conn.close()

    def get_cached_project_summary(self, slug: str, fingerprint: str) -> Optional[Dict[str, Any]]:
        s = str(slug or "").strip()
        if not s:
            return None
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT fingerprint, summary_json FROM project_summaries WHERE slug = ?",
                    (s,),
                ).fetchone()
                if row is None or str(row["fingerprint"]) != fingerprint:
                    return None
                parsed = _decode_json(row["summary_json"], None)
                return parsed if isinstance(parsed, dict) else None
            finally:
                conn.close()

    def upsert_project_summaries(
        self,
        items: List[Tuple[str, str, Dict[str, Any]]],
        *,
        prune_to: Optional[Collection[str]] = None,
    ) -> None:
        if not items and prune_to is None:
            return
        with self._lock:
            conn = self._connect()
            try:
                if items:
                    rows = []
                    for slug, fingerprint, summary in items:
                        qa_val = summary.get("qa_passed")
                        qa_int = None if qa_val is None else (1 if qa_val else 0)
                        rows.append(
                            (
                                str(slug),
                                str(fingerprint),
                                str(summary.get("title") or slug),
                                str(summary.get("project_type") or "ppt"),
                                str(summary.get("skill_id") or ""),
                                1 if summary.get("has_script") else 0,
                                1 if summary.get("has_video") else 0,
                                qa_int,
                                float(summary.get("updated_at") or 0.0),
                                json.dumps(summary, ensure_ascii=False),
                            )
                        )
                    conn.executemany(
                        """
                        INSERT INTO project_summaries (
                            slug, fingerprint, title, project_type, skill_id,
                            has_script, has_video, qa_passed, updated_at, summary_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(slug) DO UPDATE SET
                            fingerprint = excluded.fingerprint,
                            title = excluded.title,
                            project_type = excluded.project_type,
                            skill_id = excluded.skill_id,
                            has_script = excluded.has_script,
                            has_video = excluded.has_video,
                            qa_passed = excluded.qa_passed,
                            updated_at = excluded.updated_at,
                            summary_json = excluded.summary_json
                        """,
                        rows,
                    )
                if prune_to is not None:
                    keep = [str(s) for s in prune_to]
                    if not keep:
                        conn.execute("DELETE FROM project_summaries")
                    elif len(keep) <= 500:
                        placeholders = ", ".join("?" for _ in keep)
                        conn.execute(f"DELETE FROM project_summaries WHERE slug NOT IN ({placeholders})", keep)
                    else:
                        conn.execute(
                            "DELETE FROM project_summaries WHERE slug NOT IN (SELECT value FROM json_each(?))",
                            (json.dumps(keep, ensure_ascii=False),),
                        )
                conn.commit()
            finally:
                conn.close()

    def upsert_project_summary(self, slug: str, fingerprint: str, summary: Dict[str, Any]) -> None:
        self.upsert_project_summaries([(slug, fingerprint, summary)])

    def delete_project_summary(self, slug: str) -> None:
        s = str(slug or "").strip()
        if not s:
            return
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM project_summaries WHERE slug = ?", (s,))
                conn.commit()
            finally:
                conn.close()
