# tprog

Cross-agent continuous task & subtask progress tracker with weighted completion percentages, EMA-smoothed ETA, stall detection, a Terminal UI (`tprog tui`), a live SSE Web dashboard (`tprog web`), and a drop-in Agent Skill (`SKILL.md`).

Built to let multiple AI coding sessions (`agy`, `codex`, `claude`, `opencode`, `copilot`) and batch scripts report progress into a single local SQLite WAL store (`~/.local/share/tprog/state.db`) instead of spawning ad-hoc polling/timer scripts.

## Installation

### Option 1: `uv` (Recommended)

```bash
uv tool install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

### Option 2: `pipx` / `pip`

```bash
pipx install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

Or in a project virtualenv (to also import `from tprog import TaskProgress`):

```bash
uv pip install git+https://github.com/TaurusGGBOY/tprog.git
```

### Option 3: One-line install script (macOS / Linux)

```bash
curl -fsSL https://raw.githubusercontent.com/TaurusGGBOY/tprog/main/install.sh | bash
```

### Upgrading on another machine

```bash
uv tool upgrade tprog && tprog install-skill --force
```

## Installing the Agent Skill

`tprog install-skill` writes the bundled `SKILL.md` to `~/.agents/skills/task-progress/SKILL.md` and automatically symlinks `task-progress` into any detected agent skill directories (`~/.claude/skills`, `~/.codex/skills`, `~/.copilot/skills`, `~/.opencode/skills`).

```bash
# Default locations
tprog install-skill

# Custom destination or extra skill directories
tprog install-skill --dest ~/.agents/skills/task-progress --link-dirs ~/.claude/skills,~/.codex/skills
```

## Quick Usage

### 1. CLI

```bash
# Initialize parent task + weighted subtasks
tprog init batch-01 --title "Media Pipeline" --subs '[
  {"id":"extract","title":"Extract audio","total":20,"weight":1,"unit":"files"},
  {"id":"transcribe","title":"Transcribe","total":1000,"weight":8,"unit":"segments"},
  {"id":"mux","title":"Mux output","total":1,"weight":1}
]'

# Report progress (exact count, atomic increment, or direct %)
tprog set batch-01 extract --done 12 --msg "clip_12.mp4"
tprog set batch-01 transcribe --inc 1 --msg "worker-2 finished segment"
tprog set batch-01 mux --pct 50 --msg "writing container"

# Mark complete / failed
tprog done batch-01 extract --msg "all 20 extracted"
tprog done batch-01 --msg "pipeline finished"
tprog fail batch-01 transcribe --msg "API timeout"
```

### 2. Python Helper (`TaskProgress`)

```python
from tprog import TaskProgress

items = list(range(1000))
with TaskProgress("py-job-01", "Batch Inference") as tp:
    sub = tp.subtask("infer", "Infer items", total=len(items), weight=9, unit="items")
    for idx, _ in enumerate(items, start=1):
        # ... work ...
        sub.update(inc=1, msg=f"item #{idx}")  # throttled writes; increments buffered & flushed safely
    sub.done("complete")
```

### 3. Live Dashboards

```bash
# Interactive Terminal UI
tprog tui          # ↑/↓ or j/k select, a=active/all, f=agent filter, x=archive done, q=quit
tprog tui --once   # single snapshot

# Web SSE Dashboard
tprog web --bg                     # http://127.0.0.1:18790
tprog web --bg --host 0.0.0.0 --read-only  # LAN view-only mode (disables archive/delete)
tprog web --status
tprog web --stop
```

### 4. Inspection & Maintenance

```bash
tprog ls
tprog ls --all --json
tprog show batch-01 --json
tprog archive --done
tprog rm batch-01
```

## Platform Notes

- Primary target: **macOS and Linux** (POSIX `termios`/`tty`/`select` for interactive TUI, `ps` for parent-process agent detection, and `SIGTERM` for `tprog web --stop`).
- `tprog tui --once`, CLI reporting commands, and `TaskProgress` Python helper use standard Python + SQLite WAL (`~/.local/share/tprog/state.db` or `$TPROG_DB` / `--db`).
- Web dashboard (`tprog web`) binds to `127.0.0.1:18790` by default. When exposing on LAN (`--host 0.0.0.0`), pass `--read-only` if viewers should not archive or delete tasks.

## License

[MIT](LICENSE)
