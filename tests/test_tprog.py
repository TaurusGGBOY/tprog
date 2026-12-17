"""Automated tests for tprog CLI, TaskProgress helper, TUI snapshot, Web SSE, and skill installer."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from tprog import TaskProgress, __version__
from tprog import cli


def _run_cli(db_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tprog", "--db", str(db_path), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_cli_lifecycle_and_version(tmp_path: Path) -> None:
    db_path = tmp_path / "state.db"

    ver = subprocess.run(
        [sys.executable, "-m", "tprog", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert __version__ in ver.stdout

    subs_json = json.dumps(
        [
            {"id": "prep", "title": "Prepare", "total": 10, "weight": 1, "unit": "files"},
            {"id": "work", "title": "Process", "total": 100, "weight": 3, "unit": "items"},
        ]
    )
    res_init = _run_cli(db_path, "init", "job-1", "--title", "Pipeline", "--subs", subs_json, "--json")
    assert res_init.returncode == 0, res_init.stderr
    data = json.loads(res_init.stdout)
    assert data["id"] == "job-1"
    assert len(data["subtasks"]) == 2

    assert _run_cli(db_path, "sub", "job-1", "extra", "--title", "Extra", "--total", "4", "--weight", "1").returncode == 0
    assert _run_cli(db_path, "set", "job-1", "prep", "--done", "5", "--msg", "half").returncode == 0
    assert _run_cli(db_path, "set", "job-1", "work", "--inc", "25").returncode == 0
    assert _run_cli(db_path, "set", "job-1", "extra", "--pct", "50").returncode == 0

    res_show = _run_cli(db_path, "show", "job-1", "--json")
    assert res_show.returncode == 0
    shown = json.loads(res_show.stdout)
    # Weights: 1*(50%) + 3*(25%) + 1*(50%) = 175 / 5 = 35%
    assert shown["pct"] == pytest.approx(35.0, abs=0.05)

    assert _run_cli(db_path, "done", "job-1", "prep", "--msg", "prep ok").returncode == 0
    assert _run_cli(db_path, "fail", "job-1", "extra", "--msg", "boom").returncode == 0
    assert _run_cli(db_path, "done", "job-1", "--msg", "all done").returncode == 0

    res_ls = _run_cli(db_path, "ls", "--json")
    assert res_ls.returncode == 0
    listed = json.loads(res_ls.stdout)["tasks"]
    assert len(listed) == 1
    assert listed[0]["status"] == "done"
    assert listed[0]["pct"] == 100.0

    assert _run_cli(db_path, "archive", "--done").returncode == 0
    active_ls = json.loads(_run_cli(db_path, "ls", "--json").stdout)["tasks"]
    assert active_ls == []
    all_ls = json.loads(_run_cli(db_path, "ls", "--all", "--json").stdout)["tasks"]
    assert len(all_ls) == 1

    assert _run_cli(db_path, "rm", "job-1").returncode == 0
    after_rm = json.loads(_run_cli(db_path, "ls", "--all", "--json").stdout)["tasks"]
    assert after_rm == []


def test_weighted_progress_skipped_ema_and_stall(tmp_path: Path) -> None:
    db_path = tmp_path / "eta.db"
    conn = cli.connect_db(db_path)
    try:
        cli.create_or_update_task(conn, "t1", "Weighted Job", agent="codex")
        cli.upsert_subtask(conn, "t1", "s1", title="S1", total=100, weight=1)
        cli.upsert_subtask(conn, "t1", "s2", title="S2", total=100, weight=3)
        cli.upsert_subtask(conn, "t1", "s3", title="S3", total=100, weight=10)

        cli.update_subtask(conn, "t1", "s1", done=100, status="done")
        cli.update_subtask(conn, "t1", "s3", status="skipped")

        # Simulate elapsed progress on s2 to trigger EMA rate & ETA calculation
        cli.update_subtask(conn, "t1", "s2", done=20)
        past = time.time() - 2.0
        with cli.write_tx(conn):
            conn.execute(
                "UPDATE subtasks SET started_at = ?, last_progress_at = ?, updated_at = ? WHERE task_id = 't1' AND sub_id = 's2'",
                (past, past, past),
            )
        cli.update_subtask(conn, "t1", "s2", done=40)

        task = cli.fetch_task(conn, "t1", stall_sec=300.0)
        assert task is not None
        # s3 is skipped so excluded: (1*100 + 3*40) / (1 + 3) = 55.0%
        assert task["pct"] == pytest.approx(55.0, abs=0.05)
        s2 = next(s for s in task["subtasks"] if s["sub_id"] == "s2")
        assert s2["rate_pct_sec"] is not None and s2["rate_pct_sec"] > 0
        assert s2["eta_sec"] is not None and s2["eta_sec"] > 0
        assert task["stalled"] is False

        # Backdate timestamps to verify stall detection
        stale = time.time() - 600.0
        with cli.write_tx(conn):
            conn.execute("UPDATE tasks SET updated_at = ? WHERE id = 't1'", (stale,))
            conn.execute("UPDATE subtasks SET updated_at = ? WHERE task_id = 't1' AND sub_id = 's2'", (stale,))
        stalled_task = cli.fetch_task(conn, "t1", stall_sec=300.0)
        assert stalled_task is not None
        assert stalled_task["stalled"] is True
    finally:
        conn.close()


def test_multiprocess_concurrent_inc_is_atomic(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    assert _run_cli(
        db_path,
        "init",
        "conc-1",
        "--title",
        "Concurrent",
        "--subs",
        '[{"id":"work","title":"Work","total":60}]',
    ).returncode == 0

    worker_code = (
        "import sys\n"
        "from tprog import cli\n"
        "db = sys.argv[1]\n"
        "conn = cli.connect_db(cli.get_db_path(db))\n"
        "try:\n"
        "    for _ in range(10):\n"
        "        cli.update_subtask(conn, 'conc-1', 'work', inc=1)\n"
        "finally:\n"
        "    conn.close()\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", worker_code, str(db_path)])
        for _ in range(6)
    ]
    for p in procs:
        assert p.wait(timeout=20) == 0

    task = json.loads(_run_cli(db_path, "show", "conc-1", "--json").stdout)
    assert task["subtasks"][0]["done"] == pytest.approx(60.0)
    assert task["pct"] == pytest.approx(100.0)
    assert task["status"] == "done"


def test_helper_throttled_inc_accumulates_and_flushes(tmp_path: Path) -> None:
    db_path = tmp_path / "helper.db"
    with TaskProgress("helper-1", "Helper Job", db_path=db_path, throttle_sec=10.0) as tp:
        sub = tp.subtask("items", "Items", total=50, unit="items", throttle_sec=10.0)
        for i in range(1, 26):
            sub.update(inc=1, msg=f"item {i}")
        sub.flush()

        conn = cli.connect_db(db_path)
        try:
            task = cli.fetch_task(conn, "helper-1")
            assert task is not None
            assert task["subtasks"][0]["done"] == pytest.approx(25.0)
            assert task["subtasks"][0]["message"] == "item 25"
        finally:
            conn.close()

        # Also verify __exit__ flushes buffered increments automatically
        for i in range(26, 41):
            sub.update(inc=1, msg=f"item {i}")

    conn = cli.connect_db(db_path)
    try:
        task = cli.fetch_task(conn, "helper-1")
        assert task is not None
        assert task["subtasks"][0]["done"] == pytest.approx(40.0)
        assert task["subtasks"][0]["message"] == "item 40"
    finally:
        conn.close()


def _start_test_server(db_path: Path, *, read_only: bool = False) -> tuple[cli.TprogHTTPServer, threading.Thread, str]:
    cli.connect_db(db_path).close()
    srv = cli.TprogHTTPServer(("127.0.0.1", 0), cli.TprogRequestHandler, db_path, 300.0, read_only=read_only)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    host, port = srv.server_address[:2]
    return srv, thread, f"http://{host}:{port}"


def _stop_test_server(srv: cli.TprogHTTPServer, thread: threading.Thread) -> None:
    srv.stop_event.set()
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=3)


def test_web_endpoints_sse_and_read_only(tmp_path: Path) -> None:
    db_path = tmp_path / "web.db"
    with TaskProgress("web-1", "Web Task", db_path=db_path) as tp:
        sub = tp.subtask("step", "Step", total=10)
        sub.update(done=5, msg="working")

    srv, thread, base_url = _start_test_server(db_path, read_only=False)
    try:
        with urllib.request.urlopen(f"{base_url}/") as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert 'onclick="archiveTask' not in html
            assert 'onclick="deleteTask' not in html
            assert 'data-action="archive"' in html
            assert 'data-action="delete"' in html

        with urllib.request.urlopen(f"{base_url}/api/tasks?all=1") as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            assert payload["read_only"] is False
            assert len(payload["tasks"]) == 1

        with urllib.request.urlopen(f"{base_url}/api/tasks/web-1") as resp:
            single = json.loads(resp.read().decode("utf-8"))
            assert single["task"]["id"] == "web-1"

        with urllib.request.urlopen(f"{base_url}/api/stream?all=1", timeout=5) as resp:
            data_line = ""
            for _ in range(10):
                line = resp.readline().decode("utf-8")
                if line.startswith("data: "):
                    data_line = line
                    break
            assert data_line.startswith("data: ")
            sse_payload = json.loads(data_line[len("data: "):])
            assert sse_payload["tasks"][0]["id"] == "web-1"
            assert sse_payload["read_only"] is False

        req_arch = urllib.request.Request(f"{base_url}/api/tasks/web-1/archive", method="POST", data=b"")
        with urllib.request.urlopen(req_arch) as resp:
            assert json.loads(resp.read().decode("utf-8"))["archived"] == 1

        req_del = urllib.request.Request(f"{base_url}/api/tasks/web-1", method="DELETE")
        with urllib.request.urlopen(req_del) as resp:
            assert json.loads(resp.read().decode("utf-8"))["deleted"] == 1
    finally:
        _stop_test_server(srv, thread)

    # Verify read-only mode rejects mutations with 403
    with TaskProgress("web-ro", "Read Only Task", db_path=db_path) as tp:
        tp.subtask("s", "S", total=2).update(done=1)

    srv_ro, thread_ro, base_ro = _start_test_server(db_path, read_only=True)
    try:
        with urllib.request.urlopen(f"{base_ro}/api/tasks?all=1") as resp:
            assert json.loads(resp.read().decode("utf-8"))["read_only"] is True

        req_arch = urllib.request.Request(f"{base_ro}/api/tasks/web-ro/archive", method="POST", data=b"")
        with pytest.raises(urllib.error.HTTPError) as exc_post:
            urllib.request.urlopen(req_arch)
        assert exc_post.value.code == 403

        req_del = urllib.request.Request(f"{base_ro}/api/tasks/web-ro", method="DELETE")
        with pytest.raises(urllib.error.HTTPError) as exc_del:
            urllib.request.urlopen(req_del)
        assert exc_del.value.code == 403
    finally:
        _stop_test_server(srv_ro, thread_ro)


def test_tui_once_snapshot(tmp_path: Path) -> None:
    db_path = tmp_path / "tui.db"
    with TaskProgress("tui-1", "TUI Snapshot Task", db_path=db_path) as tp:
        tp.subtask("dl", "Download", total=10, unit="files").update(done=4, msg="4/10")

    res = _run_cli(db_path, "tui", "--once")
    assert res.returncode == 0
    assert "TUI Snapshot Task" in res.stdout
    assert "4/10" in res.stdout


def test_install_skill_matches_repo_and_has_no_personal_paths(tmp_path: Path) -> None:
    dest = tmp_path / "canonical" / "task-progress"
    link_root = tmp_path / "claude_skills"

    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "tprog",
            "install-skill",
            "--dest",
            str(dest),
            "--link-dirs",
            str(link_root),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr

    installed_skill = dest / "SKILL.md"
    assert installed_skill.is_file()
    content = installed_skill.read_text(encoding="utf-8")
    assert "/Users/" not in content
    assert "sys.path.insert" not in content
    assert "from tprog import TaskProgress" in content

    repo_skill = Path(__file__).resolve().parents[1] / "skills" / "task-progress" / "SKILL.md"
    assert content == repo_skill.read_text(encoding="utf-8")

    symlink_path = link_root / "task-progress"
    assert symlink_path.is_symlink()
    assert symlink_path.resolve() == dest.resolve()
