<p align="center">
  <img src="docs/assets/hero-banner.png" alt="tprog — Cross-Agent Task Progress & ETA" width="100%" />
</p>

<h1 align="center">tprog</h1>

<p align="center">
  <strong>One live progress bar for every AI coding agent and batch job on your machine.</strong><br/>
  Weighted completion percentages · EMA-smoothed ETA · Stall detection · Terminal UI &amp; SSE Web Dashboard · Drop-in Agent Skill
</p>

<p align="center">
  🌐 <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-38bdf8?style=flat-square" />
  <img alt="SQLite WAL" src="https://img.shields.io/badge/storage-SQLite%20WAL-34d399?style=flat-square" />
  <img alt="Zero External Infra" src="https://img.shields.io/badge/infra-zero%20external%20deps-c084fc?style=flat-square" />
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-e6edf7?style=flat-square" />
</p>

<p align="center">
  <a href="#why-tprog">Why tprog</a> ·
  <a href="#live-dashboards">Dashboards</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#installation">Install</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#cli-reference">CLI Reference</a>
</p>

---

## Why `tprog`?

When running parallel AI coding sessions (`Codex`, `Claude Code`, `Antigravity`, `OpenCode`, `Copilot`) alongside long-running scripts (GPU builds, ASR/translation pipelines, migrations, scrapers), agents usually reinvent fragile cron timers or print noisy status logs that scroll away.

**`tprog` gives every session a single shared telemetry store** (`~/.local/share/tprog/state.db`) so you can see *exact progress, real elapsed time, smoothed ETA, and stalled subtasks* in one place — without daemons, Redis, or cloud accounts.

| Capability | What it gives you |
| :--- | :--- |
| **Weighted Progress & Accurate ETA** | Subtasks carry realistic weights (`extract: 1`, `build: 4`, `eval: 3`). EMA-smoothed rates exclude retroactively pre-completed subtasks and enforce `parent_eta >= max(running_etas)`. |
| **Atomic Parallel Writes** | SQLite WAL + `BEGIN IMMEDIATE` retry loops make `tprog set <task> <sub> --inc 1` safe across concurrent subprocesses and parallel agents. |
| **Stall Detection** | Flags running tasks or subtasks whose heartbeat goes silent past `--stall-sec` (default `300s`). |
| **Dual Live Dashboards** | Keyboard-driven **Terminal TUI** (`tprog tui`) + real-time **SSE Web UI** (`tprog web --bg`) with search, agent/status filters, collapsible cards, and smart diffing. |
| **Lossless Throttled Python Helper** | `TaskProgress` buffers high-frequency `done`, `pct`, `inc`, `total`, and `msg` updates under `throttle_sec`, flushing cleanly on `flush()` and context-manager exit. |
| **Drop-in Agent Skill (`SKILL.md`)** | `tprog install-skill` installs the skill into `~/.agents/skills/task-progress` and symlinks it into detected agent skill folders automatically. |

---

## Live Dashboards

### Web SSE Dashboard (`tprog web --bg`)

Auto-collapses completed cards when active jobs are running, preserves your text selection across live SSE updates, adds full-text search across tasks/subtasks, and tracks per-subtask elapsed time cleanly (`--` for ETA/heartbeat on terminal subtasks).

<p align="center">
  <img src="docs/assets/web-dashboard.png" alt="tprog Web SSE Dashboard" width="100%" />
</p>

### Interactive Terminal TUI (`tprog tui`)

```text
  tprog   RUN:2  DONE:1  FAIL:0  TOTAL:3  | active, agent=all | Web: http://127.0.0.1:18790  | 01:40:12

                                 Session Tasks
╭───────────┬──────────────┬───────────────────────────┬───────────────────┬──────┬───────┬───────┬───────╮
│ Agent     │ Project      │ Task                      │ Progress          │ Subs │  Elap │   ETA │ State │
├───────────┼──────────────┼───────────────────────────┼───────────────────┼──────┼───────┼───────┼───────┤
│ ▶ codex   │ kernel-bench │ CUDA Kernel Build & Eval… │ ███████▋░░  77.3% │  3/5 │ 10m14 │  3m01 │ RUN   │
│   agy     │ media-tools  │ Whisper ASR + LLM Transl… │ █████▊░░░░  58.3% │  1/4 │ 14m07 │ 17m57 │ RUN   │
│   claude  │ acme-monore… │ Monorepo TypeScript 5.8 … │ ██████████ 100.0% │  3/3 │ 11m20 │    0s │ DONE  │
╰───────────┴──────────────┴───────────────────────────┴───────────────────┴──────┴───────┴───────┴───────╯
 Keys: [↑/↓ j/k] Select  [a] Active/All  [f] Agent  [x] Archive  [X] Archive Done  [u] Unarchive  [r] Refresh  [q] Quit
```

