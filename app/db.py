"""SQLite 存取层：单文件数据库，WAL 模式，stdlib sqlite3。"""

from __future__ import annotations

import csv
import io
import math
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

FIELDS = [
    "id",
    "trace_id",
    "project",
    "model",
    "endpoint",
    "status",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "cost",
    "cost_known",
    "latency_ms",
    "ttft_ms",
    "stream",
    "error",
    "request_hash",
    "preview",
    "created_at",
]
INSERT_FIELDS = FIELDS[1:]

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT 'default',
    model TEXT,
    endpoint TEXT NOT NULL,
    status INTEGER,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    cost REAL NOT NULL DEFAULT 0,
    cost_known INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL,
    ttft_ms REAL,
    stream INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    request_hash TEXT,
    preview TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_calls_project_created ON calls(project, created_at);
CREATE INDEX IF NOT EXISTS idx_calls_model_created ON calls(model, created_at);
CREATE INDEX IF NOT EXISTS idx_calls_created ON calls(created_at);
"""


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    """统一为 UTC 毫秒精度 ISO 字符串（Z 结尾），保证字符串排序即时间排序。"""
    return dt.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def iso_now() -> str:
    return iso(utc_now())


def connect(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db(db_path: str) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def db_alive(db_path: str) -> bool:
    try:
        conn = connect(db_path)
        try:
            conn.execute("SELECT 1").fetchone()
            return True
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def insert_calls(db_path: str, records: list[dict[str, Any]]) -> int:
    """批量写入，返回写入条数。调用方负责异常处理。"""
    if not records:
        return 0
    placeholders = ",".join("?" for _ in INSERT_FIELDS)
    columns = ",".join(INSERT_FIELDS)
    sql = f"INSERT INTO calls ({columns}) VALUES ({placeholders})"
    rows = [tuple(record.get(field) for field in INSERT_FIELDS) for record in records]
    conn = connect(db_path)
    try:
        conn.executemany(sql, rows)
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def purge_old(db_path: str, retention_days: int) -> int:
    """删除早于保留窗口的记录，返回删除条数。"""
    if retention_days <= 0:
        return 0
    cutoff = iso(utc_now() - timedelta(days=retention_days))
    conn = connect(db_path)
    try:
        cursor = conn.execute("DELETE FROM calls WHERE created_at < ?", (cutoff,))
        conn.commit()
        return cursor.rowcount or 0
    finally:
        conn.close()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["stream"] = bool(data["stream"])
    data["cost_known"] = bool(data["cost_known"])
    return data


def query_calls(
    db_path: str,
    limit: int = 50,
    offset: int = 0,
    project: str | None = None,
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM calls"
    params: list[Any] = []
    if project:
        sql += " WHERE project = ?"
        params.append(project)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    conn = connect(db_path)
    try:
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_dict(row) for row in rows]
    finally:
        conn.close()


def get_call(db_path: str, call_id: int) -> dict[str, Any] | None:
    conn = connect(db_path)
    try:
        row = conn.execute("SELECT * FROM calls WHERE id = ?", (call_id,)).fetchone()
        return _row_to_dict(row) if row is not None else None
    finally:
        conn.close()


def _percentile(values: list[float], p: float) -> float | None:
    """最近秩法（nearest-rank）。"""
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(p / 100 * len(ordered)) - 1)
    return round(ordered[index], 2)


def collect_stats(db_path: str, days: int = 7) -> dict[str, Any]:
    """按自然日窗口聚合统计，days=7 表示今天及前 6 天（UTC）。"""
    today = utc_now().date()
    start_day = today - timedelta(days=days - 1)
    start_iso = f"{start_day.isoformat()}T00:00:00.000Z"

    conn = connect(db_path)
    try:
        totals_row = conn.execute(
            """
            SELECT COUNT(*) AS calls,
                   COALESCE(SUM(cost), 0) AS cost,
                   COALESCE(SUM(total_tokens), 0) AS tokens,
                   COALESCE(SUM(CASE WHEN status >= 400 OR error IS NOT NULL
                                     THEN 1 ELSE 0 END), 0) AS errors
            FROM calls WHERE created_at >= ?
            """,
            (start_iso,),
        ).fetchone()
        calls = int(totals_row["calls"] or 0)
        errors = int(totals_row["errors"] or 0)
        totals = {
            "calls": calls,
            "cost": round(float(totals_row["cost"] or 0), 8),
            "tokens": int(totals_row["tokens"] or 0),
            "error_rate": round(errors / calls, 4) if calls else 0.0,
        }

        model_rows = conn.execute(
            """
            SELECT COALESCE(model, 'unknown') AS model,
                   COUNT(*) AS calls,
                   COALESCE(SUM(total_tokens), 0) AS tokens,
                   COALESCE(SUM(cost), 0) AS cost,
                   COALESCE(AVG(latency_ms), 0) AS avg_latency_ms,
                   COALESCE(SUM(CASE WHEN status >= 400 OR error IS NOT NULL
                                     THEN 1 ELSE 0 END), 0) AS errors
            FROM calls WHERE created_at >= ?
            GROUP BY COALESCE(model, 'unknown')
            ORDER BY calls DESC, model ASC
            """,
            (start_iso,),
        ).fetchall()
        by_model = [
            {
                "model": row["model"],
                "calls": int(row["calls"]),
                "tokens": int(row["tokens"]),
                "cost": round(float(row["cost"]), 8),
                "avg_latency_ms": round(float(row["avg_latency_ms"]), 2),
                "errors": int(row["errors"]),
            }
            for row in model_rows
        ]

        day_rows = conn.execute(
            """
            SELECT substr(created_at, 1, 10) AS day,
                   COUNT(*) AS calls,
                   COALESCE(SUM(cost), 0) AS cost,
                   COALESCE(SUM(total_tokens), 0) AS tokens
            FROM calls WHERE created_at >= ?
            GROUP BY day ORDER BY day ASC
            """,
            (start_iso,),
        ).fetchall()
        day_map = {row["day"]: row for row in day_rows}
        by_day = []
        for index in range(days):
            day = (start_day + timedelta(days=index)).isoformat()
            row = day_map.get(day)
            by_day.append(
                {
                    "date": day,
                    "calls": int(row["calls"]) if row else 0,
                    "cost": round(float(row["cost"]), 8) if row else 0.0,
                    "tokens": int(row["tokens"]) if row else 0,
                }
            )

        latency_rows = conn.execute(
            "SELECT latency_ms FROM calls WHERE created_at >= ? AND latency_ms IS NOT NULL",
            (start_iso,),
        ).fetchall()
        latencies = [float(row["latency_ms"]) for row in latency_rows]

        return {
            "days": days,
            "totals": totals,
            "by_model": by_model,
            "by_day": by_day,
            "latency": {
                "p50": _percentile(latencies, 50),
                "p95": _percentile(latencies, 95),
                "samples": len(latencies),
            },
        }
    finally:
        conn.close()


def export_csv(db_path: str) -> str:
    conn = connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM calls ORDER BY created_at DESC, id DESC"
        ).fetchall()
    finally:
        conn.close()
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(FIELDS)
    for row in rows:
        writer.writerow([row[field] for field in FIELDS])
    return buffer.getvalue()
