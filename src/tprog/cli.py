#!/usr/bin/env python3
"""tprog - Cross-agent task & subtask continuous progress CLI, TUI, and Web dashboard."""

from __future__ import annotations

import argparse
import dataclasses
import functools
import http.server
import importlib.resources
import json
import os
import re
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

try:
    from rich import box
    from rich.console import Console, Group
    from rich.live import Live
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    HAS_RICH = True
except ImportError:
    HAS_RICH = False

if os.name != "nt":
    import termios
    import tty
else:
    termios = None
    tty = None

DEFAULT_DB_PATH = Path.home() / ".local" / "share" / "tprog" / "state.db"
VERSION = "0.2.0"
TERMINAL_SUBTASK_STATUSES = {"done", "failed", "skipped", "cancelled"}
TERMINAL_TASK_STATUSES = {"done", "failed", "cancelled"}
VALID_SUBTASK_STATUSES = {"pending", "running", "done", "failed", "skipped", "cancelled"}
VALID_TASK_STATUSES = {"pending", "running", "done", "failed", "cancelled"}
KNOWN_AGENTS = ("agy", "codex", "claude", "opencode", "copilot", "cli")

AGENT_COLORS = {
    "agy": "bright_magenta",
    "codex": "bright_green",
    "claude": "bright_yellow",
    "opencode": "bright_cyan",
    "copilot": "bright_blue",
    "cli": "white",
}

STATUS_STYLES = {
    "pending": "dim white",
    "running": "bold cyan",
    "done": "bold green",
    "failed": "bold red",
    "skipped": "dim yellow",
    "cancelled": "yellow",
    "stalled": "bold yellow",
}


def get_db_path(explicit: str | None = None) -> Path:
    raw = explicit or os.environ.get("TPROG_DB")
    if raw:
        return Path(raw).expanduser()
    return DEFAULT_DB_PATH


def get_runtime_dir(db_path: Path) -> Path:
    return db_path.parent


def get_pid_file(db_path: Path) -> Path:
    return get_runtime_dir(db_path) / "web.pid"


def get_log_file(db_path: Path) -> Path:
    return get_runtime_dir(db_path) / "web.log"


def clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def now_ts() -> float:
    return time.time()


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec}s"
    mins, s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m{s:02d}s"
    hrs, m = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}h{m:02d}m"
    days, h = divmod(hrs, 24)
    return f"{days}d{h:02d}h"


def fmt_number(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return str(int(round(val)))
    return f"{val:.2f}".rstrip("0").rstrip(".")


def fmt_progress_bar(pct: float, width: int = 16) -> str:
    p = clamp(pct, 0.0, 100.0)
    blocks = " ▏▎▍▌▋▊▉█"
    full_units = (p / 100.0) * width
    full_count = int(full_units)
    if full_count >= width:
        return "█" * width
    rem = full_units - full_count
    partial_idx = min(8, max(0, int(round(rem * 8))))
    if partial_idx == 8:
        full_count += 1
        partial = ""
    elif partial_idx == 0:
        partial = ""
    else:
        partial = blocks[partial_idx]
    empty_count = max(0, width - full_count - len(partial))
    return ("█" * full_count) + partial + ("░" * empty_count)


def _match_agent_name(text: str) -> str | None:
    low = text.lower()
    if any(k in low for k in ("antigravity", "agy", "gemini-cli", "gemini_cli")):
        return "agy"
    if "codex" in low:
        return "codex"
    if "claude" in low:
        return "claude"
    if "opencode" in low:
        return "opencode"
    if "copilot" in low:
        return "copilot"
    return None


def detect_agent(explicit: str | None = None) -> str:
    if explicit:
        matched = _match_agent_name(explicit)
        return matched or explicit.strip().lower()
    env_agent = os.environ.get("TPROG_AGENT")
    if env_agent:
        matched = _match_agent_name(env_agent)
        return matched or env_agent.strip().lower()

    env_checks = [
        ("agy", ("ANTIGRAVITY", "AGY", "GEMINI_CLI")),
        ("codex", ("CODEX",)),
        ("claude", ("CLAUDECODE", "CLAUDE_CODE")),
        ("opencode", ("OPENCODE",)),
        ("copilot", ("COPILOT", "GITHUB_COPILOT")),
    ]
    for key in os.environ:
        up = key.upper()
        for agent_name, prefixes in env_checks:
            if any(up == p or up.startswith(p + "_") for p in prefixes):
                return agent_name

    # Walk up to 8 parent processes
    pid = os.getppid()
    for _ in range(8):
        if pid <= 1:
            break
        try:
            res = subprocess.run(
                ["ps", "-o", "ppid=,comm=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=0.5,
                check=False,
            )
            line = res.stdout.strip()
            if not line:
                break
            parts = line.split(None, 1)
            if len(parts) < 2:
                break
            ppid = int(parts[0])
            comm = parts[1]
            matched = _match_agent_name(comm)
            if matched:
                return matched
            pid = ppid
        except Exception:
            break
    return "cli"


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA wal_autocheckpoint=200")
    conn.execute("PRAGMA journal_size_limit=2097152")
    has_schema = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='subtasks'"
    ).fetchone()
    if not has_schema:
        conn.execute("PRAGMA journal_mode=WAL")
        ensure_schema(conn)
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            agent TEXT NOT NULL DEFAULT 'cli',
            session_id TEXT DEFAULT '',
            cwd TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            message TEXT DEFAULT '',
            created_at REAL NOT NULL,
            started_at REAL,
            updated_at REAL NOT NULL,
            finished_at REAL,
            archived INTEGER NOT NULL DEFAULT 0,
            meta_json TEXT DEFAULT '{}'
        );

        CREATE TABLE IF NOT EXISTS subtasks (
            task_id TEXT NOT NULL,
            sub_id TEXT NOT NULL,
            title TEXT NOT NULL,
            sort_order INTEGER NOT NULL DEFAULT 0,
            weight REAL NOT NULL DEFAULT 1.0,
            done REAL NOT NULL DEFAULT 0.0,
            total REAL NOT NULL DEFAULT 100.0,
            pct REAL NOT NULL DEFAULT 0.0,
            unit TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            message TEXT DEFAULT '',
            rate_ema REAL,
            last_pct REAL,
            last_progress_at REAL,
            created_at REAL NOT NULL,
            started_at REAL,
            updated_at REAL NOT NULL,
            finished_at REAL,
            PRIMARY KEY (task_id, sub_id),
            FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_tasks_archived_updated
            ON tasks(archived, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_subtasks_task_order
            ON subtasks(task_id, sort_order, created_at);
        """
    )


@contextmanager
def write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    attempts = 0
    while True:
        try:
            conn.execute("BEGIN IMMEDIATE")
            break
        except sqlite3.OperationalError as exc:
            attempts += 1
            if "locked" in str(exc).lower() and attempts < 20:
                time.sleep(0.02 * attempts)
                continue
            raise
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise


def compute_subtask_eta(row: dict[str, Any], ref_now: float) -> tuple[float | None, float | None]:
    """Return (eta_sec, pct_per_sec) for a subtask."""
    status = row["status"]
    pct = float(row["pct"] or 0.0)
    if status in TERMINAL_SUBTASK_STATUSES or pct >= 100.0:
        return 0.0, None
    if status == "pending" or pct <= 0.0:
        return None, None

    started_at = row.get("started_at")
    rate_ema = row.get("rate_ema")
    avg_rate: float | None = None
    if started_at is not None:
        elapsed = ref_now - float(started_at)
        if elapsed >= 0.05 and pct > 0.0:
            avg_rate = pct / elapsed

    effective_rate: float | None = None
    if rate_ema is not None and float(rate_ema) > 1e-9:
        if avg_rate is not None and avg_rate > 1e-9:
            effective_rate = 0.7 * float(rate_ema) + 0.3 * avg_rate
        else:
            effective_rate = float(rate_ema)
    elif avg_rate is not None and avg_rate > 1e-9:
        effective_rate = avg_rate

    if effective_rate is None or effective_rate <= 1e-9:
        return None, None

    remaining = max(0.0, 100.0 - pct)
    return remaining / effective_rate, effective_rate


def enrich_task(task_row: sqlite3.Row, subtask_rows: list[sqlite3.Row], ref_now: float, stall_sec: float = 300.0) -> dict[str, Any]:
    task = dict(task_row)
    subs: list[dict[str, Any]] = []
    for sr in subtask_rows:
        s = dict(sr)
        eta_sec, rate_pct_sec = compute_subtask_eta(s, ref_now)
        s["eta_sec"] = round(eta_sec, 2) if eta_sec is not None else None
        s["rate_pct_sec"] = round(rate_pct_sec, 4) if rate_pct_sec is not None else None
        s["age_sec"] = round(max(0.0, ref_now - float(s["updated_at"])), 2)
        s["stalled"] = bool(s["status"] == "running" and (ref_now - float(s["updated_at"])) > stall_sec)
        if s["started_at"] is not None:
            end_t = float(s["finished_at"]) if s["finished_at"] is not None else ref_now
            s["elapsed_sec"] = round(max(0.0, end_t - float(s["started_at"])), 2)
        else:
            s["elapsed_sec"] = 0.0
        subs.append(s)

    active_subs = [s for s in subs if s["status"] != "skipped"]
    weights: list[float] = []
    w_sum = 0.0
    if not subs:
        overall_pct = 100.0 if task["status"] == "done" else 0.0
    elif not active_subs:
        overall_pct = 100.0
    else:
        weights = [max(0.0, float(s["weight"])) for s in active_subs]
        w_sum = sum(weights)
        if w_sum <= 1e-9:
            overall_pct = sum(float(s["pct"]) for s in active_subs) / len(active_subs)
        else:
            overall_pct = sum(w * float(s["pct"]) for w, s in zip(weights, active_subs)) / w_sum
    overall_pct = round(clamp(overall_pct, 0.0, 100.0), 2)

    # Parent ETA
    if task["status"] in TERMINAL_TASK_STATUSES or overall_pct >= 100.0:
        task_eta: float | None = 0.0
    else:
        pending_subs = [s for s in subs if s["status"] == "pending"]
        running_subs = [s for s in subs if s["status"] == "running"]
        running_etas = [s["eta_sec"] for s in running_subs if s["eta_sec"] is not None]
        if not pending_subs and running_subs and len(running_etas) == len(running_subs):
            task_eta = max(running_etas)
        else:
            task_eta = None
            task_started = task.get("started_at")
            if task_started is not None:
                elapsed = ref_now - float(task_started)
                if elapsed >= 0.05:
                    def _is_instant_done(sub_item: dict[str, Any]) -> bool:
                        return (
                            sub_item["status"] == "done"
                            and sub_item["elapsed_sec"] < 1.0
                            and sub_item.get("finished_at") is not None
                            and (float(sub_item["finished_at"]) - float(task_started)) < 2.0
                        )

                    if active_subs:
                        if w_sum <= 1e-9:
                            earned_pct = sum(
                                float(s["pct"]) for s in active_subs if not _is_instant_done(s)
                            ) / len(active_subs)
                        else:
                            earned_pct = sum(
                                w * float(s["pct"])
                                for w, s in zip(weights, active_subs)
                                if not _is_instant_done(s)
                            ) / w_sum
                    else:
                        earned_pct = 0.0

                    if earned_pct > 0.0:
                        task_eta = max(0.0, (100.0 - overall_pct) / (earned_pct / elapsed))
                    else:
                        running_rates = [
                            (w, float(s["rate_pct_sec"]))
                            for w, s in zip(weights, active_subs)
                            if s["status"] == "running"
                            and s.get("rate_pct_sec") is not None
                            and float(s["rate_pct_sec"]) > 1e-9
                        ]
                        if running_rates:
                            if w_sum <= 1e-9:
                                active_rate = sum(r for _, r in running_rates) / len(active_subs)
                            else:
                                active_rate = sum(w * r for w, r in running_rates) / w_sum
                            if active_rate > 1e-9:
                                task_eta = max(0.0, (100.0 - overall_pct) / active_rate)
                        elif overall_pct > 0.0:
                            rate = overall_pct / elapsed
                            if rate > 1e-9:
                                task_eta = max(0.0, (100.0 - overall_pct) / rate)
            if running_etas:
                max_run_eta = max(running_etas)
                task_eta = max_run_eta if task_eta is None else max(task_eta, max_run_eta)

    task["pct"] = overall_pct
    task["eta_sec"] = round(task_eta, 2) if task_eta is not None else None
    task["age_sec"] = round(max(0.0, ref_now - float(task["updated_at"])), 2)
    task["stalled"] = bool(
        task["status"] == "running"
        and (
            (ref_now - float(task["updated_at"])) > stall_sec
            or any(s["stalled"] for s in subs)
        )
    )
    if task.get("started_at") is not None:
        end_t = float(task["finished_at"]) if task["finished_at"] is not None else ref_now
        task["elapsed_sec"] = round(max(0.0, end_t - float(task["started_at"])), 2)
    else:
        task["elapsed_sec"] = 0.0
    task["done_count"] = sum(1 for s in subs if s["status"] in {"done", "skipped"})
    task["total_subtasks"] = len(subs)
    task["subtasks"] = subs
    return task


def _slugify_id(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    suffix = uuid.uuid4().hex[:6]
    if slug:
        return f"{slug[:24]}-{suffix}"
    return f"task-{suffix}"


def create_or_update_task(
    conn: sqlite3.Connection,
    task_id: str | None,
    title: str,
    agent: str | None = None,
    session_id: str = "",
    cwd: str | None = None,
    status: str = "running",
    message: str = "",
    meta: dict[str, Any] | None = None,
) -> str:
    tid = task_id or _slugify_id(title)
    resolved_agent = detect_agent(agent)
    resolved_cwd = str(Path(cwd or os.getcwd()).resolve())
    ts = now_ts()
    meta_str = json.dumps(meta or {}, ensure_ascii=False)
    with write_tx(conn):
        existing = conn.execute("SELECT id, created_at, started_at FROM tasks WHERE id = ?", (tid,)).fetchone()
        if existing:
            started_at = existing["started_at"] or (ts if status in {"running", "done"} else None)
            conn.execute(
                """
                UPDATE tasks
                   SET title = ?, agent = ?, session_id = ?, cwd = ?, status = ?,
                       message = ?, started_at = ?, updated_at = ?, archived = 0, meta_json = ?
                 WHERE id = ?
                """,
                (title, resolved_agent, session_id, resolved_cwd, status, message, started_at, ts, meta_str, tid),
            )
        else:
            started_at = ts if status in {"running", "done"} else None
            conn.execute(
                """
                INSERT INTO tasks (id, title, agent, session_id, cwd, status, message,
                                   created_at, started_at, updated_at, finished_at, archived, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?)
                """,
                (tid, title, resolved_agent, session_id, resolved_cwd, status, message, ts, started_at, ts, meta_str),
            )
    return tid


def _upsert_subtask_in_tx(
    conn: sqlite3.Connection,
    task_id: str,
    sub_id: str,
    *,
    ts: float,
    title: str | None = None,
    total: float | None = None,
    weight: float | None = None,
    unit: str | None = None,
    order: int | None = None,
) -> None:
    existing = conn.execute(
        "SELECT * FROM subtasks WHERE task_id = ? AND sub_id = ?", (task_id, sub_id)
    ).fetchone()
    if existing:
        new_title = title if title is not None else existing["title"]
        new_total = float(total) if total is not None else float(existing["total"])
        new_weight = float(weight) if weight is not None else float(existing["weight"])
        new_unit = unit if unit is not None else existing["unit"]
        new_order = int(order) if order is not None else int(existing["sort_order"])
        new_done = float(existing["done"])
        new_pct = clamp((new_done / new_total) * 100.0, 0.0, 100.0) if new_total > 0 else float(existing["pct"])
        conn.execute(
            """
            UPDATE subtasks
               SET title = ?, sort_order = ?, weight = ?, total = ?, pct = ?, unit = ?, updated_at = ?
             WHERE task_id = ? AND sub_id = ?
            """,
            (new_title, new_order, new_weight, new_total, new_pct, new_unit, ts, task_id, sub_id),
        )
    else:
        if order is None:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS m FROM subtasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            new_order = int(max_row["m"]) + 1
        else:
            new_order = int(order)
        new_total = float(total) if total is not None else 100.0
        new_weight = float(weight) if weight is not None else 1.0
        conn.execute(
            """
            INSERT INTO subtasks (task_id, sub_id, title, sort_order, weight, done, total, pct, unit,
                                  status, message, rate_ema, last_pct, last_progress_at,
                                  created_at, started_at, updated_at, finished_at)
            VALUES (?, ?, ?, ?, ?, 0.0, ?, 0.0, ?, 'pending', '', NULL, NULL, NULL, ?, NULL, ?, NULL)
            """,
            (task_id, sub_id, title or sub_id, new_order, new_weight, new_total, unit or "", ts, ts),
        )


def init_task(
    conn: sqlite3.Connection,
    task_id: str,
    title: str,
    subs: list[Any],
    *,
    agent: str | None = None,
    session_id: str = "",
    cwd: str | None = None,
) -> str:
    """Create/update a parent task and all subtasks atomically in one transaction."""
    resolved_agent = detect_agent(agent)
    resolved_cwd = str(Path(cwd or os.getcwd()).resolve())
    ts = now_ts()
    with write_tx(conn):
        existing = conn.execute("SELECT id, started_at FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if existing:
            started_at = existing["started_at"] or ts
            conn.execute(
                """
                UPDATE tasks
                   SET title = ?, agent = ?, session_id = ?, cwd = ?, status = 'running',
                       message = '', started_at = ?, updated_at = ?, archived = 0, meta_json = '{}'
                 WHERE id = ?
                """,
                (title, resolved_agent, session_id, resolved_cwd, started_at, ts, task_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO tasks (id, title, agent, session_id, cwd, status, message,
                                   created_at, started_at, updated_at, finished_at, archived, meta_json)
                VALUES (?, ?, ?, ?, ?, 'running', '', ?, ?, ?, NULL, 0, '{}')
                """,
                (task_id, title, resolved_agent, session_id, resolved_cwd, ts, ts, ts),
            )
        for idx, item in enumerate(subs, start=1):
            if isinstance(item, str):
                _upsert_subtask_in_tx(conn, task_id, item, ts=ts, title=item, order=idx)
            elif isinstance(item, dict):
                sid = str(item.get("id") or item.get("sub_id") or f"sub-{idx}")
                _upsert_subtask_in_tx(
                    conn,
                    task_id,
                    sid,
                    ts=ts,
                    title=item.get("title") or sid,
                    total=item.get("total", 100.0),
                    weight=item.get("weight", 1.0),
                    unit=item.get("unit", ""),
                    order=item.get("order", idx),
                )
            else:
                raise ValueError("Each item in --subs must be an object or string")
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))
    return task_id


