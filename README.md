<p align="center">
  <img src="docs/assets/hero-banner.png" alt="tprog — 跨 Agent 任务进度与 ETA 看板" width="100%" />
</p>

<h1 align="center">tprog</h1>

<p align="center">
  <strong>给本机所有 AI 编程 Agent 和批处理脚本，一个统一的实时进度看板。</strong><br/>
  加权完成度 · EMA 平滑 ETA · 卡死检测 · 终端 TUI 与 SSE Web 看板 · 开箱即用 Agent Skill
</p>

<p align="center">
  🌐 <strong>简体中文</strong> · <a href="README.en.md">English</a>
</p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-38bdf8?style=flat-square" />
  <img alt="SQLite WAL" src="https://img.shields.io/badge/storage-SQLite%20WAL-34d399?style=flat-square" />
  <img alt="零外部依赖" src="https://img.shields.io/badge/infra-zero%20external%20deps-c084fc?style=flat-square" />
  <img alt="License MIT" src="https://img.shields.io/badge/license-MIT-e6edf7?style=flat-square" />
</p>

<p align="center">
  <a href="#为什么用-tprog">为什么用 tprog</a> ·
  <a href="#实时看板预览">看板预览</a> ·
  <a href="#架构原理">架构原理</a> ·
  <a href="#安装与升级">安装</a> ·
  <a href="#快速上手">快速上手</a> ·
  <a href="#cli-命令速查">CLI 速查</a>
</p>

---

## 为什么用 `tprog`？

同时跑着多个 AI 编程会话（`Codex`、`Claude Code`、`Antigravity`、`OpenCode`、`Copilot`）以及长耗时脚本（GPU 编译、ASR/翻译流水线、代码迁移、批量抓取）时，各家通常要么自己写临时定时轮询脚本，要么刷一堆转瞬即逝的日志。

**`tprog` 让所有会话共享同一个本地遥测库**（`~/.local/share/tprog/state.db`），无需守护集群、Redis 或云端账号，就能在一个地方看清 *真实进度、耗时、平滑 ETA 与卡死子任务*。

| 核心能力 | 实际解决的问题 |
| :--- | :--- |
| **加权进度与准确 ETA** | 子任务支持权重（如 `提取: 1`、`编译: 4`、`评测: 3`）。EMA 平滑速率会排除建任务瞬间补标的已完成子任务，并强制 `parent_eta >= max(running_etas)`。 |
| **并发原子累加** | 基于 SQLite WAL + `BEGIN IMMEDIATE` 重试机制，多个子进程或并发 Agent 可安全调用 `tprog set <task> <sub> --inc 1`。 |
| **心跳与卡死检测** | 运行中的任务或子任务超过 `--stall-sec`（默认 `300s`）无更新时自动标记 `STALL` 高亮提醒。 |
| **终端 TUI + Web SSE 双看板** | 键盘交互式 **TUI**（`tprog tui`）与实时 **SSE Web 看板**（`tprog web --bg`），支持搜索、按 Agent/状态筛选、折叠卡片与智能 diff 推送。 |
| **无损节流 Python Helper** | `TaskProgress` 在 `throttle_sec` 窗口内自动缓冲最新的 `done`、`pct`、`inc`、`total`、`msg`，并在 `flush()` 或退出 `with` 上下文时完整落盘。 |
| **即装即用 Agent Skill** | `tprog install-skill` 自动写入 `~/.agents/skills/task-progress/SKILL.md`，并软链到已检测到的 Agent 技能目录。 |

---

## 实时看板预览

### Web SSE 看板（`tprog web --bg`）

存在运行中任务时自动折叠已完成卡片，支持全文搜索与状态筛选；SSE 更新采用智能 diff，不会打断你的文字选区；子任务表清晰展示 `耗时`，终态子任务的 `ETA` 与 `心跳` 自动显示 `--`。

<p align="center">
  <img src="docs/assets/web-dashboard.png" alt="tprog Web SSE 看板实景截图" width="100%" />
</p>

### 交互式终端 TUI（`tprog tui`）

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

