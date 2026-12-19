---
name: task-progress
description: >-
  Track multi-subtask and long-running jobs with continuous percentage progress bars,
  smoothed ETA, and a live subtask table viewable in TUI (`tprog tui`) or Web (`tprog web`).
  Use proactively whenever a session splits work into multiple subtasks, runs batch loops,
  or exceeds ~1 minute, OR when the user asks to track progress, show a progress dashboard,
  monitor subtasks, 看进度, 进看板, 子任务百分比, or 进度条. Replaces ad-hoc periodic progress timers.
---

# Task Progress (`tprog`)

Report continuous subtask percentages, counts, weights, and status messages into the shared local SQLite WAL store (`~/.local/share/tprog/state.db`) so the user can monitor **all** active sessions (Codex, Copilot, OpenCode, Claude Code, `agy`) in one live TUI or Web dashboard with smoothed ETA—without writing per-task cron/timer progress reporters.

## When to Activate

1. **Explicit user request**: User mentions progress dashboard, TUI/Web progress view, subtask percentage, ETA, `tprog`, `看进度`, `进看板`, `子任务进度`, `百分比进度条`, etc.
2. **Proactive activation**: Current session involves 3+ subtasks, parallel workers/subagents, batch processing, media rendering, scraping, or any execution expected to take >1 minute.

## Core Rules

- **Do NOT write a separate timer/cron job just to print percentage progress**—embed `tprog set` calls (or `tprog.TaskProgress`) directly at progress boundaries inside the script/workflow.
- **Give the user the dashboard command/URL once** after initializing the task (`tprog tui` or `tprog web --bg`), and keep updating until terminal state (`done` / `failed`).
- **Use realistic weights** when subtasks differ wildly in duration (e.g. extract `1`, GPU upscale `8`, mux `1`) so parent percentage & ETA stay accurate.
- **Avoid double-counting**: In high-frequency Python loops, import `tprog.TaskProgress` (which throttles writes to `0.3s` while preserving `--inc` increments) or call `tprog set` every N items / shard instead of on every millisecond iteration.

## Quick CLI Workflow

### 1. Initialize parent task + subtasks in one shot

```bash
tprog init my-batch-01 --title "批量处理任务" --subs '[
  {"id":"prepare","title":"准备与分片","total":20,"weight":1,"unit":"files"},
  {"id":"process","title":"主力批处理","total":1000,"weight":8,"unit":"items"},
  {"id":"merge","title":"汇总封装","total":1,"weight":1}
]'
```

*(Agent identity `agy`/`codex`/`claude`/`opencode`/`copilot` and working directory are auto-detected; pass `--agent <name>` only if overriding.)*

### 2. Report continuous progress inline

```bash
# Exact count (computes % and smoothed ETA automatically)
tprog set my-batch-01 process --done 420 --msg "shard 4/10 running"

# Atomic increment from parallel workers (WAL + BEGIN IMMEDIATE safe)
tprog set my-batch-01 process --inc 1 --msg "worker-3 finished item"

# Direct percentage when total items are unknown
tprog set my-batch-01 prepare --pct 65 --msg "extracting metadata"

# Mark subtask or whole task complete / failed / cancelled
tprog done my-batch-01 prepare --msg "all 20 files ready"
tprog done my-batch-01 --msg "completed"
tprog fail my-batch-01 process --msg "API timeout on shard 7"
tprog cancel my-batch-01 --msg "superseded by rerun"
```

### 3. Bash batch loop template

```bash
TASK_ID="batch-$(date +%H%M%S)"
FILES=(./inputs/*.mp4)
TOTAL=${#FILES[@]}
tprog init "$TASK_ID" --title "视频转码 ($TOTAL 个)" \
  --subs "[{\"id\":\"transcode\",\"title\":\"FFmpeg 转码\",\"total\":$TOTAL,\"unit\":\"个\"}]"

done_cnt=0
for f in "${FILES[@]}"; do
  # ... process "$f" ...
  done_cnt=$((done_cnt + 1))
  tprog set "$TASK_ID" transcode --done "$done_cnt" --msg "$(basename "$f")"
done
tprog done "$TASK_ID" --msg "全部完成"
```

### 4. Python loop template (throttled direct SQLite writes)

> Note: If the script runs inside a separate virtualenv without `tprog` installed, either use the `tprog set` CLI or install `uv pip install git+https://github.com/TaurusGGBOY/tprog.git` in that environment.

```python
from tprog import TaskProgress

items = list(range(1000))
with TaskProgress("py-job-01", "Python 批处理任务") as tp:
    sub = tp.subtask("infer", "批量推理", total=len(items), weight=9, unit="条")
    for idx, _ in enumerate(items, start=1):
        # ... work ...
        sub.update(done=idx, msg=f"processing #{idx}")
    sub.done("推理完成")
```

## Viewing the Dashboard

Tell the user they can inspect all sessions anytime via:

- **Terminal TUI (live refresh + keyboard navigation)**:
  ```bash
  tprog tui          # ↑/↓ j/k select, a=active/all, f=agent, x=archive, X=archive done, u=unarchive, r=refresh, q=quit
  tprog tui --once   # single snapshot
  ```
- **Web Dashboard (SSE real-time updates)**:
  ```bash
  tprog web --bg      # starts http://127.0.0.1:18790 (add --host 0.0.0.0 --read-only for LAN viewing)
  tprog web --restart # restart background server cleanly
  tprog web --status  # check URL / PID
  tprog web --stop    # stop background server
  ```
- **Inspection & cleanup**: `tprog ls`, `tprog ls --status running`, `tprog show <task_id> --json`, `tprog archive --done`, `tprog unarchive <task_id>`, `tprog rm <task_id>`.