def upsert_subtask(
    conn: sqlite3.Connection,
    task_id: str,
    sub_id: str,
    title: str | None = None,
    total: float | None = None,
    weight: float | None = None,
    unit: str | None = None,
    order: int | None = None,
    auto_create_task: bool = False,
) -> None:
    ts = now_ts()
    with write_tx(conn):
        task_row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not task_row:
            if not auto_create_task:
                raise KeyError(f"Task '{task_id}' not found")
            conn.execute(
                """
                INSERT INTO tasks (id, title, agent, session_id, cwd, status, message,
                                   created_at, started_at, updated_at, archived)
                VALUES (?, ?, ?, '', ?, 'running', '', ?, ?, ?, 0)
                """,
                (task_id, task_id, detect_agent(), os.getcwd(), ts, ts, ts),
            )
        _upsert_subtask_in_tx(
            conn,
            task_id,
            sub_id,
            ts=ts,
            title=title,
            total=total,
            weight=weight,
            unit=unit,
            order=order,
        )
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))


def _sync_parent_after_subtask_write(conn: sqlite3.Connection, task_id: str, ts: float) -> bool:
    """Sync parent task status after a subtask write. Returns True if parent transitioned to done."""
    task = conn.execute("SELECT status, started_at, finished_at FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not task:
        return False
    if task["status"] in {"failed", "cancelled"}:
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))
        return False

    subs = conn.execute("SELECT status FROM subtasks WHERE task_id = ?", (task_id,)).fetchall()
    if not subs:
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))
        return False

    statuses = [r["status"] for r in subs]
    if all(st in {"done", "skipped"} for st in statuses):
        started_at = task["started_at"] or ts
        finished_at = task["finished_at"] or ts
        conn.execute(
            "UPDATE tasks SET status = 'done', started_at = ?, updated_at = ?, finished_at = ? WHERE id = ?",
            (started_at, ts, finished_at, task_id),
        )
        return task["status"] != "done"
    elif any(st in {"running", "done", "failed"} for st in statuses):
        started_at = task["started_at"] or ts
        conn.execute(
            "UPDATE tasks SET status = 'running', started_at = ?, updated_at = ?, finished_at = NULL WHERE id = ?",
            (started_at, ts, task_id),
        )
    else:
        conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (ts, task_id))
    return False


