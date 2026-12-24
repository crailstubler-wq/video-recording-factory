from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

LOG_FILE_RE = re.compile(r"^factory-(\d{4}-\d{2}-\d{2})\.jsonl$")
SENSITIVE_KEY_TOKENS = ("key", "token", "secret", "authorization")
BEARER_RE = re.compile(r"(?i)\b(Bearer)\s+([A-Za-z0-9._\-+/=]{4,})")
INLINE_SECRET_RE = re.compile(
    r"(?i)\b([a-z0-9_]*(?:api[_-]?key|access[_-]?key|secret|auth[_-]?token|access[_-]?token|authorization)[a-z0-9_]*)\s*([=:])\s*([^\s,;'\")\}\]]+)"
)

VALID_LEVELS = {"INFO", "WARN", "ERROR"}
VALID_MODULES = {"ingest", "ai", "tts", "render", "assemble", "qa", "system"}
REDACTED_PLACEHOLDER = "***REDACTED***"


def _normalize_level(level: str) -> str:
    lv = str(level or "INFO").strip().upper()
    if lv == "WARNING":
        return "WARN"
    if lv in VALID_LEVELS:
        return lv
    return "INFO"


def _normalize_module(module: str) -> str:
    mod = str(module or "system").strip().lower()
    return mod if mod in VALID_MODULES else (mod or "system")


def _is_sensitive_key(key: str) -> bool:
    lk = str(key).lower()
    return any(tok in lk for tok in SENSITIVE_KEY_TOKENS)


def _redact_string(text: str) -> str:
    if not text:
        return text
    out = BEARER_RE.sub(lambda m: f"{m.group(1)} {REDACTED_PLACEHOLDER}", text)
    out = INLINE_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED_PLACEHOLDER}", out)
    return out


def redact_sensitive(obj: Any) -> Any:
    """Recursively redact sensitive keys and inline bearer/key strings while normalizing JSON types."""
    if obj is None or isinstance(obj, (bool, int, float)):
        return obj
    if isinstance(obj, str):
        return _redact_string(obj)
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in obj.items():
            key_str = str(k)
            if _is_sensitive_key(key_str):
                if v is None or v == "":
                    cleaned[key_str] = v
                else:
                    cleaned[key_str] = REDACTED_PLACEHOLDER
            else:
                cleaned[key_str] = redact_sensitive(v)
        return cleaned
    if isinstance(obj, (list, tuple, set)):
        return [redact_sensitive(item) for item in obj]
    return _redact_string(str(obj))


class OpsLogger:
    """Thread-safe structured JSONL operational logger with automatic redaction and 7-day querying."""

    def __init__(self, root_dir: Path | str) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.logs_dir = self.root_dir / "work_logs"
        self._lock = threading.Lock()

    def _log_file_for_date(self, day: date) -> Path:
        return self.logs_dir / f"factory-{day.strftime('%Y-%m-%d')}.jsonl"

    def log(
        self,
        level: str,
        module: str,
        message: str,
        *,
        project: str = "",
        job_id: str = "",
        duration_ms: Optional[int] = None,
        detail: Optional[Any] = None,
    ) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        ts_ms = int(time.time() * 1000)
        entry: Dict[str, Any] = {
            "id": f"log_{ts_ms}_{uuid.uuid4().hex[:8]}",
            "ts": now.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "ts_ms": ts_ms,
            "level": _normalize_level(level),
            "module": _normalize_module(module),
            "project": str(project or ""),
            "job_id": str(job_id or ""),
            "message": _redact_string(str(message or "")),
            "duration_ms": int(round(duration_ms)) if duration_ms is not None else None,
            "detail": redact_sensitive(detail) if detail is not None else None,
        }
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        today = date.today()
        with self._lock:
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            log_path = self._log_file_for_date(today)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
        return entry

    def _iter_log_files(self, *, days: Optional[int] = 7) -> List[Path]:
        if not self.logs_dir.is_dir():
            return []
        today = date.today()
        cutoff = today - timedelta(days=days - 1) if days is not None else None
        matched: List[tuple[date, Path]] = []
        for path in self.logs_dir.iterdir():
            if not path.is_file():
                continue
            m = LOG_FILE_RE.match(path.name)
            if not m:
                continue
            try:
                file_day = date.fromisoformat(m.group(1))
            except ValueError:
                continue
            if cutoff is not None and file_day < cutoff:
                continue
            matched.append((file_day, path))
        matched.sort(key=lambda pair: pair[0], reverse=True)
        return [p for _, p in matched]

    def _read_file_entries_reversed(self, path: Path) -> List[Dict[str, Any]]:
        try:
            raw_lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        entries: List[Dict[str, Any]] = []
        for line in reversed(raw_lines):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except ValueError:
                continue
            if isinstance(obj, dict):
                entries.append(obj)
        return entries

    def query(
        self,
        *,
        level: str = "",
        module: str = "",
        project: str = "",
        job_id: str = "",
        q: str = "",
        limit: int = 200,
        offset: int = 0,
    ) -> Dict[str, Any]:
        level_filter = _normalize_level(level) if str(level or "").strip() else ""
        module_filter = str(module or "").strip().lower()
        project_filter = str(project or "").strip()
        job_filter = str(job_id or "").strip()
        q_filter = str(q or "").strip().lower()

        stats = {"INFO": 0, "WARN": 0, "ERROR": 0}
        matched: List[Dict[str, Any]] = []

        for path in self._iter_log_files(days=7):
            for entry in self._read_file_entries_reversed(path):
                entry_level = _normalize_level(entry.get("level", "INFO"))
                entry_module = str(entry.get("module", "")).lower()
                entry_project = str(entry.get("project", ""))
                entry_job = str(entry.get("job_id", ""))

                if level_filter and entry_level != level_filter:
                    continue
                if module_filter and entry_module != module_filter:
                    continue
                if project_filter and entry_project != project_filter:
                    continue
                if job_filter and entry_job != job_filter:
                    continue
                if q_filter:
                    haystack_parts = [
                        str(entry.get("message", "")),
                        entry_project,
                        entry_job,
                        entry_module,
                    ]
                    if entry.get("detail") is not None:
                        haystack_parts.append(json.dumps(entry["detail"], ensure_ascii=False))
                    if q_filter not in " ".join(haystack_parts).lower():
                        continue

                if entry_level in stats:
                    stats[entry_level] += 1
                matched.append(entry)

        total = len(matched)
        safe_offset = max(0, int(offset))
        safe_limit = max(0, int(limit))
        items = matched[safe_offset : safe_offset + safe_limit] if safe_limit > 0 else []
        return {
            "items": items,
            "total": total,
            "stats": stats,
        }

    def get_entry(self, entry_id: str) -> Optional[Dict[str, Any]]:
        target = str(entry_id or "").strip()
        if not target:
            return None
        for path in self._iter_log_files(days=None):
            for entry in self._read_file_entries_reversed(path):
                if entry.get("id") == target:
                    return entry
        return None

    def export_bundle(self, *, project: str = "", limit: int = 500) -> str:
        result = self.query(project=project, limit=limit, offset=0)
        bundle = {
            "exported_at": datetime.now(timezone.utc)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "project": str(project or ""),
            "total": result["total"],
            "stats": result["stats"],
            "items": redact_sensitive(result["items"]),
        }
        return json.dumps(bundle, ensure_ascii=False, indent=2)