| 快捷键 | 功能 |
| :--- | :--- |
| `↑` / `↓` 或 `j` / `k` | 切换选中的任务，在下方查看子任务与 `cwd` / `elapsed` / 完整 `msg` |
| `a` | 切换仅看活跃任务 / 显示全部（含已归档） |
| `f` | 循环筛选 Agent（`all`、`agy`、`codex`、`claude`、`opencode`、`copilot`、`cli`） |
| `x` | 归档当前选中的终态任务（`done` / `failed` / `cancelled`） |
| `X` | 一键归档**所有**已完成/失败/取消的任务 |
| `u` | 取消归档当前选中的已归档任务 |
| `r` / `q` | 立即刷新 / 退出 |

---

## 架构原理

<p align="center">
  <img src="docs/assets/architecture.png" alt="tprog 架构图 — AI Agents & Scripts → Local SQLite WAL → Live Dashboards" width="100%" />
</p>

- **零外部基础设施**：所有写入直达 `~/.local/share/tprog/state.db`（可通过 `--db` 或 `$TPROG_DB` 覆盖），开启 `wal_autocheckpoint=200` 与 `journal_size_limit=2MB`，在任务完成、归档或删除时自动触发 passive checkpoint。
- **Agent 自动识别**：根据环境变量与父进程链路自动识别 `agy`、`codex`、`claude`、`opencode`、`copilot` 或 `cli`。
- **智能 SSE 推送**：数据变化立即推送；有运行中任务时每秒刷新一次倒计时 ETA；全空闲时降频至 15s 保活，避免无谓重绘与带宽浪费。

---

## 安装与升级

### `uv`（推荐）

```bash
uv tool install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

### `pipx` / `pip`

```bash
pipx install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill
```

如果需要在项目虚拟环境中 `from tprog import TaskProgress`：

```bash
uv pip install git+https://github.com/TaurusGGBOY/tprog.git
```

### 一键安装脚本（macOS / Linux）

```bash
curl -fsSL https://raw.githubusercontent.com/TaurusGGBOY/tprog/main/install.sh | bash
```

### 升级到最新版

```bash
uv tool upgrade tprog && tprog install-skill --force
tprog web --restart
```

### 安装 Agent Skill

`tprog install-skill` 会将内置的 `SKILL.md` 安装到 `~/.agents/skills/task-progress/SKILL.md`，并自动软链至检测到的 Agent 技能目录（`~/.claude/skills`、`~/.codex/skills`、`~/.copilot/skills`、`~/.opencode/skills`）。

```bash
# 默认路径
tprog install-skill

# 自定义目录或额外软链目标
tprog install-skill --dest ~/.agents/skills/task-progress --link-dirs ~/.claude/skills,~/.codex/skills
```

---

## 快速上手

### 1. CLI 全流程

```bash
# 在单个事务中原子创建父任务与加权子任务
tprog init batch-01 --title "媒体处理流水线" --subs '[
  {"id":"extract","title":"提取音频","total":20,"weight":1,"unit":"files"},
  {"id":"transcribe","title":"批量转录","total":1000,"weight":8,"unit":"segments"},
  {"id":"mux","title":"封装输出","total":1,"weight":1}
]'

# 上报精确数量、原子增量或直接百分比
tprog set batch-01 extract --done 12 --msg "clip_12.mp4"
tprog set batch-01 transcribe --inc 1 --msg "worker-2 完成分段"
tprog set batch-01 mux --pct 50 --msg "正在写入容器"

# 标记终态
tprog done batch-01 extract --msg "全部 20 个文件提取完成"
tprog done batch-01 --msg "流水线完成"
tprog fail batch-01 transcribe --msg "API 超时"
tprog cancel batch-01 --msg "已被新任务替代"
```

### 2. Python Helper（`TaskProgress`）

高频循环中无需自己写节流逻辑：`SubtaskReporter` 默认按 `0.3s` 节流写入 SQLite，自动缓冲最新 `done` / `pct` / `total` / `msg` 与累计 `inc`，并在 `flush()`、`done()`、`fail()` 或退出 `with` 块时无损落盘。

```python
from tprog import TaskProgress