def update_subtask(
    conn: sqlite3.Connection,
    task_id: str,
    sub_id: str,
    *,
    done: float | None = None,
    inc: float | None = None,
    pct: float | None = None,
    total: float | None = None,
    status: str | None = None,
    msg: str | None = None,
    title: str | None = None,
    unit: str | None = None,
    weight: float | None = None,
) -> dict[str, Any]:
    if status is not None and status not in VALID_SUBTASK_STATUSES:
        raise ValueError(f"Invalid subtask status: {status}")

    ts = now_ts()
    with write_tx(conn):
        task_row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not task_row:
            conn.execute(
                """
                INSERT INTO tasks (id, title, agent, session_id, cwd, status, message,
                                   created_at, started_at, updated_at, archived)
                VALUES (?, ?, ?, '', ?, 'running', '', ?, ?, ?, 0)
                """,
                (task_id, task_id, detect_agent(), os.getcwd(), ts, ts, ts),
            )

        existing = conn.execute(
            "SELECT * FROM subtasks WHERE task_id = ? AND sub_id = ?", (task_id, sub_id)
        ).fetchone()
        if not existing:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS m FROM subtasks WHERE task_id = ?", (task_id,)
            ).fetchone()
            new_order = int(max_row["m"]) + 1
            init_total = float(total) if total is not None else 100.0
            init_weight = float(weight) if weight is not None else 1.0
            conn.execute(
                """
                INSERT INTO subtasks (task_id, sub_id, title, sort_order, weight, done, total, pct, unit,
                                      status, message, rate_ema, last_pct, last_progress_at,
                                      created_at, started_at, updated_at, finished_at)
                VALUES (?, ?, ?, ?, ?, 0.0, ?, 0.0, ?, 'pending', '', NULL, NULL, NULL, ?, NULL, ?, NULL)
                """,
                (task_id, sub_id, title or sub_id, new_order, init_weight, init_total, unit or "", ts, ts),
            )
            existing = conn.execute(
                "SELECT * FROM subtasks WHERE task_id = ? AND sub_id = ?", (task_id, sub_id)
            ).fetchone()

        cur_total = float(total) if total is not None else float(existing["total"])
        cur_done = float(existing["done"])
        cur_pct = float(existing["pct"])
        cur_title = title if title is not None else existing["title"]
        cur_unit = unit if unit is not None else existing["unit"]
        cur_weight = float(weight) if weight is not None else float(existing["weight"])
        cur_msg = msg if msg is not None else existing["message"]
        cur_status = existing["status"]
        started_at = existing["started_at"]
        finished_at = existing["finished_at"]
        rate_ema = existing["rate_ema"]
        last_pct = existing["last_pct"]
        last_progress_at = existing["last_progress_at"]

        progress_changed = False
        if inc is not None:
            cur_done = cur_done + float(inc)
            cur_pct = clamp((cur_done / cur_total) * 100.0, 0.0, 100.0) if cur_total > 0 else (100.0 if cur_done > 0 else 0.0)
            progress_changed = True
        elif done is not None:
            cur_done = float(done)
            cur_pct = clamp((cur_done / cur_total) * 100.0, 0.0, 100.0) if cur_total > 0 else (100.0 if cur_done > 0 else 0.0)
            progress_changed = True
        elif pct is not None:
            cur_pct = clamp(float(pct), 0.0, 100.0)
            if cur_total > 0:
                cur_done = (cur_pct / 100.0) * cur_total
            progress_changed = True
        elif total is not None:
            cur_pct = clamp((cur_done / cur_total) * 100.0, 0.0, 100.0) if cur_total > 0 else cur_pct

        if status is not None:
            cur_status = status
            if status == "done" and pct is None and done is None and inc is None:
                cur_pct = 100.0
                if cur_total > 0:
                    cur_done = cur_total
        else:
            if cur_pct >= 100.0:
                cur_status = "done"
            elif cur_pct > 0.0 and cur_status in {"pending", "done"}:
                cur_status = "running"
            elif progress_changed and cur_status == "pending":
                cur_status = "running"

        if cur_status == "running":
            if started_at is None:
                started_at = ts
            finished_at = None
        elif cur_status in TERMINAL_SUBTASK_STATUSES:
            if started_at is None:
                started_at = ts
            if finished_at is None:
                finished_at = ts
        elif cur_status == "pending":
            finished_at = None

        # Update smoothed EMA rate (pct / sec) only on strictly forward progress
        prev_pct_val = float(last_pct) if last_pct is not None else float(existing["pct"] or 0.0)
        prev_t = float(last_progress_at) if last_progress_at is not None else (float(started_at) if started_at is not None else None)
        if progress_changed and cur_pct > prev_pct_val:
            if prev_t is not None:
                dt = ts - prev_t
                if dt >= 0.05:
                    inst_rate = (cur_pct - prev_pct_val) / dt
                    alpha = 0.35
                    if rate_ema is None:
                        rate_ema = inst_rate
                    else:
                        rate_ema = alpha * inst_rate + (1.0 - alpha) * float(rate_ema)
            last_pct = cur_pct
            last_progress_at = ts
        elif last_pct is None and cur_pct >= 0.0:
            last_pct = cur_pct
            last_progress_at = ts

        conn.execute(
            """
            UPDATE subtasks
               SET title = ?, weight = ?, done = ?, total = ?, pct = ?, unit = ?,
                   status = ?, message = ?, rate_ema = ?, last_pct = ?, last_progress_at = ?,
                   started_at = ?, updated_at = ?, finished_at = ?
             WHERE task_id = ? AND sub_id = ?
            """,
            (
                cur_title,
                cur_weight,
                cur_done,
                cur_total,
                cur_pct,
                cur_unit,
                cur_status,
                cur_msg,
                rate_ema,
                last_pct,
                last_progress_at,
                started_at,
                ts,
                finished_at,
                task_id,
                sub_id,
            ),
        )
        parent_finished = _sync_parent_after_subtask_write(conn, task_id, ts)
        updated_row = conn.execute(
            "SELECT * FROM subtasks WHERE task_id = ? AND sub_id = ?", (task_id, sub_id)
        ).fetchone()
        result = dict(updated_row)
    if parent_finished:
        _checkpoint_wal(conn)
    return result


def mark_task_terminal(
    conn: sqlite3.Connection,
    task_id: str,
    status: str,
    sub_id: str | None = None,
    msg: str | None = None,
) -> None:
    if sub_id:
        update_subtask(
            conn,
            task_id,
            sub_id,
            pct=100.0 if status == "done" else None,
            status=status,
            msg=msg,
        )
        return

    ts = now_ts()
    with write_tx(conn):
        task = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not task:
            raise KeyError(f"Task '{task_id}' not found")
        started_at = task["started_at"] or ts
        new_msg = msg if msg is not None else task["message"]
        conn.execute(
            "UPDATE tasks SET status = ?, message = ?, started_at = ?, updated_at = ?, finished_at = ? WHERE id = ?",
            (status, new_msg, started_at, ts, ts, task_id),
        )
        if status == "done":
            subs = conn.execute("SELECT sub_id, total, status, started_at FROM subtasks WHERE task_id = ?", (task_id,)).fetchall()
            for s in subs:
                if s["status"] not in {"done", "skipped"}:
                    s_start = s["started_at"] or ts
                    conn.execute(
                        """
                        UPDATE subtasks
                           SET done = total, pct = 100.0, status = 'done',
                               started_at = ?, updated_at = ?, finished_at = ?
                         WHERE task_id = ? AND sub_id = ?
                        """,
                        (s_start, ts, ts, task_id, s["sub_id"]),
                    )
        elif status in {"failed", "cancelled"}:
            subs = conn.execute("SELECT sub_id, status, started_at FROM subtasks WHERE task_id = ?", (task_id,)).fetchall()
            for s in subs:
                if s["status"] == "running":
                    conn.execute(
                        "UPDATE subtasks SET status = ?, updated_at = ?, finished_at = ? WHERE task_id = ? AND sub_id = ?",
                        (status, ts, ts, task_id, s["sub_id"]),
                    )
    _checkpoint_wal(conn)


def fetch_tasks(
    conn: sqlite3.Connection,
    *,
    include_archived: bool = False,
    agent_filter: str | None = None,
    status_filter: str | None = None,
    stall_sec: float = 300.0,
) -> list[dict[str, Any]]:
    ref_now = now_ts()
    clauses = []
    params: list[Any] = []
    if not include_archived:
        clauses.append("archived = 0")
    if agent_filter and agent_filter != "all":
        clauses.append("agent = ?")
        params.append(agent_filter)
    if status_filter and status_filter != "all":
        clauses.append("status = ?")
        params.append(status_filter)
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    task_rows = conn.execute(
        f"SELECT * FROM tasks {where_sql} ORDER BY CASE status WHEN 'running' THEN 0 WHEN 'pending' THEN 1 ELSE 2 END, updated_at DESC",
        params,
    ).fetchall()
    if not task_rows:
        return []
    task_ids = [r["id"] for r in task_rows]
    placeholders = ",".join("?" for _ in task_ids)
    sub_rows = conn.execute(
        f"SELECT * FROM subtasks WHERE task_id IN ({placeholders}) ORDER BY sort_order ASC, created_at ASC",
        task_ids,
    ).fetchall()
    subs_by_task: dict[str, list[sqlite3.Row]] = {tid: [] for tid in task_ids}
    for sr in sub_rows:
        subs_by_task.setdefault(sr["task_id"], []).append(sr)
    return [enrich_task(tr, subs_by_task.get(tr["id"], []), ref_now, stall_sec=stall_sec) for tr in task_rows]


def fetch_task(conn: sqlite3.Connection, task_id: str, stall_sec: float = 300.0) -> dict[str, Any] | None:
    tr = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not tr:
        return None
    srs = conn.execute(
        "SELECT * FROM subtasks WHERE task_id = ? ORDER BY sort_order ASC, created_at ASC",
        (task_id,),
    ).fetchall()
    return enrich_task(tr, srs, now_ts(), stall_sec=stall_sec)


def _checkpoint_wal(conn: sqlite3.Connection) -> None:
    """Run a passive WAL checkpoint without failing callers on transient busy states."""
    try:
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except sqlite3.Error:
        pass


def archive_tasks(conn: sqlite3.Connection, task_id: str | None = None, done_only: bool = False) -> int:
    ts = now_ts()
    changed = 0
    with write_tx(conn):
        if task_id:
            cur = conn.execute("UPDATE tasks SET archived = 1, updated_at = ? WHERE id = ?", (ts, task_id))
            changed = cur.rowcount
        elif done_only:
            cur = conn.execute(
                "UPDATE tasks SET archived = 1, updated_at = ? WHERE archived = 0 AND status IN ('done', 'failed', 'cancelled')",
                (ts,),
            )
            changed = cur.rowcount
    if changed > 0:
        _checkpoint_wal(conn)
    return changed


def unarchive_task(conn: sqlite3.Connection, task_id: str) -> int:
    ts = now_ts()
    with write_tx(conn):
        cur = conn.execute(
            "UPDATE tasks SET archived = 0, updated_at = ? WHERE id = ? AND archived != 0",
            (ts, task_id),
        )
        changed = cur.rowcount
    if changed > 0:
        _checkpoint_wal(conn)
    return changed


def delete_task(conn: sqlite3.Connection, task_id: str) -> int:
    with write_tx(conn):
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        changed = cur.rowcount
    if changed > 0:
        _checkpoint_wal(conn)
    return changed


# ---------------- Web PID & Lifecycle ----------------

def read_web_info(db_path: Path) -> dict[str, Any] | None:
    pid_file = get_pid_file(db_path)
    if not pid_file.exists():
        return None
    try:
        raw = pid_file.read_text(encoding="utf-8").strip()
        if not raw:
            return None
        if raw.startswith("{"):
            info = json.loads(raw)
        else:
            info = {"pid": int(raw), "host": "127.0.0.1", "port": 18790}
        pid = int(info["pid"])
        os.kill(pid, 0)
        return info
    except (ValueError, json.JSONDecodeError, ProcessLookupError, OSError):
        try:
            pid_file.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def write_web_info(db_path: Path, pid: int, host: str, port: int) -> None:
    pid_file = get_pid_file(db_path)
    pid_file.parent.mkdir(parents=True, exist_ok=True)
    payload = {"pid": pid, "host": host, "port": port, "started_at": now_ts()}
    pid_file.write_text(json.dumps(payload), encoding="utf-8")


# ---------------- TUI Implementation ----------------

def _age_str(age_sec: float) -> str:
    if age_sec < 2:
        return "now"
    return f"{fmt_duration(age_sec)} ago"


def _status_badge(status: str, stalled: bool = False) -> Text:
    if stalled:
        return Text("STALL", style=STATUS_STYLES["stalled"])
    style = STATUS_STYLES.get(status, "white")
    labels = {
        "pending": "PEND",
        "running": "RUN",
        "done": "DONE",
        "failed": "FAIL",
        "skipped": "SKIP",
        "cancelled": "STOP",
    }
    return Text(labels.get(status, status.upper()), style=style)


