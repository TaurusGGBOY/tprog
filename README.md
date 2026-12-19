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
  <a href="#实时看板预览">先看效果</a> ·
  <a href="#token-开销与任务质量评估">Token 与质量评估</a> ·
  <a href="#核心亮点与架构">核心与架构</a> ·
  <a href="#10-秒安装与-30-秒上手">安装上手</a> ·
  <a href="#完整参考按需展开">完整参考</a>
</p>

---

## 实时看板预览

把 `Codex`、`Claude Code`、`Antigravity`、`OpenCode`、`Copilot` 和本地脚本的进度汇总进同一个 `~/.local/share/tprog/state.db`，无需 Redis 或云服务，打开浏览器或终端即可实时盯盘。

<p align="center">
  <img src="docs/assets/web-dashboard.png" alt="tprog Web SSE 看板实景截图" width="100%" />
</p>

Web 看板支持**自动折叠已完成卡片、全文搜索、按 Agent/状态筛选**，并通过智能 SSE diff 确保实时刷新**不打断文字选区**；子任务独立展示 `耗时`、`速率`、`ETA` 与 `心跳`（终态自动显示 `--`）。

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

## Token 开销与任务质量评估

> 很多人会担心：**接入进度汇报后，Agent 多读了规则、还要提前拆任务，会不会更费 Token，甚至把原本“做一步看一步”的灵活任务搞僵？**
> 下面是基于 `SKILL.md` 实测体量与多类真实任务的坦诚评估。

### 1. Token 消耗到底多多少？

按本仓库 `SKILL.md` 实际长度估算（非精确计费账单，随模型分词器略有波动）：

- **Skill 摘要常驻**：约 **~140 tokens** / 会话（仅加载 frontmatter 描述）
- **触发时读取完整 `SKILL.md`**：约 **~1,450 tokens**（单次）
- **`tprog init` + 5–15 次阶段更新**：约 **~400–800 tokens**
- **单任务直接 LLM 开销合计**：约 **~2,000–2,500 tokens**（嵌入 Python / Bash 循环内部的进度上报为 **0 额外 LLM token**）

| 任务规模 | 典型总消耗 | Token 增幅（估算） | 实际收益 | 建议 |
| :--- | :--- | :--- | :--- | :--- |
| **极短单步任务**（<1 分钟） | 20k–50k tokens | **+4% ~ 8%** | 几乎无收益 | ❌ **不要启用** |
| **中等复合任务**（5–15 分钟） | 100k–300k tokens | **+0.5% ~ 2%** | 中～高 | ✅ **推荐** |
| **长耗时批处理 / 多 Agent 并行**（30–110 分钟） | 300k–1M+ tokens | **< 0.5%**（省去 1–2 轮轮询上下文重发后常为**净节省**） | 极高 | ✅ **强烈推荐** |

### 2. “先规划好所有任务”对完成质量是好还是坏？

结论是：**看任务类型——它对执行型长链路明显有益，但对强探索任务如果用得太死会有副作用。**

- **什么时候更好（正向收益）**
  1. **防遗漏尾活**：明确列出验收、清理、部署等收尾阶段，大幅降低“核心写完忘了测试/收尾”的概率。
  2. **提前识别瓶颈与权重**：设置权重会促使 Agent 区分关键路径和轻步骤，更合理地安排并行。
  3. **净化上下文**：把高频循环进度下沉到本地 SQLite，避免用定时轮询和刷屏日志反复污染 LLM 上下文。
  4. **尽早发现卡死**：心跳超时自动标 `STALL`，不必等半小时才发现某个子进程已经挂住。
- **什么时候可能有害（潜在风险）**
  - 在根因不明的**探索型排错**或需求模糊的**原型验证**里，如果强迫 Agent 一开始就写死 10 个细粒度子任务，容易产生**过早承诺偏差**——为了“把计划打勾”沿着错误假设硬走，或者反复改计划造成额外浪费。
- **我们的原则：`tprog` 不强迫瀑布流**
  - 探索初期完全可以先不启用，等路径清晰再建任务。
  - 只先建 2–3 个粗阶段（如 `探查` / `修复` / `验收`），执行过程中随时用 **`tprog sub`** 动态追加子任务、用 **`--total` / `--weight`** 调整规模、用 **`--status skipped`** 跳过废弃分支。

---

## 核心亮点与架构

- **加权进度 & 准确 ETA**：EMA 平滑速率排除建任务瞬间补标的已完成项，强制 `parent_eta >= max(running_etas)`。
- **并发原子累加**：SQLite WAL + `BEGIN IMMEDIATE` 重试，多子进程 / 多 Agent 安全并发 `--inc 1`。
- **无损节流 Helper**：`TaskProgress` 在 `0.3s` 窗口内缓冲 `done` / `pct` / `inc` / `total` / `msg`，退出自动落盘。
- **零外部依赖**：单文件 `~/.local/share/tprog/state.db`，自动识别调用方 Agent，内置 `wal_autocheckpoint` 与终态 passive checkpoint。
- **开箱即用 Skill**：一条 `tprog install-skill` 同步安装到 `~/.agents/skills/task-progress` 并软链到各 Agent 目录。

<p align="center">
  <img src="docs/assets/architecture.png" alt="tprog 架构图 — AI Agents & Scripts → Local SQLite WAL → Live Dashboards" width="100%" />
</p>