items = list(range(1000))
with TaskProgress("py-job-01", "批量推理任务") as tp:
    sub = tp.subtask("infer", "执行推理", total=len(items), weight=9, unit="条")
    for idx, _ in enumerate(items, start=1):
        # ... 实际处理 ...
        sub.update(inc=1, msg=f"processing #{idx}")
    sub.done("全部完成")
```

### 3. Bash 并发 Worker

```bash
tprog init encode-job --title "并发转码" \
  --subs '[{"id":"ffmpeg","title":"转码视频","total":16,"unit":"个"}]'

printf '%s\n' ./clips/*.mp4 | xargs -P 4 -I {} sh -c '
  ffmpeg -loglevel error -i "$1" "${1%.mp4}.webm"
  tprog set encode-job ffmpeg --inc 1 --msg "$(basename "$1")"
' _ {}

tprog done encode-job --msg "16 个视频全部完成"
```

### 4. Web 服务管理

```bash
tprog web --bg                             # 启动 http://127.0.0.1:18790
tprog web --bg --host 0.0.0.0 --read-only  # 局域网只读模式（禁用归档/取消归档/删除）
tprog web --restart                        # 升级后平滑重启
tprog web --status                         # 查看运行状态与 PID
tprog web --stop                           # 停止后台服务
```

---

## CLI 命令速查

| 命令 | 说明 |
| :--- | :--- |
| `tprog new [id] --title "..."` | 创建或更新父任务 |
| `tprog init <id> --title "..." --subs '<json>'` | 在单事务内原子创建任务与所有子任务 |
| `tprog sub <id> <sub_id> [--total N --weight W --unit U]` | 新增或更新子任务定义 |
| `tprog set <id> <sub_id> (--done N \| --inc N \| --pct P)` | 更新连续进度（自动计算 % 与 EMA ETA） |
| `tprog done / fail / cancel <id> [sub_id] [--msg "..."]` | 将任务或子任务标记为终态 |
| `tprog ls [--all] [--agent A] [--status S] [--json]` | 按条件列出任务 |
| `tprog show <id> [--json]` | 查看单个任务与子任务详情 |
| `tprog archive [<id> \| --done]` | 归档指定任务或全部终态任务 |
| `tprog unarchive <id>` | 恢复已归档任务 |
| `tprog rm <id>` | 永久删除任务 |
| `tprog tui [--once] [--all] [--task ID] [--stall-sec S]` | 打开交互式 TUI 或打印单帧快照 |
| `tprog web [--bg \| --restart \| --stop \| --status] [--read-only]` | 管理 SSE Web 看板 |
| `tprog install-skill [--dest DIR] [--link-dirs ...] [--force]` | 安装内置 Agent Skill |

## Web API

- `GET /api/tasks?all=0|1&agent=...` — 查询任务列表
- `GET /api/tasks/<id>` — 查询单个任务
- `GET /api/stream?all=1` — Server-Sent Events 实时流（建连立即推送首帧）
- `POST /api/tasks/archive-done` — 归档所有终态任务 *（`--read-only` 下返回 403）*
- `POST /api/tasks/<id>/archive` — 归档单个任务 *（`--read-only` 下返回 403）*
- `POST /api/tasks/<id>/unarchive` — 取消归档单个任务 *（`--read-only` 下返回 403）*
- `DELETE /api/tasks/<id>` — 永久删除单个任务 *（`--read-only` 下返回 403）*

---

## 平台说明

- 主要面向 **macOS 与 Linux**（交互式 TUI 依赖 POSIX `termios`/`tty`/`select`，Agent 自动识别依赖 `ps`，`tprog web --stop` / `--restart` 使用 `SIGTERM`）。
- `tprog web --bg` 会在端口被占用时立即检测到子进程退出并返回非零状态码。
- 如需在局域网暴露看板（`--host 0.0.0.0`），请配合 `--read-only` 关闭写操作接口（归档、取消归档、删除）。

## 开源协议

[MIT](LICENSE)