def render_rich_view(
    tasks: list[dict[str, Any]],
    selected_idx: int,
    show_all: bool,
    agent_filter: str,
    web_info: dict[str, Any] | None,
    term_width: int = 120,
) -> Group:
    compact = term_width < 105
    bar_w = 10 if compact else 16
    prog_col_w = (bar_w + 7) if compact else (bar_w + 8)

    running_cnt = sum(1 for t in tasks if t["status"] == "running")
    done_cnt = sum(1 for t in tasks if t["status"] == "done")
    failed_cnt = sum(1 for t in tasks if t["status"] == "failed")
    clock = datetime.now().strftime("%H:%M:%S")
    scope_lbl = "all" if show_all else "active"
    web_lbl = f" | Web: http://{web_info['host']}:{web_info['port']}" if web_info else ""

    header_text = Text()
    header_text.append(" tprog ", style="bold black on bright_cyan")
    header_text.append(f"  RUN:{running_cnt}  DONE:{done_cnt}  FAIL:{failed_cnt}  TOTAL:{len(tasks)}", style="bold white")
    header_text.append(f"  | {scope_lbl}, agent={agent_filter}{web_lbl}", style="cyan")
    header_text.append(f"  | {clock}", style="dim")

    footer_text = Text(
        " Keys: [↑/↓ j/k] Select  [a] Active/All  [f] Agent  [x] Archive  [X] Archive Done  [u] Unarchive  [r] Refresh  [q] Quit",
        style="dim white",
    )

    sess_table = Table(
        box=box.ROUNDED,
        expand=True,
        pad_edge=False,
        show_header=True,
        header_style="bold bright_white",
        title="Session Tasks",
        title_style="bold white",
    )
    sess_table.add_column("Agent", width=10 if compact else 11, no_wrap=True)
    if not compact:
        sess_table.add_column("Project", min_width=8, max_width=16, ratio=1, overflow="ellipsis", no_wrap=True)
    sess_table.add_column("Task", min_width=14, ratio=3, overflow="ellipsis", no_wrap=True)
    sess_table.add_column("Progress", width=prog_col_w, no_wrap=True)
    sess_table.add_column("Subs", width=5, justify="right", no_wrap=True)
    if not compact:
        sess_table.add_column("Elap", width=6, justify="right", no_wrap=True)
    sess_table.add_column("ETA", width=6, justify="right", no_wrap=True)
    sess_table.add_column("State", width=5, no_wrap=True)

    if not tasks:
        empty_row = ["-", "No tasks yet. Run `tprog init ...` or `tprog new ...`.", "-", "-", "-", "-"]
        if not compact:
            empty_row.insert(1, "-")
            empty_row.insert(5, "-")
        sess_table.add_row(*empty_row)
    else:
        for idx, t in enumerate(tasks):
            is_sel = idx == selected_idx
            ag = str(t.get("agent", "cli"))
            ag_text = Text()
            ag_text.append("▶ " if is_sel else "  ", style="bold bright_cyan" if is_sel else "dim")
            ag_text.append(ag, style=f"bold {AGENT_COLORS.get(ag, 'white')}")
            proj = Path(t["cwd"]).name if t.get("cwd") else "-"
            pct = float(t["pct"])
            bar_color = "green" if t["status"] == "done" else ("red" if t["status"] == "failed" else ("yellow" if t["stalled"] else "cyan"))
            bar_text = Text()
            bar_text.append(fmt_progress_bar(pct, bar_w), style=bar_color)
            pct_str = f" {pct:5.1f}%" if compact else f" {pct:6.2f}%"
            bar_text.append(pct_str, style="bold white")
            title_txt = Text(t["title"], style="bold bright_white" if is_sel else "white")
            if t.get("archived"):
                title_txt.append(" [arch]", style="dim")

            row_cells: list[Any] = [ag_text]
            if not compact:
                row_cells.append(proj)
            row_cells.extend([
                title_txt,
                bar_text,
                f"{t['done_count']}/{t['total_subtasks']}",
            ])
            if not compact:
                row_cells.append(fmt_duration(t["elapsed_sec"]))
            row_cells.extend([
                fmt_duration(t["eta_sec"]),
                _status_badge(t["status"], t["stalled"]),
            ])
            sess_table.add_row(*row_cells)

    selected_task = tasks[selected_idx] if (tasks and 0 <= selected_idx < len(tasks)) else None
    sub_title = f"Subtasks: {selected_task['title']} ({selected_task['id']})" if selected_task else "Subtasks"
    sub_caption: str | None = None
    if selected_task:
        cap_parts = [
            f"cwd: {selected_task.get('cwd') or '-'}",
            f"elapsed: {fmt_duration(selected_task['elapsed_sec'])}",
        ]
        if selected_task.get("message"):
            cap_parts.append(f"msg: {selected_task['message']}")
        sub_caption = " | ".join(cap_parts)
    sub_table = Table(
        box=box.ROUNDED,
        expand=True,
        pad_edge=False,
        show_header=True,
        header_style="bold bright_white",
        title=sub_title,
        title_style="bold cyan",
        caption=sub_caption,
        caption_style="dim",
        caption_justify="left",
    )
    sub_table.add_column("#", width=2, justify="right", no_wrap=True)
    sub_table.add_column("Subtask", min_width=12, ratio=2, overflow="ellipsis", no_wrap=True)
    sub_table.add_column("Progress", width=prog_col_w, no_wrap=True)
    sub_table.add_column("Count", width=10 if compact else 14, justify="right", no_wrap=True)
    if not compact:
        sub_table.add_column("Elap", width=6, justify="right", no_wrap=True)
        sub_table.add_column("ETA", width=6, justify="right", no_wrap=True)
    else:
        sub_table.add_column("Time", width=6, justify="right", no_wrap=True)
    sub_table.add_column("State", width=5, no_wrap=True)
    if not compact:
        sub_table.add_column("Heartbeat", width=9, justify="right", no_wrap=True)
    sub_table.add_column("Msg", min_width=8, ratio=2, overflow="ellipsis", no_wrap=True)

    if selected_task and selected_task["subtasks"]:
        for idx, s in enumerate(selected_task["subtasks"], start=1):
            pct = float(s["pct"])
            is_term = s["status"] in TERMINAL_SUBTASK_STATUSES
            bar_color = "green" if s["status"] == "done" else ("red" if s["status"] == "failed" else ("yellow" if s["stalled"] else "bright_cyan"))
            bar_text = Text()
            bar_text.append(fmt_progress_bar(pct, bar_w), style=bar_color)
            pct_str = f" {pct:5.1f}%" if compact else f" {pct:6.2f}%"
            bar_text.append(pct_str, style="bold white")
            unit_suffix = f" {s['unit']}" if s.get("unit") else ""
            count_str = f"{fmt_number(float(s['done']))}/{fmt_number(float(s['total']))}{unit_suffix}"
            elap_str = fmt_duration(s["elapsed_sec"]) if s.get("started_at") is not None else "--"
            eta_cell = Text("--", style="dim") if is_term else Text(fmt_duration(s["eta_sec"]))
            sub_cells: list[Any] = [
                str(idx),
                s["title"],
                bar_text,
                count_str,
            ]
            if not compact:
                sub_cells.append(elap_str)
                sub_cells.append(eta_cell)
            else:
                if is_term:
                    time_style = "green" if s["status"] == "done" else "dim"
                    sub_cells.append(Text(elap_str, style=time_style))
                else:
                    sub_cells.append(fmt_duration(s["eta_sec"]))
            sub_cells.append(_status_badge(s["status"], s["stalled"]))
            if not compact:
                sub_cells.append(Text("--", style="dim") if is_term else _age_str(float(s["age_sec"])))
            sub_cells.append(s.get("message") or "")
            sub_table.add_row(*sub_cells)
    else:
        empty_sub = ["-", "No subtasks", "-", "-", "-", "-", ""]
        if not compact:
            empty_sub.insert(4, "-")
            empty_sub.insert(7, "-")
        sub_table.add_row(*empty_sub)

    return Group(
        Panel(header_text, box=box.MINIMAL, padding=(0, 0)),
        sess_table,
        sub_table,
        footer_text,
    )


def render_plain_snapshot(tasks: list[dict[str, Any]], selected_idx: int) -> str:
    lines: list[str] = []
    lines.append(f"=== tprog ({len(tasks)} tasks) ===")
    for idx, t in enumerate(tasks):
        mark = ">" if idx == selected_idx else " "
        lines.append(
            f"{mark} [{t['agent']}] {t['title']} ({t['id']}) "
            f"{fmt_progress_bar(t['pct'], 14)} {t['pct']:6.2f}% "
            f"subs={t['done_count']}/{t['total_subtasks']} elapsed={fmt_duration(t['elapsed_sec'])} eta={fmt_duration(t['eta_sec'])} [{t['status']}]"
        )
    if tasks and 0 <= selected_idx < len(tasks):
        sel = tasks[selected_idx]
        lines.append(f"\n--- Subtasks: {sel['title']} ---")
        for i, s in enumerate(sel["subtasks"], start=1):
            unit = f" {s['unit']}" if s.get("unit") else ""
            lines.append(
                f"  {i}. {s['title']} | {fmt_progress_bar(s['pct'], 14)} {s['pct']:6.2f}% | "
                f"{fmt_number(float(s['done']))}/{fmt_number(float(s['total']))}{unit} | "
                f"ETA={fmt_duration(s['eta_sec'])} | {s['status']} | {s.get('message', '')}"
            )
    return "\n".join(lines)


def _read_key_nonblocking() -> str | None:
    if os.name == "nt" or not sys.stdin.isatty():
        return None
    rlist, _, _ = select.select([sys.stdin], [], [], 0.05)
    if not rlist:
        return None
    ch = os.read(sys.stdin.fileno(), 1).decode("utf-8", errors="ignore")
    if ch == "\x1b":
        r2, _, _ = select.select([sys.stdin], [], [], 0.02)
        if r2:
            seq = os.read(sys.stdin.fileno(), 2).decode("utf-8", errors="ignore")
            if seq == "[A":
                return "UP"
            if seq == "[B":
                return "DOWN"
        return "ESC"
    return ch