| Key | Action |
| :--- | :--- |
| `↑` / `↓` or `j` / `k` | Select a task to inspect its subtasks and caption (`cwd`, `elapsed`, `msg`) |
| `a` | Toggle between active and all (including archived) tasks |
| `f` | Cycle agent filter (`all`, `agy`, `codex`, `claude`, `opencode`, `copilot`, `cli`) |
| `x` | Archive the selected terminal task (`done` / `failed` / `cancelled`) |
| `X` | Archive **all** completed/failed/cancelled tasks |
| `u` | Unarchive the selected archived task |
| `r` / `q` | Force refresh / quit |

---

## Architecture

<p align="center">
  <img src="docs/assets/architecture.png" alt="tprog Architecture — AI Agents & Scripts → Local SQLite WAL → Live Dashboards" width="100%" />
</p>

- **Zero infrastructure**: Every write goes straight into `~/.local/share/tprog/state.db` (override with `--db` or `$TPROG_DB`) in WAL mode with `wal_autocheckpoint=200`, `journal_size_limit=2MB`, and automatic passive checkpoints when tasks finish or get archived/deleted.
- **Auto-detection**: Identifies the calling agent (`agy`, `codex`, `claude`, `opencode`, `copilot`, or `cli`) via environment variables and parent process traversal.
- **Smart SSE streaming**: Pushes immediately on structural changes, ticks every `1.0s` while running tasks exist for live ETA countdowns, and drops to a `15s` refresh cadence when idle.

---

## Installation

### `uv` (Recommended)

```bash
uv tool install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

### `pipx` / `pip`

```bash
pipx install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

To also import `from tprog import TaskProgress` inside a project virtualenv:

```bash
uv pip install git+https://github.com/TaurusGGBOY/tprog.git
```

### One-line Installer (macOS / Linux)

```bash
curl -fsSL https://raw.githubusercontent.com/TaurusGGBOY/tprog/main/install.sh | bash
```

### Upgrading

```bash
uv tool upgrade tprog && tprog install-skill --force
tprog web --restart
```

### Agent Skill Setup

`tprog install-skill` writes the bundled `SKILL.md` to `~/.agents/skills/task-progress/SKILL.md` and symlinks `task-progress` into any detected agent skill directories (`~/.claude/skills`, `~/.codex/skills`, `~/.copilot/skills`, `~/.opencode/skills`).

```bash
# Default locations
tprog install-skill

# Custom destination or extra skill directories
tprog install-skill --dest ~/.agents/skills/task-progress --link-dirs ~/.claude/skills,~/.codex/skills
```

---

## Quick Start

### 1. CLI Lifecycle

```bash
# Initialize parent task + weighted subtasks atomically in one transaction
tprog init batch-01 --title "Media Pipeline" --subs '[
  {"id":"extract","title":"Extract audio","total":20,"weight":1,"unit":"files"},
  {"id":"transcribe","title":"Transcribe","total":1000,"weight":8,"unit":"segments"},
  {"id":"mux","title":"Mux output","total":1,"weight":1}
]'

# Report exact count, atomic increment, or direct percentage
tprog set batch-01 extract --done 12 --msg "clip_12.mp4"
tprog set batch-01 transcribe --inc 1 --msg "worker-2 finished segment"
tprog set batch-01 mux --pct 50 --msg "writing container"

# Terminal states
tprog done batch-01 extract --msg "all 20 extracted"
tprog done batch-01 --msg "pipeline finished"
tprog fail batch-01 transcribe --msg "API timeout"
tprog cancel batch-01 --msg "superseded by rerun"
```

