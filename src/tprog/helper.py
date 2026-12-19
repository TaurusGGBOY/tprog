#!/usr/bin/env python3
"""Lightweight Python helper for reporting continuous subtask progress to tprog."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
import time
from typing import Any

from . import cli as tprog


class SubtaskReporter:
    """Throttled reporter bound to a single subtask in tprog."""

    def __init__(
        self,
        parent: "TaskProgress",
        sub_id: str,
        title: str | None = None,
        *,
        total: float = 100.0,
        weight: float = 1.0,
        unit: str = "",
        throttle_sec: float = 0.3,
    ) -> None:
        self._parent = parent
        self.sub_id = sub_id
        self.total = float(total)
        self.throttle_sec = float(throttle_sec)
        self._last_write_mono = 0.0
        self._pending_done: float | None = None
        self._pending_pct: float | None = None
        self._pending_total: float | None = None
        self._pending_inc: float = 0.0
        self._pending_msg: str | None = None
        tprog.upsert_subtask(
            parent.conn,
            parent.task_id,
            sub_id,
            title=title or sub_id,
            total=self.total,
            weight=weight,
            unit=unit,
            auto_create_task=True,
        )

    def update(
        self,
        done: float | None = None,
        *,
        inc: float | None = None,
        pct: float | None = None,
        total: float | None = None,
        status: str | None = None,
        msg: str | None = None,
        force: bool = False,
    ) -> bool:
        """Update progress, throttling high-frequency writes without losing updates."""
        if total is not None:
            self.total = float(total)

        now_m = time.monotonic()
        is_terminal_hint = (
            force
            or status is not None
            or (pct is not None and pct >= 100.0)
            or (done is not None and self.total > 0 and done >= self.total)
        )
        if not is_terminal_hint and (now_m - self._last_write_mono) < self.throttle_sec:
            if total is not None:
                self._pending_total = float(total)
            if done is not None:
                self._pending_done = float(done)
                self._pending_pct = None
                self._pending_inc = 0.0
            elif pct is not None:
                self._pending_pct = float(pct)
                self._pending_done = None
                self._pending_inc = 0.0
            elif inc is not None:
                if self._pending_done is not None:
                    self._pending_done += float(inc)
                else:
                    self._pending_inc += float(inc)
            if msg is not None:
                self._pending_msg = msg
            return False

        eff_total = float(total) if total is not None else self._pending_total
        eff_done: float | None = done
        eff_pct: float | None = pct
        eff_inc: float | None = inc

        if done is not None:
            eff_done = float(done)
            eff_pct = None
            eff_inc = None
        elif pct is not None:
            eff_pct = float(pct)
            eff_done = None
            eff_inc = None
        elif inc is not None:
            if self._pending_done is not None:
                eff_done = self._pending_done + float(inc)
                eff_inc = None
            else:
                eff_inc = float(inc) + self._pending_inc
        else:
            if self._pending_done is not None:
                eff_done = self._pending_done
            elif self._pending_pct is not None:
                eff_pct = self._pending_pct
            elif self._pending_inc != 0.0:
                eff_inc = self._pending_inc

        eff_msg = msg if msg is not None else self._pending_msg

        self._pending_done = None
        self._pending_pct = None
        self._pending_total = None
        self._pending_inc = 0.0
        self._pending_msg = None

        tprog.update_subtask(
            self._parent.conn,
            self._parent.task_id,
            self.sub_id,
            done=eff_done,
            inc=eff_inc,
            pct=eff_pct,
            total=eff_total,
            status=status,
            msg=eff_msg,
        )
        self._last_write_mono = now_m
        return True

    def flush(self) -> bool:
        """Flush any buffered progress/messages to SQLite immediately."""
        if (
            self._pending_done is None
            and self._pending_pct is None
            and self._pending_inc == 0.0
            and self._pending_total is None
            and self._pending_msg is None
        ):
            return False
        done_val = self._pending_done
        pct_val = self._pending_pct
        total_val = self._pending_total
        inc_val = self._pending_inc if self._pending_inc != 0.0 else None
        msg_val = self._pending_msg
        self._pending_done = None
        self._pending_pct = None
        self._pending_total = None
        self._pending_inc = 0.0
        self._pending_msg = None
        tprog.update_subtask(
            self._parent.conn,
            self._parent.task_id,
            self.sub_id,
            done=done_val,
            inc=inc_val,
            pct=pct_val,
            total=total_val,
            msg=msg_val,
        )
        self._last_write_mono = time.monotonic()
        return True

    def done(self, msg: str | None = None) -> None:
        self.flush()
        tprog.mark_task_terminal(
            self._parent.conn,
            self._parent.task_id,
            "done",
            sub_id=self.sub_id,
            msg=msg,
        )

    def fail(self, msg: str | None = None) -> None:
        self.flush()
        tprog.mark_task_terminal(
            self._parent.conn,
            self._parent.task_id,
            "failed",
            sub_id=self.sub_id,
            msg=msg,
        )


class TaskProgress:
    """Context manager / helper for reporting multi-subtask progress directly to SQLite."""

    def __init__(
        self,
        task_id: str,
        title: str | None = None,
        *,
        agent: str | None = None,
        cwd: str | None = None,
        db_path: str | Path | None = None,
        throttle_sec: float = 0.3,
    ) -> None:
        resolved_db = Path(db_path).expanduser() if db_path else tprog.get_db_path()
        self.db_path = resolved_db
        self.conn: sqlite3.Connection = tprog.connect_db(resolved_db)
        self.throttle_sec = float(throttle_sec)
        self._subtasks: list[SubtaskReporter] = []
        self.task_id = tprog.create_or_update_task(
            self.conn,
            task_id,
            title or task_id,
            agent=agent,
            cwd=cwd or os.getcwd(),
        )

    def subtask(
        self,
        sub_id: str,
        title: str | None = None,
        *,
        total: float = 100.0,
        weight: float = 1.0,
        unit: str = "",
        throttle_sec: float | None = None,
    ) -> SubtaskReporter:
        rep = SubtaskReporter(
            self,
            sub_id,
            title=title,
            total=total,
            weight=weight,
            unit=unit,
            throttle_sec=self.throttle_sec if throttle_sec is None else throttle_sec,
        )
        self._subtasks.append(rep)
        return rep

    def flush(self) -> None:
        for rep in self._subtasks:
            rep.flush()

    def done(self, msg: str | None = None) -> None:
        self.flush()
        tprog.mark_task_terminal(self.conn, self.task_id, "done", msg=msg)

    def fail(self, msg: str | None = None) -> None:
        self.flush()
        tprog.mark_task_terminal(self.conn, self.task_id, "failed", msg=msg)

    def close(self) -> None:
        if self.conn:
            try:
                self.flush()
            finally:
                self.conn.close()
                self.conn = None  # type: ignore[assignment]

    def __enter__(self) -> "TaskProgress":
        return self

    def __exit__(self, exc_type: Any, exc: Any, _tb: Any) -> None:
        try:
            self.flush()
            if exc is not None:
                self.fail(msg=str(exc)[:200])
        finally:
            self.close()