def run_tui(
    db_path: Path,
    *,
    task_id: str | None = None,
    show_all: bool = False,
    interval: float = 0.5,
    stall_sec: float = 300.0,
    once: bool = False,
) -> int:
    conn = connect_db(db_path)
    agent_cycle = ["all", "agy", "codex", "claude", "opencode", "copilot", "cli"]
    agent_idx = 0
    selected_idx = 0
    selected_task_id = task_id

    def load_frame() -> tuple[list[dict[str, Any]], int, dict[str, Any] | None]:
        nonlocal selected_idx, selected_task_id
        tasks = fetch_tasks(
            conn,
            include_archived=show_all,
            agent_filter=agent_cycle[agent_idx],
            stall_sec=stall_sec,
        )
        if selected_task_id and tasks:
            for i, t in enumerate(tasks):
                if t["id"] == selected_task_id:
                    selected_idx = i
                    break
        if tasks:
            selected_idx = max(0, min(selected_idx, len(tasks) - 1))
            selected_task_id = tasks[selected_idx]["id"]
        else:
            selected_idx = 0
        return tasks, selected_idx, read_web_info(db_path)

    if once or not sys.stdout.isatty():
        tasks, sel_idx, web_info = load_frame()
        if HAS_RICH:
            console = Console(force_terminal=sys.stdout.isatty(), width=128 if not sys.stdout.isatty() else None)
            console.print(render_rich_view(tasks, sel_idx, show_all, agent_cycle[agent_idx], web_info, term_width=console.width))
        else:
            print(render_plain_snapshot(tasks, sel_idx))
        conn.close()
        return 0

    if not HAS_RICH:
        try:
            while True:
                tasks, sel_idx, _ = load_frame()
                sys.stdout.write("\x1b[2J\x1b[H")
                sys.stdout.write(render_plain_snapshot(tasks, sel_idx) + "\n")
                sys.stdout.flush()
                time.sleep(max(0.2, interval))
        except KeyboardInterrupt:
            conn.close()
            return 0

    console = Console()
    stdin_fd = sys.stdin.fileno() if sys.stdin.isatty() else None
    old_termios = termios.tcgetattr(stdin_fd) if (stdin_fd is not None and termios is not None) else None
    try:
        if stdin_fd is not None and tty is not None:
            tty.setcbreak(stdin_fd)
        tasks, sel_idx, web_info = load_frame()
        with Live(
            render_rich_view(tasks, sel_idx, show_all, agent_cycle[agent_idx], web_info, term_width=console.width),
            console=console,
            screen=True,
            auto_refresh=False,
        ) as live:
            last_refresh = 0.0
            while True:
                now = time.monotonic()
                key = _read_key_nonblocking()
                dirty = False
                if key in ("q", "Q", "\x03"):
                    break
                elif key in ("UP", "k", "K"):
                    if tasks:
                        selected_idx = (selected_idx - 1) % len(tasks)
                        selected_task_id = tasks[selected_idx]["id"]
                        dirty = True
                elif key in ("DOWN", "j", "J"):
                    if tasks:
                        selected_idx = (selected_idx + 1) % len(tasks)
                        selected_task_id = tasks[selected_idx]["id"]
                        dirty = True
                elif key in ("a", "A"):
                    show_all = not show_all
                    dirty = True
                elif key in ("f", "F"):
                    agent_idx = (agent_idx + 1) % len(agent_cycle)
                    dirty = True
                elif key == "x":
                    if tasks and 0 <= selected_idx < len(tasks):
                        t_sel = tasks[selected_idx]
                        if t_sel["status"] in TERMINAL_TASK_STATUSES:
                            archive_tasks(conn, task_id=t_sel["id"])
                            selected_task_id = None
                            dirty = True
                elif key == "X":
                    if archive_tasks(conn, done_only=True) > 0:
                        selected_task_id = None
                        dirty = True
                elif key in ("u", "U"):
                    if tasks and 0 <= selected_idx < len(tasks):
                        t_sel = tasks[selected_idx]
                        if t_sel.get("archived"):
                            unarchive_task(conn, t_sel["id"])
                            dirty = True
                elif key in ("r", "R"):
                    dirty = True

                if dirty or (now - last_refresh) >= max(0.2, interval):
                    tasks, sel_idx, web_info = load_frame()
                    live.update(
                        render_rich_view(tasks, sel_idx, show_all, agent_cycle[agent_idx], web_info, term_width=console.width),
                        refresh=True,
                    )
                    last_refresh = now
                if not dirty:
                    time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        if stdin_fd is not None and old_termios is not None and termios is not None:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_termios)
            except Exception:
                pass
        conn.close()
    return 0


# ---------------- Web Dashboard & SSE ----------------