> 架构说明：左侧各 Agent 与脚本直写本地 `state.db (WAL)`，右侧终端 `tprog tui`、实时 `tprog web`（变化即推 / 运行中 1s 倒计时 / 空闲 15s 保活）与 `JSON CLI` 随时读取。

---

## 10 秒安装与 30 秒上手

```bash
# 推荐：uv 安装 + 自动注入 Agent Skill
uv tool install git+https://github.com/TaurusGGBOY/tprog.git
tprog install-skill

# 或一键脚本（macOS / Linux）
curl -fsSL https://raw.githubusercontent.com/TaurusGGBOY/tprog/main/install.sh | bash
```

**CLI 上报与看盘：**

```bash
# 1. 单事务原子创建父任务与加权子任务（探索任务可只建 2~3 个粗阶段）
tprog init batch-01 --title "媒体处理流水线" --subs '[
  {"id":"extract","title":"提取音频","total":20,"weight":1,"unit":"files"},
  {"id":"transcribe","title":"批量转录","total":1000,"weight":8,"unit":"segments"},
  {"id":"mux","title":"封装输出","total":1,"weight":1}
]'

# 2. 更新进度（支持 --done / --inc / --pct），完成后标记 done
tprog set batch-01 extract --done 12 --msg "clip_12.mp4"
tprog set batch-01 transcribe --inc 1 --msg "worker-2 finished"
tprog done batch-01 --msg "流水线完成"

# 3. 打开实时看板
tprog tui       # 终端交互式看板
tprog web --bg  # 浏览器打开 http://127.0.0.1:18790
```

**Python 循环内嵌上报（0 额外 LLM Token）：**

```python
from tprog import TaskProgress

with TaskProgress("py-job-01", "批量推理任务") as tp:
    sub = tp.subtask("infer", "执行推理", total=1000, weight=9, unit="条")
    for idx in range(1, 1001):
        # ... 实际处理 ...
        sub.update(inc=1, msg=f"processing #{idx}")
    sub.done("全部完成")
```

---

## 完整参考（按需展开）

<details>
<summary><strong>CLI 完整命令、其他安装方式、并发 Bash 示例与 Web 服务管理</strong></summary>

#### 其他安装与升级方式

```bash
pipx install git+https://github.com/TaurusGGBOY/tprog.git && tprog install-skill
# 或在项目虚拟环境中导入 TaskProgress
uv pip install git+https://github.com/TaurusGGBOY/tprog.git
# 升级到最新版并平滑重启 Web 看板
uv tool upgrade tprog && tprog install-skill --force && tprog web --restart
# 自定义 Skill 目录 / 额外软链
tprog install-skill --dest ~/.agents/skills/task-progress --link-dirs ~/.claude/skills,~/.codex/skills
```

#### Bash 并发 Worker（`--inc 1` 原子安全）

```bash
tprog init encode-job --title "并发转码" \
  --subs '[{"id":"ffmpeg","title":"转码视频","total":16,"unit":"个"}]'

printf '%s\n' ./clips/*.mp4 | xargs -P 4 -I {} sh -c '
  ffmpeg -loglevel error -i "$1" "${1%.mp4}.webm"
  tprog set encode-job ffmpeg --inc 1 --msg "$(basename "$1")"
' _ {}

tprog done encode-job --msg "16 个视频全部完成"
```

#### Web 服务管理

```bash
tprog web --bg                             # 启动 http://127.0.0.1:18790
tprog web --bg --host 0.0.0.0 --read-only  # 局域网只读模式（禁用归档/取消归档/删除）
tprog web --restart                        # 升级后平滑重启
tprog web --status                         # 查看运行状态与 PID
tprog web --stop                           # 停止后台服务
```

#### CLI 命令速查

| 命令 | 说明 |
| :--- | :--- |
| `tprog new [id] --title "..."` | 创建或更新父任务 |
| `tprog init <id> --title "..." --subs '<json>'` | 在单事务内原子创建任务与所有子任务 |
| `tprog sub <id> <sub_id> [--total N --weight W --unit U]` | 执行中动态新增或调整子任务定义 |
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

</details>

<details>
<summary><strong>Web API 与平台说明</strong></summary>

#### Web API

- `GET /api/tasks?all=0|1&agent=...` — 查询任务列表
- `GET /api/tasks/<id>` — 查询单个任务
- `GET /api/stream?all=1` — Server-Sent Events 实时流（建连立即推送首帧）
- `POST /api/tasks/archive-done` — 归档所有终态任务 *（`--read-only` 下返回 403）*
- `POST /api/tasks/<id>/archive` — 归档单个任务 *（`--read-only` 下返回 403）*
- `POST /api/tasks/<id>/unarchive` — 取消归档单个任务 *（`--read-only` 下返回 403）*
- `DELETE /api/tasks/<id>` — 永久删除单个任务 *（`--read-only` 下返回 403）*

#### 平台说明

- 主要面向 **macOS 与 Linux**（交互式 TUI 依赖 POSIX `termios`/`tty`/`select`，Agent 自动识别依赖 `ps`，`tprog web --stop` / `--restart` 使用 `SIGTERM`）。
- `tprog web --bg` 会在端口被占用时立即检测到子进程退出并返回非零状态码。
- 局域网暴露看板（`--host 0.0.0.0`）时，请配合 `--read-only` 关闭写操作接口。

</details>

---

## 开源协议

[MIT](LICENSE)