### 2. Python Helper (`TaskProgress`)

High-frequency loops stay fast and lossless: `SubtaskReporter` throttles SQLite writes to `throttle_sec` (default `0.3s`), buffers the latest `done`/`pct`/`total`/`msg` and accumulated `inc`, and flushes everything automatically on `flush()`, `done()`, `fail()`, or exiting the `with` block.

```python
from tprog import TaskProgress

items = list(range(1000))
with TaskProgress("py-job-01", "Batch Inference") as tp:
    sub = tp.subtask("infer", "Infer items", total=len(items), weight=9, unit="items")
    for idx, _ in enumerate(items, start=1):
        # ... work ...
        sub.update(inc=1, msg=f"item #{idx}")
    sub.done("complete")
```

### 3. Parallel Bash Workers

```bash
tprog init encode-job --title "Parallel Transcode" \
  --subs '[{"id":"ffmpeg","title":"Encode clips","total":16,"unit":"clips"}]'

printf '%s\n' ./clips/*.mp4 | xargs -P 4 -I {} sh -c '
  ffmpeg -loglevel error -i "$1" "${1%.mp4}.webm"
  tprog set encode-job ffmpeg --inc 1 --msg "$(basename "$1")"
' _ {}

tprog done encode-job --msg "all 16 clips encoded"
```

### 4. Web Server Management

```bash
tprog web --bg                             # http://127.0.0.1:18790
tprog web --bg --host 0.0.0.0 --read-only  # LAN view-only mode (disables archive/delete/unarchive)
tprog web --restart                        # clean restart after upgrade
tprog web --status                         # check URL & PID
tprog web --stop                           # stop background server
```

---

## CLI Reference

| Command | Description |
| :--- | :--- |
| `tprog new [id] --title "..."` | Create or update a parent task |
| `tprog init <id> --title "..." --subs '<json>'` | Atomically create a task and all its subtasks |
| `tprog sub <id> <sub_id> [--total N --weight W --unit U]` | Add or update a subtask definition |
| `tprog set <id> <sub_id> (--done N \| --inc N \| --pct P)` | Update continuous progress (auto-computes % and EMA ETA) |
| `tprog done / fail / cancel <id> [sub_id] [--msg "..."]` | Mark a task or subtask as terminal |
| `tprog ls [--all] [--agent A] [--status S] [--json]` | List tasks with optional filters |
| `tprog show <id> [--json]` | Inspect one task and all its subtasks |
| `tprog archive [<id> \| --done]` | Archive a task or all terminal tasks |
| `tprog unarchive <id>` | Restore an archived task |
| `tprog rm <id>` | Delete a task permanently |
| `tprog tui [--once] [--all] [--task ID] [--stall-sec S]` | Open the interactive TUI or print a single snapshot |
| `tprog web [--bg \| --restart \| --stop \| --status] [--read-only]` | Manage the SSE Web dashboard |
| `tprog install-skill [--dest DIR] [--link-dirs ...] [--force]` | Install the bundled Agent Skill |

## Web API

- `GET /api/tasks?all=0|1&agent=...` — List tasks
- `GET /api/tasks/<id>` — Fetch a single task
- `GET /api/stream?all=1` — Server-Sent Events stream (emits immediately on connect)
- `POST /api/tasks/archive-done` — Archive all terminal tasks *(disabled with `--read-only`)*
- `POST /api/tasks/<id>/archive` — Archive one task *(disabled with `--read-only`)*
- `POST /api/tasks/<id>/unarchive` — Restore an archived task *(disabled with `--read-only`)*
- `DELETE /api/tasks/<id>` — Permanently delete one task *(disabled with `--read-only`)*

---

## Platform Notes

- Primary target: **macOS and Linux** (POSIX `termios`/`tty`/`select` for the interactive TUI, `ps` for parent-process agent detection, and `SIGTERM` for `tprog web --stop` / `--restart`).
- `tprog web --bg` detects port conflicts immediately and exits non-zero if the child process fails to bind.
- When exposing `tprog web` on a shared network (`--host 0.0.0.0`), pass `--read-only` to disable mutation endpoints (archive, unarchive, delete).

## License

[MIT](LICENSE)
