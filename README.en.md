<p align="center">
  <img src="docs/assets/hero-banner.png" alt="tprog — Cross-Agent Task Progress & ETA" width="100%" />
</p>

<h1 align="center">tprog</h1>

<p align="center">
  <strong>One live progress bar for every AI coding agent and batch job on your machine.</strong><br/>
  Weighted completion % · EMA-smoothed ETA · Stall detection · Terminal TUI &amp; SSE Web Dashboard · Drop-in Agent Skill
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
  <a href="#live-dashboard-preview">Preview</a> ·
  <a href="#token-overhead--task-quality-impact">Token &amp; Quality</a> ·
  <a href="#highlights--architecture">Architecture</a> ·
  <a href="#install--quick-start">Quick Start</a> ·
  <a href="#full-reference">Reference</a>
</p>

---

## Live Dashboard Preview

Stream progress from `Codex`, `Claude Code`, `Antigravity`, `OpenCode`, `Copilot`, and local scripts into one shared `~/.local/share/tprog/state.db` — zero Redis, zero cloud accounts. Watch everything live in your browser or terminal.

<p align="center">
  <img src="docs/assets/web-dashboard.png" alt="tprog Web SSE Dashboard" width="100%" />
</p>

The Web dashboard **auto-collapses finished cards when active jobs are running**, adds **full-text search & agent/status filters**, and uses smart SSE diffing so live updates **never wipe your text selection**. Each subtask tracks `elapsed`, `rate`, `ETA`, and `heartbeat` (showing `--` on terminal rows).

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

---

## Token Overhead & Task Quality Impact

> A fair question: **does requiring agents to plan tasks and report progress burn more tokens or make exploratory work overly rigid?**
> Here is an honest assessment based on the actual `SKILL.md` size and representative agent sessions.

### 1. How many extra tokens does `tprog` cost?

Estimated from this repository's `SKILL.md` footprint (exact counts vary slightly by tokenizer):

- **Always-on skill summary**: **~140 tokens** / session (frontmatter only)
- **Reading full `SKILL.md` when triggered**: **~1,450 tokens** (once)
- **`tprog init` + 5–15 phase updates**: **~400–800 tokens**
- **Direct LLM overhead per task**: **~2,000–2,500 tokens total** (progress updates embedded inside Python / Bash loops cost **0 extra LLM tokens**)

| Task Size | Typical Total | Token Increase (est.) | Practical Payoff | Recommendation |
| :--- | :--- | :--- | :--- | :--- |
| **Quick single-step task** (<1 min) | 20k–50k tokens | **+4% – 8%** | Minimal | ❌ **Skip it** |
| **Medium multi-step task** (5–15 min) | 100k–300k tokens | **+0.5% – 2%** | Medium–High | ✅ **Recommended** |
| **Long batch / multi-agent job** (30–110 min) | 300k–1M+ tokens | **< 0.5%** (often **net savings** once 1–2 polling turns are eliminated) | Very High | ✅ **Strongly recommended** |

### 2. Does upfront planning help or hurt completion quality?

**It depends on the task type** — great for multi-stage execution, counterproductive if applied rigidly to open-ended exploration.

- **When it improves quality**
  1. **Fewer forgotten tail steps**: Explicitly listing verification, cleanup, and deploy steps prevents agents from stopping right after the core edit.
  2. **Clearer critical path**: Assigning weights encourages spotting bottlenecks and parallelizing early.
  3. **Cleaner context window**: High-frequency progress moves into SQLite instead of flooding LLM context with polling logs.
  4. **Earlier stall detection**: Silent heartbeats flip to `STALL` automatically instead of burning 30 minutes undetected.
- **When it can hurt**
  - During open-ended debugging or ambiguous prototyping where you genuinely work step by step, forcing 10 granular subtasks up front invites **premature commitment bias** (pushing forward down a wrong hypothesis just to check off boxes) and wasted plan churn.
- **Our design rule: never force waterfall planning**
  - Skip `tprog` during early unknown exploration; start tracking once the path is clear.
  - Begin with just 2–3 coarse stages (e.g., `investigate` / `fix` / `verify`). Add subtasks dynamically with **`tprog sub`**, adjust scope with **`--total` / `--weight`**, or bypass obsolete branches with **`--status skipped`**.

---

## Highlights & Architecture

- **Weighted Progress & Accurate ETA**: EMA-smoothed rates exclude retroactively instant-done subtasks and enforce `parent_eta >= max(running_etas)`.
- **Atomic Parallel Writes**: SQLite WAL + `BEGIN IMMEDIATE` retries make concurrent `--inc 1` safe across subprocesses and parallel agents.
- **Lossless Throttled Helper**: `TaskProgress` buffers `done`, `pct`, `inc`, `total`, and `msg` within `throttle_sec` (`0.3s`), flushing cleanly on `flush()` and exit.
- **Zero External Infra**: Single local `~/.local/share/tprog/state.db` with `wal_autocheckpoint=200`, `journal_size_limit=2MB`, and passive checkpoints on completion.
- **Drop-in Agent Skill**: `tprog install-skill` installs into `~/.agents/skills/task-progress` and symlinks detected agent skill folders automatically.

<p align="center">
  <img src="docs/assets/architecture.png" alt="tprog Architecture — AI Agents & Scripts → Local SQLite WAL → Live Dashboards" width="100%" />
</p>

> Architecture: agents and scripts write directly to local `state.db (WAL)`; `tprog tui`, `tprog web` (instant diff push / 1s running tick / 15s idle keepalive), and `JSON CLI` read anytime.

---

## Install & Quick Start