WEB_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>tprog · 多 Agent 任务进度看板</title>
<style>
  :root {
    --bg: #0b0f17;
    --panel: #131924;
    --panel-2: #192231;
    --border: #253147;
    --text: #e6edf7;
    --muted: #8b9bb4;
    --accent: #38bdf8;
    --green: #34d399;
    --yellow: #fbbf24;
    --red: #f87171;
    --purple: #c084fc;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Noto Sans SC", monospace, sans-serif;
    line-height: 1.45;
  }
  header {
    position: sticky;
    top: 0;
    z-index: 20;
    background: rgba(11, 15, 23, 0.92);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--border);
    padding: 14px 22px;
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    align-items: center;
    justify-content: space-between;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 12px;
  }
  .logo {
    background: linear-gradient(135deg, #38bdf8, #818cf8);
    color: #09101a;
    font-weight: 800;
    padding: 4px 10px;
    border-radius: 6px;
    letter-spacing: 0.5px;
  }
  .stats {
    display: flex;
    gap: 14px;
    font-size: 13px;
    color: var(--muted);
  }
  .stats b { color: var(--text); }
  .controls {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .pill {
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--muted);
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 12px;
    cursor: pointer;
    transition: all 0.15s;
  }
  .pill:hover { border-color: var(--accent); color: var(--text); }
  .pill.active { background: #0c4a6e; border-color: var(--accent); color: #e0f2fe; font-weight: 600; }
  .search-input {
    border: 1px solid var(--border);
    background: var(--panel);
    color: var(--text);
    padding: 5px 11px;
    border-radius: 999px;
    font-size: 12px;
    width: 190px;
    outline: none;
    transition: border-color 0.15s;
  }
  .search-input:focus { border-color: var(--accent); }
  .search-input::placeholder { color: var(--muted); }
  .toggle-btn {
    border: none;
    background: transparent;
    color: var(--muted);
    font-size: 13px;
    width: 22px;
    height: 22px;
    line-height: 22px;
    text-align: center;
    padding: 0;
    cursor: pointer;
    border-radius: 4px;
  }
  .toggle-btn:hover { background: rgba(255,255,255,0.06); color: var(--text); }
  .sub-elap { color: var(--muted); }
  .live-dot {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: var(--green);
    padding: 4px 10px;
    border: 1px solid rgba(52, 211, 153, 0.35);
    border-radius: 999px;
  }
  .live-dot.offline { color: var(--yellow); border-color: rgba(251, 191, 36, 0.4); }
  main {
    max-width: 1360px;
    margin: 0 auto;
    padding: 20px 22px 60px;
    display: grid;
    gap: 16px;
  }
  .empty {
    background: var(--panel);
    border: 1px dashed var(--border);
    border-radius: 12px;
    padding: 42px 24px;
    text-align: center;
    color: var(--muted);
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 12px;
    overflow: hidden;
  }
  .card.stalled { border-color: rgba(251, 191, 36, 0.65); }
  .card-head {
    padding: 14px 18px;
    background: var(--panel-2);
    border-bottom: 1px solid var(--border);
    display: grid;
    grid-template-columns: 1fr auto;
    gap: 12px;
    align-items: center;
  }
  .title-row {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 9px;
  }
  .agent-tag {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    padding: 2px 8px;
    border-radius: 6px;
    background: #1e293b;
    border: 1px solid var(--border);
  }
  .agent-agy { color: #e879f9; border-color: rgba(232, 121, 249, 0.4); }
  .agent-codex { color: #4ade80; border-color: rgba(74, 222, 128, 0.4); }
  .agent-claude { color: #facc15; border-color: rgba(250, 204, 21, 0.4); }
  .agent-opencode { color: #22d3ee; border-color: rgba(34, 211, 238, 0.4); }
  .agent-copilot { color: #60a5fa; border-color: rgba(96, 165, 250, 0.4); }
  .task-title { font-size: 16px; font-weight: 700; }
  .task-id { font-size: 12px; color: var(--muted); font-family: ui-monospace, monospace; }
  .meta-row {
    margin-top: 6px;
    display: flex;
    flex-wrap: wrap;
    gap: 14px;
    font-size: 12px;
    color: var(--muted);
  }
  .right-box {
    display: flex;
    align-items: center;
    gap: 14px;
  }
  .big-pct {
    font-size: 22px;
    font-weight: 800;
    font-variant-numeric: tabular-nums;
  }
  .btn-sm {
    border: 1px solid var(--border);
    background: transparent;
    color: var(--muted);
    padding: 4px 9px;
    border-radius: 6px;
    font-size: 12px;
    cursor: pointer;
  }
  .btn-sm:hover { color: var(--text); border-color: var(--accent); }
  .btn-del:hover { color: var(--red); border-color: var(--red); }
  .bar-track {
    height: 8px;
    background: #0d131d;
    border-radius: 999px;
    overflow: hidden;
  }
  .card-bar { height: 5px; border-radius: 0; }
  .bar-fill {
    height: 100%;
    background: linear-gradient(90deg, #0284c7, #38bdf8);
    transition: width 0.35s ease;
  }
  .bar-fill.done { background: linear-gradient(90deg, #059669, #34d399); }
  .bar-fill.failed { background: linear-gradient(90deg, #dc2626, #f87171); }
  .bar-fill.stalled { background: linear-gradient(90deg, #d97706, #fbbf24); }
  .badge {
    font-size: 11px;
    font-weight: 700;
    padding: 2px 7px;
    border-radius: 5px;
    text-transform: uppercase;
  }
  .st-running { background: rgba(56, 189, 248, 0.16); color: var(--accent); }
  .st-done { background: rgba(52, 211, 153, 0.16); color: var(--green); }
  .st-failed { background: rgba(248, 113, 113, 0.16); color: var(--red); }
  .st-pending { background: rgba(139, 155, 180, 0.16); color: var(--muted); }
  .st-skipped, .st-cancelled { background: rgba(251, 191, 36, 0.14); color: var(--yellow); }
  .st-stalled { background: rgba(251, 191, 36, 0.22); color: var(--yellow); }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th, td {
    padding: 9px 14px;
    border-bottom: 1px solid rgba(37, 49, 71, 0.55);
    text-align: left;
    vertical-align: middle;
  }
  th {
    color: var(--muted);
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.4px;
    font-weight: 600;
  }
  tr:last-child td { border-bottom: none; }
  .sub-bar-wrap {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 170px;
  }
  .sub-bar-wrap .bar-track { flex: 1; height: 7px; }
  .num { font-variant-numeric: tabular-nums; white-space: nowrap; }
  .msg-cell { color: var(--muted); max-width: 340px; word-break: break-word; }
</style>
</head>
<body>
<header>
  <div class="brand">
    <span class="logo">tprog</span>
    <div class="stats" id="stats"></div>
  </div>
  <div class="controls">
    <div id="agentFilters" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
    <div id="statusFilters" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
    <input class="search-input" id="searchInput" type="search" placeholder="搜索任务 / 子任务..." autocomplete="off" />
    <button class="pill" id="archiveDoneBtn">归档已完成</button>
    <button class="pill" id="toggleAllBtn">显示已归档</button>
    <span class="live-dot" id="liveStatus">● SSE 实时连接</span>
  </div>
</header>
<main id="app"></main>

<script>
const state = {
  tasks: [],
  agent: 'all',
  status: 'all',
  query: '',
  showAll: false,
  readOnly: false,
  collapseOverrides: new Map(),
  lastAppHtml: '',
  pendingRender: false,
  filtersInitialized: false,
};

function escapeHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function fmtDur(sec) {
  if (sec === null || sec === undefined) return '--';
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return m + 'm' + String(r).padStart(2, '0') + 's';
  const h = Math.floor(m / 60), rm = m % 60;
  if (h < 24) return h + 'h' + String(rm).padStart(2, '0') + 'm';
  const d = Math.floor(h / 24), rh = h % 24;
  return d + 'd' + String(rh).padStart(2, '0') + 'h';
}

function fmtNum(v) {
  const n = Number(v || 0);
  return Math.abs(n - Math.round(n)) < 1e-6 ? String(Math.round(n)) : n.toFixed(2).replace(/\.?0+$/, '');
}

function fmtAge(sec) {
  return sec < 2 ? 'now' : fmtDur(sec) + ' ago';
}

function barClass(status, stalled) {
  if (stalled) return 'stalled';
  if (status === 'done') return 'done';
  if (status === 'failed') return 'failed';
  return '';
}

function isTerminalSub(status) {
  return status === 'done' || status === 'failed' || status === 'skipped' || status === 'cancelled';
}

function initFilters() {
  if (state.filtersInitialized) return;
  const agents = ['all', 'agy', 'codex', 'claude', 'opencode', 'copilot', 'cli'];
  const aWrap = document.getElementById('agentFilters');
  aWrap.innerHTML = agents.map(a =>
    `<button class="pill" data-agent="${a}">${a === 'all' ? '全部 Agent' : a}</button>`
  ).join('');
  aWrap.querySelectorAll('button').forEach(btn => {
    btn.onclick = () => { state.agent = btn.dataset.agent; render(true); };
  });

  const statuses = [
    ['all', '全部状态'],
    ['running', '运行中'],
    ['done', '已完成'],
    ['failed', '失败'],
  ];
  const sWrap = document.getElementById('statusFilters');
  sWrap.innerHTML = statuses.map(([k, lbl]) =>
    `<button class="pill" data-status="${k}">${lbl}</button>`
  ).join('');
  sWrap.querySelectorAll('button').forEach(btn => {
    btn.onclick = () => { state.status = btn.dataset.status; render(true); };
  });

  const searchInput = document.getElementById('searchInput');
  searchInput.addEventListener('input', () => {
    state.query = searchInput.value.trim().toLowerCase();
    render(true);
  });

  document.getElementById('archiveDoneBtn').onclick = archiveDoneTasks;
  document.getElementById('toggleAllBtn').onclick = () => {
    state.showAll = !state.showAll;
    render(true);
  };
  state.filtersInitialized = true;
}

function syncFilterButtons() {
  initFilters();
  document.querySelectorAll('#agentFilters button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.agent === state.agent);
  });
  document.querySelectorAll('#statusFilters button').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.status === state.status);
  });
  const toggleBtn = document.getElementById('toggleAllBtn');
  toggleBtn.className = 'pill ' + (state.showAll ? 'active' : '');
  toggleBtn.textContent = state.showAll ? '隐藏已归档' : '显示已归档';
  const archDoneBtn = document.getElementById('archiveDoneBtn');
  archDoneBtn.style.display = state.readOnly ? 'none' : '';
}

function matchesQuery(t, q) {
  if (!q) return true;
  if ([t.title, t.id, t.cwd, t.message, t.agent].some(v => String(v ?? '').toLowerCase().includes(q))) {
    return true;
  }
  return (t.subtasks || []).some(s =>
    [s.title, s.sub_id, s.message].some(v => String(v ?? '').toLowerCase().includes(q))
  );
}

function isCardCollapsed(t, hasRunningVisible) {
  if (state.collapseOverrides.has(t.id)) {
    return state.collapseOverrides.get(t.id);
  }
  return hasRunningVisible && (t.status === 'done' || Boolean(t.archived));
}

function render(force = false) {
  syncFilterButtons();
  const visible = state.tasks.filter(t => {
    if (!state.showAll && t.archived) return false;
    if (state.agent !== 'all' && t.agent !== state.agent) return false;
    if (state.status !== 'all' && t.status !== state.status) return false;
    if (!matchesQuery(t, state.query)) return false;
    return true;
  });

  const runCnt = visible.filter(t => t.status === 'running').length;
  const doneCnt = visible.filter(t => t.status === 'done').length;
  const failCnt = visible.filter(t => t.status === 'failed').length;
  document.getElementById('stats').innerHTML =
    `<span>运行中 <b>${runCnt}</b></span><span>已完成 <b>${doneCnt}</b></span><span>失败 <b>${failCnt}</b></span><span>总计 <b>${visible.length}</b></span>`;

  const app = document.getElementById('app');
  if (!force) {
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.anchorNode && app.contains(sel.anchorNode)) {
      state.pendingRender = true;
      return;
    }
  }
  state.pendingRender = false;

  const hasRunningVisible = runCnt > 0;
  let nextHtml = '';
  if (!visible.length) {
    nextHtml = `<div class="empty">暂无匹配的任务记录。在任意 Agent 会话中运行 <code>tprog init ...</code> 或 <code>tprog new ...</code> 即可实时出现在此处。</div>`;
  } else {
    nextHtml = visible.map(t => {
      const proj = t.cwd ? t.cwd.split('/').filter(Boolean).pop() : '-';
      const stLabel = t.stalled ? 'STALL' : t.status;
      const stCls = t.stalled ? 'st-stalled' : ('st-' + t.status);
      const collapsed = isCardCollapsed(t, hasRunningVisible);
      const subsHtml = collapsed ? '' : ((t.subtasks && t.subtasks.length) ? `
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>子任务</th>
            <th>进度</th>
            <th>数量</th>
            <th>速率</th>
            <th>耗时</th>
            <th>ETA</th>
            <th>状态</th>
            <th>心跳</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          ${t.subtasks.map((s, idx) => {
            const sstCls = s.stalled ? 'st-stalled' : ('st-' + s.status);
            const sstLbl = s.stalled ? 'STALL' : s.status;
            const rateStr = s.rate_pct_sec ? (s.rate_pct_sec.toFixed(2) + '%/s') : '--';
            const unit = s.unit ? (' ' + escapeHtml(s.unit)) : '';
            const isTerm = isTerminalSub(s.status);
            const elapStr = s.started_at != null ? fmtDur(s.elapsed_sec) : '--';
            const etaStr = isTerm ? '--' : fmtDur(s.eta_sec);
            const hbStr = isTerm ? '--' : fmtAge(s.age_sec);
            return `<tr>
              <td class="num">${idx + 1}</td>
              <td><b>${escapeHtml(s.title)}</b> <span class="task-id">(${escapeHtml(s.sub_id)})</span></td>
              <td>
                <div class="sub-bar-wrap">
                  <div class="bar-track"><div class="bar-fill ${barClass(s.status, s.stalled)}" style="width:${Number(s.pct).toFixed(2)}%"></div></div>
                  <span class="num"><b>${Number(s.pct).toFixed(1)}%</b></span>
                </div>
              </td>
              <td class="num">${fmtNum(s.done)} / ${fmtNum(s.total)}${unit}</td>
              <td class="num">${rateStr}</td>
              <td class="num sub-elap">${elapStr}</td>
              <td class="num">${etaStr}</td>
              <td><span class="badge ${sstCls}">${escapeHtml(sstLbl)}</span></td>
              <td class="num">${hbStr}</td>
              <td class="msg-cell">${escapeHtml(s.message)}</td>
            </tr>`;
          }).join('')}
        </tbody>
      </table>
    ` : `<div style="padding:14px 18px;color:var(--muted);font-size:13px;">尚无子任务</div>`);

      return `<section class="card ${t.stalled ? 'stalled' : ''}">
      <div class="card-head">
        <div>
          <div class="title-row">
            <button class="toggle-btn" data-action="toggle" data-task-id="${escapeHtml(t.id)}" title="${collapsed ? '展开子任务' : '折叠子任务'}">${collapsed ? '▸' : '▾'}</button>
            <span class="agent-tag agent-${escapeHtml(t.agent)}">${escapeHtml(t.agent)}</span>
            <span class="task-title">${escapeHtml(t.title)}</span>
            <span class="badge ${stCls}">${escapeHtml(stLabel)}</span>
            ${t.archived ? '<span class="badge st-pending">ARCHIVED</span>' : ''}
            <span class="task-id">${escapeHtml(t.id)}</span>
          </div>
          <div class="meta-row">
            <span>目录: <b>${escapeHtml(proj)}</b></span>
            <span>子任务: <b>${t.done_count}/${t.total_subtasks}</b></span>
            <span>已耗时: <b>${fmtDur(t.elapsed_sec)}</b></span>
            <span>预计剩余 ETA: <b>${fmtDur(t.eta_sec)}</b></span>
            <span>最近更新: <b>${fmtAge(t.age_sec)}</b></span>
            ${t.message ? `<span>备注: ${escapeHtml(t.message)}</span>` : ''}
          </div>
        </div>
        <div class="right-box">
          <div class="big-pct">${Number(t.pct).toFixed(1)}%</div>
          ${(!state.readOnly && !t.archived) ? `<button class="btn-sm" data-action="archive" data-task-id="${escapeHtml(t.id)}">归档</button>` : ''}
          ${(!state.readOnly && t.archived) ? `<button class="btn-sm" data-action="unarchive" data-task-id="${escapeHtml(t.id)}">取消归档</button>` : ''}
          ${!state.readOnly ? `<button class="btn-sm btn-del" data-action="delete" data-task-id="${escapeHtml(t.id)}">删除</button>` : ''}
        </div>
      </div>
      <div class="bar-track card-bar"><div class="bar-fill ${barClass(t.status, t.stalled)}" style="width:${Number(t.pct).toFixed(2)}%"></div></div>
      ${subsHtml}
    </section>`;
    }).join('');
  }

  if (nextHtml !== state.lastAppHtml) {
    app.innerHTML = nextHtml;
    state.lastAppHtml = nextHtml;
  }
}

async function refreshOnce() {
  const res = await fetch('/api/tasks?all=1');
  if (res.ok) {
    const data = await res.json();
    state.tasks = data.tasks || [];
    state.readOnly = Boolean(data.read_only);
    render();
  }
}

async function archiveTask(id) {
  await fetch('/api/tasks/' + encodeURIComponent(id) + '/archive', { method: 'POST' });
  await refreshOnce();
}

async function unarchiveTask(id) {
  await fetch('/api/tasks/' + encodeURIComponent(id) + '/unarchive', { method: 'POST' });
  await refreshOnce();
}

async function archiveDoneTasks() {
  await fetch('/api/tasks/archive-done', { method: 'POST' });
  await refreshOnce();
}

async function deleteTask(id) {
  if (!window.confirm('确认永久删除任务 ' + id + ' ？')) return;
  await fetch('/api/tasks/' + encodeURIComponent(id), { method: 'DELETE' });
  await refreshOnce();
}

document.getElementById('app').addEventListener('click', (ev) => {
  const btn = ev.target.closest('button[data-action][data-task-id]');
  if (!btn) return;
  const id = btn.dataset.taskId;
  if (!id) return;
  if (btn.dataset.action === 'toggle') {
    const hasRunningVisible = state.tasks.some(t => (state.showAll || !t.archived) && (state.agent === 'all' || t.agent === state.agent) && (state.status === 'all' || t.status === state.status) && matchesQuery(t, state.query) && t.status === 'running');
    const target = state.tasks.find(t => t.id === id);
    if (!target) return;
    const currentlyCollapsed = isCardCollapsed(target, hasRunningVisible);
    state.collapseOverrides.set(id, !currentlyCollapsed);
    render(true);
    return;
  }
  if (state.readOnly) return;
  if (btn.dataset.action === 'archive') {
    archiveTask(id);
  } else if (btn.dataset.action === 'unarchive') {
    unarchiveTask(id);
  } else if (btn.dataset.action === 'delete') {
    deleteTask(id);
  }
});

document.addEventListener('selectionchange', () => {
  if (!state.pendingRender) return;
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) {
    render(true);
  }
});

function connectStream() {
  const dot = document.getElementById('liveStatus');
  const es = new EventSource('/api/stream?all=1');
  es.onopen = () => {
    dot.textContent = '● SSE 实时连接';
    dot.classList.remove('offline');
  };
  es.onmessage = (ev) => {
    try {
      const payload = JSON.parse(ev.data);
      state.tasks = payload.tasks || [];
      if (Object.prototype.hasOwnProperty.call(payload, 'read_only')) {
        state.readOnly = Boolean(payload.read_only);
      }
      render();
    } catch (_) {}
  };
  es.onerror = () => {
    dot.textContent = '○ 重连中...';
    dot.classList.add('offline');
  };
}

refreshOnce();
connectStream();
</script>
</body>
</html>
"""


def _sse_signature(tasks: list[dict[str, Any]]) -> tuple[Any, ...]:
    """Return a lightweight structural signature ignoring sub-second clock jitter."""
    return tuple(
        (
            t["id"],
            t["status"],
            t["archived"],
            t["updated_at"],
            t["stalled"],
            t["pct"],
            tuple(
                (s["sub_id"], s["status"], s["updated_at"], s["stalled"], s["pct"], s["message"])
                for s in t["subtasks"]
            ),
        )
        for t in tasks
    )


class TprogHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: Any,
        db_path: Path,
        stall_sec: float,
        *,
        read_only: bool = False,
    ):
        self.db_path = db_path
        self.stall_sec = stall_sec
        self.read_only = read_only
        self.stop_event = threading.Event()
        super().__init__(server_address, RequestHandlerClass)


class TprogRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        srv: TprogHTTPServer = self.server  # type: ignore[assignment]

        if parsed.path in ("/", "/index.html"):
            self._send_html(WEB_HTML)
            return

        if parsed.path == "/api/tasks":
            include_all = qs.get("all", ["0"])[0] in ("1", "true", "yes")
            agent = qs.get("agent", ["all"])[0]
            conn = connect_db(srv.db_path)
            try:
                tasks = fetch_tasks(conn, include_archived=include_all, agent_filter=agent, stall_sec=srv.stall_sec)
            finally:
                conn.close()
            self._send_json(200, {"tasks": tasks, "ts": now_ts(), "read_only": srv.read_only})
            return

        if parsed.path.startswith("/api/tasks/"):
            task_id = urllib.parse.unquote(parsed.path[len("/api/tasks/"):]).strip("/")
            if not task_id or "/" in task_id:
                self._send_json(404, {"error": "Not found"})
                return
            conn = connect_db(srv.db_path)
            try:
                task = fetch_task(conn, task_id, stall_sec=srv.stall_sec)
            finally:
                conn.close()
            if not task:
                self._send_json(404, {"error": "Task not found"})
                return
            self._send_json(200, {"task": task})
            return

        if parsed.path == "/api/stream":
            include_all = qs.get("all", ["1"])[0] in ("1", "true", "yes")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            last_sig: tuple[Any, ...] | None = None
            last_push = 0.0
            conn = connect_db(srv.db_path)
            try:
                while not srv.stop_event.is_set():
                    tasks = fetch_tasks(conn, include_archived=include_all, stall_sec=srv.stall_sec)
                    has_running = any(t["status"] == "running" for t in tasks)
                    sig = _sse_signature(tasks)
                    now_m = time.monotonic()
                    should_push = (
                        last_sig is None
                        or sig != last_sig
                        or (has_running and (now_m - last_push) >= 1.0)
                        or ((not has_running) and (now_m - last_push) >= 15.0)
                    )
                    if should_push:
                        body = json.dumps({"tasks": tasks, "read_only": srv.read_only}, ensure_ascii=False)
                        frame = f"data: {body}\n\n".encode("utf-8")
                        self.wfile.write(frame)
                        self.wfile.flush()
                        last_sig = sig
                        last_push = now_m
                    srv.stop_event.wait(0.8)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                conn.close()
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        srv: TprogHTTPServer = self.server  # type: ignore[assignment]
        if srv.read_only:
            self._send_json(403, {"error": "Read-only mode"})
            return
        if parsed.path == "/api/tasks/archive-done":
            conn = connect_db(srv.db_path)
            try:
                cnt = archive_tasks(conn, done_only=True)
            finally:
                conn.close()
            self._send_json(200, {"archived": cnt})
            return
        if parsed.path.startswith("/api/tasks/") and parsed.path.endswith("/archive"):
            task_id = urllib.parse.unquote(parsed.path[len("/api/tasks/"):-len("/archive")]).strip("/")
            conn = connect_db(srv.db_path)
            try:
                cnt = archive_tasks(conn, task_id=task_id)
            finally:
                conn.close()
            self._send_json(200, {"archived": cnt})
            return
        if parsed.path.startswith("/api/tasks/") and parsed.path.endswith("/unarchive"):
            task_id = urllib.parse.unquote(parsed.path[len("/api/tasks/"):-len("/unarchive")]).strip("/")
            conn = connect_db(srv.db_path)
            try:
                cnt = unarchive_task(conn, task_id)
            finally:
                conn.close()
            self._send_json(200, {"unarchived": cnt})
            return
        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        srv: TprogHTTPServer = self.server  # type: ignore[assignment]
        if srv.read_only:
            self._send_json(403, {"error": "Read-only mode"})
            return
        if parsed.path.startswith("/api/tasks/"):
            task_id = urllib.parse.unquote(parsed.path[len("/api/tasks/"):]).strip("/")
            if not task_id or "/" in task_id:
                self._send_json(404, {"error": "Not found"})
                return
            conn = connect_db(srv.db_path)
            try:
                cnt = delete_task(conn, task_id)
            finally:
                conn.close()
            self._send_json(200, {"deleted": cnt})
            return
        self._send_json(404, {"error": "Not found"})


def _wait_port_open(
    host: str,
    port: int,
    timeout: float = 4.0,
    proc: subprocess.Popen[bytes] | None = None,
) -> bool:
    check_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with socket.create_connection((check_host, port), timeout=0.3):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def _stop_web_process(db_path: Path) -> tuple[bool, int | None]:
    info = read_web_info(db_path)
    if not info:
        return False, None
    pid = int(info["pid"])
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
            time.sleep(0.1)
        except ProcessLookupError:
            break
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    get_pid_file(db_path).unlink(missing_ok=True)
    return True, pid


def run_web(
    db_path: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 18790,
    bg: bool = False,
    restart: bool = False,
    stop: bool = False,
    status: bool = False,
    stall_sec: float = 300.0,
    read_only: bool = False,
) -> int:
    if stop:
        stopped, pid = _stop_web_process(db_path)
        if not stopped:
            print("tprog web is not running.")
        else:
            print(f"Stopped tprog web (pid={pid}).")
        return 0

    if restart:
        stopped, pid = _stop_web_process(db_path)
        if stopped:
            print(f"Stopped tprog web (pid={pid}).")
        bg = True

    if status:
        info = read_web_info(db_path)
        if not info:
            print("tprog web: stopped")
            return 1
        print(f"tprog web: running (pid={info['pid']}) -> http://{info['host']}:{info['port']}")
        return 0

    if host in ("0.0.0.0", "::") and not read_only:
        print(
            "Warning: tprog web mutations (archive/delete) have no authentication on LAN; "
            "pass --read-only for view-only access.",
            file=sys.stderr,
        )

    if bg:
        existing = read_web_info(db_path)
        if existing:
            print(f"tprog web already running (pid={existing['pid']}) -> http://{existing['host']}:{existing['port']}")
            return 0
        log_file = get_log_file(db_path)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env["TPROG_DB"] = str(db_path)
        cmd = [
            sys.executable,
            "-m",
            "tprog",
            "web",
            "--host",
            host,
            "--port",
            str(port),
            "--stall-sec",
            str(stall_sec),
        ]
        if read_only:
            cmd.append("--read-only")
        with open(log_file, "ab") as lf:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=lf,
                stderr=lf,
                start_new_session=True,
                env=env,
            )
        if _wait_port_open(host, port, timeout=4.0, proc=proc):
            pid_deadline = time.monotonic() + 1.0
            while time.monotonic() < pid_deadline:
                if proc.poll() is not None:
                    break
                info = read_web_info(db_path)
                if info and int(info.get("pid", -1)) == proc.pid:
                    print(f"tprog web started (pid={proc.pid}) -> http://{host}:{port}")
                    return 0
                time.sleep(0.05)
            if proc.poll() is None:
                print(f"tprog web started (pid={proc.pid}) -> http://{host}:{port}")
                return 0
        print(f"tprog web failed to listen on {host}:{port}; check {log_file}", file=sys.stderr)
        return 1

    # Foreground server
    connect_db(db_path).close()
    srv = TprogHTTPServer((host, port), TprogRequestHandler, db_path, stall_sec, read_only=read_only)
    write_web_info(db_path, os.getpid(), host, port)

    def _handle_sig(_signum: int, _frame: Any) -> None:
        srv.stop_event.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    mode_lbl = " [read-only]" if read_only else ""
    print(f"tprog web listening at http://{host}:{port}{mode_lbl} (db={db_path})", flush=True)
    try:
        srv.serve_forever(poll_interval=0.4)
    finally:
        srv.stop_event.set()
        srv.server_close()
        try:
            chk_conn = connect_db(db_path)
            try:
                _checkpoint_wal(chk_conn)
            finally:
                chk_conn.close()
        except sqlite3.Error:
            pass
        pid_file = get_pid_file(db_path)
        info = None
        if pid_file.exists():
            try:
                info = json.loads(pid_file.read_text(encoding="utf-8"))
            except Exception:
                info = None
        if info and info.get("pid") == os.getpid():
            pid_file.unlink(missing_ok=True)
    return 0


# ---------------- Skill Installation ----------------

DEFAULT_AGENT_SKILL_PARENTS = (".claude", ".codex", ".copilot", ".opencode")


def _load_bundled_skill() -> str:
    return importlib.resources.files("tprog").joinpath("data/SKILL.md").read_text(encoding="utf-8")


def install_skill(
    *,
    dest: str | Path | None = None,
    link_dirs: list[str] | None = None,
    force: bool = False,
) -> int:
    import shutil

    dest_dir = Path(dest).expanduser() if dest else (Path.home() / ".agents" / "skills" / "task-progress")
    if dest_dir.exists() or dest_dir.is_symlink():
        if dest_dir.is_symlink() or not dest_dir.is_dir():
            if not force:
                print(
                    f"Error: destination '{dest_dir}' exists and is not a directory (pass --force to replace).",
                    file=sys.stderr,
                )
                return 1
            if dest_dir.is_symlink() or dest_dir.is_file():
                dest_dir.unlink()
            else:
                shutil.rmtree(dest_dir)

    dest_dir.mkdir(parents=True, exist_ok=True)
    skill_file = dest_dir / "SKILL.md"
    if skill_file.exists() or skill_file.is_symlink():
        if skill_file.is_symlink() or skill_file.is_dir():
            if not force:
                print(
                    f"Error: '{skill_file}' exists as non-regular file (pass --force to replace).",
                    file=sys.stderr,
                )
                return 1
            if skill_file.is_dir() and not skill_file.is_symlink():
                shutil.rmtree(skill_file)
            else:
                skill_file.unlink()
    skill_file.write_text(_load_bundled_skill(), encoding="utf-8")
    print(f"Installed skill -> {skill_file}")

    resolved_dest = dest_dir.resolve()
    roots: list[Path] = []
    if link_dirs:
        for raw in link_dirs:
            for item in raw.split(","):
                cleaned = item.strip()
                if cleaned:
                    roots.append(Path(cleaned).expanduser())
    else:
        for parent_name in DEFAULT_AGENT_SKILL_PARENTS:
            parent_dir = Path.home() / parent_name
            if parent_dir.is_dir():
                roots.append(parent_dir / "skills")

    seen: set[Path] = set()
    for root in roots:
        root_resolved = root.expanduser()
        if root_resolved in seen:
            continue
        seen.add(root_resolved)
        link_path = root_resolved / "task-progress"
        if link_path.resolve(strict=False) == resolved_dest and not link_path.is_symlink():
            continue
        if link_path == dest_dir:
            continue
        root_resolved.mkdir(parents=True, exist_ok=True)
        if link_path.exists() or link_path.is_symlink():
            if link_path.is_symlink():
                link_path.unlink()
            elif force:
                if link_path.is_dir():
                    shutil.rmtree(link_path)
                else:
                    link_path.unlink()
            else:
                print(f"Skipped existing non-symlink {link_path} (pass --force to overwrite)", file=sys.stderr)
                continue
        os.symlink(resolved_dest, link_path)
        print(f"Linked {link_path} -> {resolved_dest}")
    return 0


# ---------------- CLI Entrypoint ----------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tprog", description="Cross-agent continuous task progress & ETA tracker")
    p.add_argument("-V", "--version", action="version", version=f"%(prog)s {VERSION}")
    p.add_argument("--db", help="Override SQLite DB path (default: ~/.local/share/tprog/state.db or $TPROG_DB)")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_new = sub.add_parser("new", help="Create or update a parent session task")
    p_new.add_argument("task_id", nargs="?", help="Optional task ID (auto-generated if omitted)")
    p_new.add_argument("--title", required=True, help="Task title")
    p_new.add_argument("--agent", help="Agent name (auto-detected if omitted)")
    p_new.add_argument("--session", default="", help="Optional session identifier")
    p_new.add_argument("--cwd", help="Working directory (default: current directory)")
    p_new.add_argument("--msg", default="", help="Optional message")
    p_new.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")

    p_init = sub.add_parser("init", help="Create a parent task and its subtasks in one call")
    p_init.add_argument("task_id", help="Task ID")
    p_init.add_argument("--title", required=True, help="Task title")
    p_init.add_argument("--subs", required=True, help="JSON array of subtasks [{id,title,total,weight,unit}]")
    p_init.add_argument("--agent", help="Agent name")
    p_init.add_argument("--session", default="", help="Optional session identifier")
    p_init.add_argument("--cwd", help="Working directory")
    p_init.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")

    p_sub = sub.add_parser("sub", help="Add or update a subtask definition")
    p_sub.add_argument("task_id", help="Parent task ID")
    p_sub.add_argument("sub_id", help="Subtask ID")
    p_sub.add_argument("--title", help="Subtask title")
    p_sub.add_argument("--total", type=float, default=None, help="Total units (default: 100)")
    p_sub.add_argument("--weight", type=float, default=None, help="Weight in parent progress (default: 1)")
    p_sub.add_argument("--unit", default=None, help="Unit label (e.g. files, frames, items)")
    p_sub.add_argument("--order", type=int, default=None, help="Sort order")

    p_set = sub.add_parser("set", help="Update subtask continuous progress")
    p_set.add_argument("task_id", help="Parent task ID")
    p_set.add_argument("sub_id", help="Subtask ID")
    grp = p_set.add_mutually_exclusive_group()
    grp.add_argument("--done", type=float, help="Completed unit count")
    grp.add_argument("--inc", type=float, help="Increment completed count atomically")
    grp.add_argument("--pct", type=float, help="Direct percentage (0-100)")
    p_set.add_argument("--total", type=float, help="Override total units")
    p_set.add_argument("--status", choices=sorted(VALID_SUBTASK_STATUSES), help="Explicit status")
    p_set.add_argument("--msg", help="Status message")
    p_set.add_argument("--title", help="Update subtask title")
    p_set.add_argument("--unit", help="Update unit label")
    p_set.add_argument("--weight", type=float, help="Update weight")
    p_set.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output")

    p_done = sub.add_parser("done", help="Mark task or subtask as done")
    p_done.add_argument("task_id")
    p_done.add_argument("sub_id", nargs="?")
    p_done.add_argument("--msg")

    p_fail = sub.add_parser("fail", help="Mark task or subtask as failed")
    p_fail.add_argument("task_id")
    p_fail.add_argument("sub_id", nargs="?")
    p_fail.add_argument("--msg")

    p_cancel = sub.add_parser("cancel", help="Mark task or subtask as cancelled")
    p_cancel.add_argument("task_id")
    p_cancel.add_argument("sub_id", nargs="?")
    p_cancel.add_argument("--msg")

    p_ls = sub.add_parser("ls", help="List tasks")
    p_ls.add_argument("--all", action="store_true", dest="show_all", help="Include archived tasks")
    p_ls.add_argument("--agent", help="Filter by agent")
    p_ls.add_argument("--status", choices=sorted(VALID_TASK_STATUSES), help="Filter by status")
    p_ls.add_argument("--stall-sec", type=float, default=300.0)
    p_ls.add_argument("--json", action="store_true", dest="as_json")

    p_show = sub.add_parser("show", help="Show single task details and subtasks")
    p_show.add_argument("task_id")
    p_show.add_argument("--stall-sec", type=float, default=300.0)
    p_show.add_argument("--json", action="store_true", dest="as_json")

    p_arch = sub.add_parser("archive", help="Archive task(s)")
    p_arch.add_argument("task_id", nargs="?")
    p_arch.add_argument("--done", action="store_true", help="Archive all completed/failed/cancelled tasks")

    p_unarch = sub.add_parser("unarchive", help="Restore an archived task")
    p_unarch.add_argument("task_id")

    p_rm = sub.add_parser("rm", help="Delete a task permanently")
    p_rm.add_argument("task_id")

    p_tui = sub.add_parser("tui", help="Open interactive terminal dashboard")
    p_tui.add_argument("--task", dest="task_id", help="Focus specific task ID")
    p_tui.add_argument("--all", action="store_true", dest="show_all", help="Include archived tasks")
    p_tui.add_argument("--interval", type=float, default=0.5, help="Refresh interval seconds")
    p_tui.add_argument("--stall-sec", type=float, default=300.0, help="Stall threshold seconds")
    p_tui.add_argument("--once", action="store_true", help="Print a single snapshot and exit")

    p_web = sub.add_parser("web", help="Run or manage the Web SSE dashboard")
    p_web.add_argument("--host", default="127.0.0.1")
    p_web.add_argument("--port", type=int, default=18790)
    p_web.add_argument("--bg", action="store_true", help="Run detached in background")
    p_web.add_argument("--restart", action="store_true", help="Restart background web server")
    p_web.add_argument("--stop", action="store_true", help="Stop background web server")
    p_web.add_argument("--status", action="store_true", help="Check background web server status")
    p_web.add_argument("--stall-sec", type=float, default=300.0)
    p_web.add_argument("--read-only", action="store_true", help="Disable archive/delete endpoints in the Web UI")

    p_skill = sub.add_parser("install-skill", help="Install bundled task-progress SKILL.md for coding agents")
    p_skill.add_argument(
        "--dest",
        help="Destination directory for SKILL.md (default: ~/.agents/skills/task-progress)",
    )
    p_skill.add_argument(
        "--link-dirs",
        action="append",
        help="Extra agent skill root directories to symlink into (repeatable or comma-separated)",
    )
    p_skill.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing non-symlink target if present",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "install-skill":
        return install_skill(dest=args.dest, link_dirs=args.link_dirs, force=args.force)

    db_path = get_db_path(args.db)

    if args.cmd == "tui":
        return run_tui(
            db_path,
            task_id=args.task_id,
            show_all=args.show_all,
            interval=args.interval,
            stall_sec=args.stall_sec,
            once=args.once,
        )

    if args.cmd == "web":
        return run_web(
            db_path,
            host=args.host,
            port=args.port,
            bg=args.bg,
            restart=args.restart,
            stop=args.stop,
            status=args.status,
            stall_sec=args.stall_sec,
            read_only=args.read_only,
        )

    conn = connect_db(db_path)
    try:
        if args.cmd == "new":
            tid = create_or_update_task(
                conn,
                args.task_id,
                args.title,
                agent=args.agent,
                session_id=args.session,
                cwd=args.cwd,
                message=args.msg,
            )
            if args.as_json:
                print(json.dumps(fetch_task(conn, tid), ensure_ascii=False))
            else:
                print(tid)
            return 0

        if args.cmd == "init":
            subs = json.loads(args.subs)
            if not isinstance(subs, list):
                raise ValueError("--subs must be a JSON array")
            tid = init_task(
                conn,
                args.task_id,
                args.title,
                subs,
                agent=args.agent,
                session_id=args.session,
                cwd=args.cwd,
            )
            if args.as_json:
                print(json.dumps(fetch_task(conn, tid), ensure_ascii=False))
            else:
                print(tid)
            return 0

        if args.cmd == "sub":
            upsert_subtask(
                conn,
                args.task_id,
                args.sub_id,
                title=args.title,
                total=args.total,
                weight=args.weight,
                unit=args.unit,
                order=args.order,
                auto_create_task=True,
            )
            return 0

        if args.cmd == "set":
            row = update_subtask(
                conn,
                args.task_id,
                args.sub_id,
                done=args.done,
                inc=args.inc,
                pct=args.pct,
                total=args.total,
                status=args.status,
                msg=args.msg,
                title=args.title,
                unit=args.unit,
                weight=args.weight,
            )
            if args.as_json:
                print(json.dumps(row, ensure_ascii=False))
            return 0

        if args.cmd == "done":
            mark_task_terminal(conn, args.task_id, "done", sub_id=args.sub_id, msg=args.msg)
            return 0

        if args.cmd == "fail":
            mark_task_terminal(conn, args.task_id, "failed", sub_id=args.sub_id, msg=args.msg)
            return 0

        if args.cmd == "cancel":
            mark_task_terminal(conn, args.task_id, "cancelled", sub_id=args.sub_id, msg=args.msg)
            return 0

        if args.cmd == "ls":
            tasks = fetch_tasks(
                conn,
                include_archived=args.show_all,
                agent_filter=args.agent,
                status_filter=args.status,
                stall_sec=args.stall_sec,
            )
            if args.as_json:
                print(json.dumps({"tasks": tasks}, ensure_ascii=False, indent=2))
            else:
                print(render_plain_snapshot(tasks, 0 if tasks else -1))
            return 0

        if args.cmd == "show":
            task = fetch_task(conn, args.task_id, stall_sec=args.stall_sec)
            if not task:
                print(f"Task '{args.task_id}' not found", file=sys.stderr)
                return 1
            if args.as_json:
                print(json.dumps(task, ensure_ascii=False, indent=2))
            else:
                print(render_plain_snapshot([task], 0))
            return 0

        if args.cmd == "archive":
            if not args.task_id and not args.done:
                print("Specify <task_id> or --done", file=sys.stderr)
                return 1
            cnt = archive_tasks(conn, task_id=args.task_id, done_only=args.done)
            print(f"Archived {cnt} task(s).")
            return 0

        if args.cmd == "unarchive":
            cnt = unarchive_task(conn, args.task_id)
            print(f"Unarchived {cnt} task(s).")
            return 0

        if args.cmd == "rm":
            cnt = delete_task(conn, args.task_id)
            print(f"Deleted {cnt} task(s).")
            return 0
    except (KeyError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