```bash
# Recommended: uv install + bundled Agent Skill
uv tool install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill

# Or one-line installer (macOS / Linux)
curl -fsSL https://raw.githubusercontent.com/TaurusGGBOY/tprog/main/install.sh | bash
```

**CLI reporting & dashboards:**

```bash
# 1. Atomically create a task with weighted subtasks (2-3 coarse stages work great too)
tprog init batch-01 --title "Media Pipeline" --subs '[
  {"id":"extract","title":"Extract audio","total":20,"weight":1,"unit":"files"},
  {"id":"transcribe","title":"Transcribe","total":1000,"weight":8,"unit":"segments"},
  {"id":"mux","title":"Mux output","total":1,"weight":1}
]'

# 2. Report progress (--done / --inc / --pct) and finish
tprog set batch-01 extract --done 12 --msg "clip_12.mp4"
tprog set batch-01 transcribe --inc 1 --msg "worker-2 finished"
tprog done batch-01 --msg "pipeline finished"

# 3. Launch a dashboard
tprog tui       # interactive terminal UI
tprog web --bg  # browser at http://127.0.0.1:18790
```

**Inline Python loop (0 extra LLM tokens):**

```python
from tprog import TaskProgress

with TaskProgress("py-job-01", "Batch Inference") as tp:
    sub = tp.subtask("infer", "Infer items", total=1000, weight=9, unit="items")
    for idx in range(1, 1001):
        # ... work ...
        sub.update(inc=1, msg=f"item #{idx}")
    sub.done("complete")
```

---

## Full Reference

<details>
<summary><strong>Complete CLI commands, alternative installs, parallel Bash recipe & Web server management</strong></summary>

#### Alternative Installs & Upgrading

```bash
pipx install git+https://github.com/TaurusGGBOY/tprog.git && tprog install-skill
# Or install into a project virtualenv to import TaskProgress
uv pip install git+https://github.com/TaurusGGBOY/tprog.git
# Upgrade cleanly and restart the Web daemon
uv tool upgrade tprog && tprog install-skill --force && tprog web --restart
# Custom skill destination / extra symlinks
tprog install-skill --dest ~/.agents/skills/task-progress --link-dirs ~/.claude/skills,~/.codex/skills
```

#### Parallel Bash Workers (atomic `--inc 1`)

```bash
tprog init encode-job --title "Parallel Transcode" \
  --subs '[{"id":"ffmpeg","title":"Encode clips","total":16,"unit":"clips"}]'

printf '%s\n' ./clips/*.mp4 | xargs -P 4 -I {} sh -c '
  ffmpeg -loglevel error -i "$1" "${1%.mp4}.webm"
  tprog set encode-job ffmpeg --inc 1 --msg "$(basename "$1")"
' _ {}

tprog done encode-job --msg "all 16 clips encoded"
```

#### Web Server Management

```bash
tprog web --bg                             # http://127.0.0.1:18790
tprog web --bg --host 0.0.0.0 --read-only  # LAN view-only mode (disables mutations)
tprog web --restart                        # clean restart after upgrade
tprog web --status                         # check URL & PID
tprog web --stop                           # stop background server
```

#### CLI Reference Table

| Command | Description |
| :--- | :--- |
| `tprog new [id] --title "..."` | Create or update a parent task |
| `tprog init <id> --title "..." --subs '<json>'` | Atomically create a task and all its subtasks |
| `tprog sub <id> <sub_id> [--total N --weight W --unit U]` | Add or update a subtask dynamically |
| `tprog set <id> <sub_id> (--done N \| --inc N \| --pct P)` | Update continuous progress (% and EMA ETA) |
| `tprog done / fail / cancel <id> [sub_id] [--msg "..."]` | Mark a task or subtask as terminal |
| `tprog ls [--all] [--agent A] [--status S] [--json]` | List tasks with optional filters |
| `tprog show <id> [--json]` | Inspect one task and all its subtasks |
| `tprog archive [<id> \| --done]` | Archive one task or all terminal tasks |
| `tprog unarchive <id>` | Restore an archived task |
| `tprog rm <id>` | Delete a task permanently |
| `tprog tui [--once] [--all] [--task ID] [--stall-sec S]` | Open the interactive TUI or print a snapshot |
| `tprog web [--bg \| --restart \| --stop \| --status] [--read-only]` | Manage the SSE Web dashboard |
| `tprog install-skill [--dest DIR] [--link-dirs ...] [--force]` | Install the bundled Agent Skill |

</details>

<details>
<summary><strong>Web API & Platform Notes</strong></summary>

#### Web API

- `GET /api/tasks?all=0|1&agent=...` — List tasks
- `GET /api/tasks/<id>` — Fetch a single task
- `GET /api/stream?all=1` — Server-Sent Events stream (emits immediately on connect)
- `POST /api/tasks/archive-done` — Archive all terminal tasks *(403 in `--read-only`)*
- `POST /api/tasks/<id>/archive` — Archive one task *(403 in `--read-only`)*
- `POST /api/tasks/<id>/unarchive` — Restore an archived task *(403 in `--read-only`)*
- `DELETE /api/tasks/<id>` — Delete one task *(403 in `--read-only`)*

#### Platform Notes

- Primary target: **macOS and Linux** (POSIX `termios`/`tty`/`select` for interactive TUI, `ps` for agent auto-detection, `SIGTERM` for `web --stop` / `--restart`).
- `tprog web --bg` detects port conflicts immediately and exits non-zero if binding fails.
- When exposing `tprog web` on a shared network (`--host 0.0.0.0`), pass `--read-only` to disable mutation endpoints.

</details>

---

## License

[MIT](LICENSE)
