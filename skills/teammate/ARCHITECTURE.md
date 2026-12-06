# Teammate 协作架构详解

> Claude Code 与 Codex CLI 的对等协作系统——基于共享任务板的结构化协议

---

## 目录

1. [系统概述](#1-系统概述)
2. [核心设计原则](#2-核心设计原则)
3. [架构总览](#3-架构总览)
4. [共享模块层](#4-共享模块层)
5. [串行工作流](#5-串行工作流)
6. [并行工作流](#6-并行工作流)
7. [统一入口](#7-统一入口)
8. [状态机协议](#8-状态机协议)
9. [任务板](#9-任务板)
10. [Handoff 协议](#10-handoff-协议)
11. [通信机制](#11-通信机制)
12. [Max Mode 工作流](#12-max-mode-工作流)
13. [Default Mode 工作流](#13-default-mode-工作流)
14. [协商模式](#14-协商模式)
15. [文件清单](#15-文件清单)
16. [并发安全](#16-并发安全)
17. [Windows 兼容性](#17-windows-兼容性)

---

## 1. 系统概述

Teammate 是一个让 Claude Code 和 Codex CLI 以**对等队友**身份协作的系统，而非简单的"主从"关系。

### 核心能力

- **双向通信**：Claude 可以派发任务给 Codex，Codex 也可以通过 consult 通道主动咨询 Claude
- **结构化交接**：每次协作都有标准化的 handoff 协议，确保上下文不丢失
- **状态机驱动**：5 种协议状态（PLAN/EXECUTE/REVIEW/BLOCKED/PLAN_CHANGE）控制协作流程
- **串行与并行**：支持单任务串行执行和多任务并行调度
- **冲突检测**：并行模式下自动检测文件写入冲突

### 与官方插件的区别

| 维度 | 官方 Codex 插件 | Teammate |
|------|-----------------|----------|
| 通信方向 | 单向（Claude → Codex） | 双向（Claude ⇄ Codex） |
| 协作模式 | 纯执行者 | 对等队友，可阻塞、可反驳、可协商 |
| 状态管理 | 无 | 5 状态有限自动机 |
| 并行支持 | 无 | ThreadPoolExecutor 并行调度 |
| 任务板 | 无 | Markdown 结构化共享状态 |

---

## 2. 核心设计原则

### 2.1 文件驱动

所有协作状态都落在文件上，而非进程内存：

- `task-board.md` — 共享任务板（单一事实源）
- `messages.jsonl` — 通信日志
- `next-actor.json` — 轮次标记
- `parallel-runs.jsonl` — 并行运行事件

这意味着任何一方崩溃后，另一方可以从文件恢复状态继续工作。

### 2.2 最小侵入

串行入口保持在 `~/.claude/scripts/codex_workflow.py`，并行调度保持在 `parallel_scheduler.py`。共享能力只沉淀为任务板、状态机、咨询和诊断模块，串行路径中的 prompt 组装、Codex 调用、输出解析和 handoff 提取仍内联在 `codex_workflow.py`。

### 2.3 向后兼容

- `codex_workflow.py` 是统一入口，支持 `serial`、`parallel`、`max`、`arena`、`record-phase`
- 旧的 `implement` / `fix` / `refactor` / `test` / `research` 命令仍可用，但会映射为 `serial --intent ...` 并打印弃用警告
- `parallel_scheduler.py` 仍可作为并行调度器直接运行，也可由 `codex_workflow.py parallel --tasks ...` 转调

---

## 3. 架构总览

```
┌─────────────────────────────────────────────────────────────────┐
│                        用户 / Claude Code                        │
│                          (主控方)                                │
└──────────────────────────┬──────────────────────────────────────┘
                           │
         ┌─────────────────┼─────────────────┐
         │                 │                 │
         ▼                 ▼                 ▼
┌─────────────────┐ ┌─────────────────┐ ┌─────────────────┐
│codex_workflow.py│ │parallel_scheduler│ │ consult_claude  │
│  (统一入口)      │ │   .py (并行)     │ │   .py (咨询)    │
└────────┬────────┘ └────────┬────────┘ └────────┬────────┘
         │                   │                   │
         ├──────────┬────────┴────────┬──────────┘
         │          │                 │
     ┌───▼────────┐ │        ┌────────▼────────┐
     │compose_prompt││        │ sync_task_board │
     │.py (prompt) ││        │ .py (任务板读写)│
     └───┬────────┘ │        └────────┬────────┘
         │          │                 │
     ┌───▼────────┐ │        ┌────────▼────────┐
     │ask_codex.sh│ │        │ state_machine.py│
     │(调 Codex)  │ │        │ (状态机引擎)    │
     └───┬────────┘ │        └─────────────────┘
         │          │
     ┌───▼────────┐ │
     │ Codex CLI  │ │
     │ (外部进程) │ │
     └────────────┘ │
                    │
     ┌──────────────┘
     │   │
     │   ▼
     │   ┌──────────────────┐    ┌──────────────────┐
     ├───│ task-board.md    │    │ messages.jsonl   │
     │   │ (共享任务板)      │    │ (通信日志)        │
     │   └──────────────────┘    └──────────────────┘
     │
     │   ┌──────────────────┐    ┌──────────────────┐
     ├───│ consult inbox   │    │parallel-runs.jsonl│
     │   │ (按需创建)       │    │ (并行事件日志)    │
     │   └──────────────────┘    └──────────────────┘
     │
     │   ┌──────────────────┐    ┌──────────────────┐
     └───│ query_board.py   │    │ startup_diag...  │
         │ (历史查询)        │    │ (启动诊断)        │
         └──────────────────┘    └──────────────────┘
```

---

## 4. 共享模块层

### 4.1 codex_workflow.py — 统一入口与串行编排

**路径：** `~/.claude/scripts/codex_workflow.py`

统一入口脚本。串行工作流的 prompt 组装、Codex 调用、输出解析、handoff 提取、任务板更新和 inbox 检查都在此文件内联实现；`parallel` 与 `arena` 模式由它转调对应 teammate 脚本。

| 函数 | 功能 | 返回值 |
|------|------|--------|
| `compose_prompt(template, task, files, refs, repo, zh)` | 调用 `compose_prompt.py` 组装 prompt | `str`（prompt 文本） |
| `dispatch_codex(prompt_text, workspace, session_id, read_only)` | 通过 Git Bash 调用 `ask_codex.sh` | `(returncode, stdout, stderr)` |
| `parse_codex_output(stdout)` | 解析 Codex 输出中的 session_id、output_path | `(session_id, output_path, raw_events_path)` |
| `read_codex_content(output_path)` | 读取 Codex 输出文件（含 MSYS 路径转换） | `str` |
| `extract_handoff(text)` | 从 Codex 输出中提取 `===HANDOFF===` 块 | `dict \| None` |
| `check_inbox_status()` | 检查 inbox 是否有待处理咨询 | `dict` |
| `update_task_board(task, template, task_board)` | 记录 dispatch、更新任务状态与 Next Actor | `None` |
| `record_phase(phase_type, subject, body, task_board)` | 记录 `record-phase` 事件 | `None` |

**关键设计：**
- `dispatch_codex()` 使用 `input=prompt_text.encode("utf-8")` 避免 Windows cp936 编码问题
- `max` 在代码层强制 `intent=research` 和 `read_only=True`，prompt 复用 serial 模板
- `arena` 在代码层强制 `read_only=True`，并转调 `arena.py`

### 4.2 sync_task_board.py — 任务板持久化层

**路径：** `~/.claude/skills/teammate/scripts/sync_task_board.py`

封装任务板解析、原子写入、Comm Log、任务状态、Next Actor 和协议字段更新。

| 函数 | 功能 | 保护机制 |
|------|------|----------|
| `read_task_board(path, fail_closed)` | 解析 Markdown 任务板 | 只读 |
| `write_task_board(path, board)` | 原子写回任务板 | FileLock + os.replace |
| `append_comm_log(...)` | 追加 Communication Log | FileLock |
| `update_task(...)` | 更新 Active Tasks | FileLock |
| `set_next_actor(...)` | 更新 Next Actor | FileLock |
| `set_mode(...)` | 更新协议 Mode | FileLock |
| `set_current_step(...)` | 更新当前步骤 | FileLock |

### 4.3 其他 teammate/scripts 模块

| 文件 | 职责 |
|------|------|
| `state_machine.py` | 5 状态协议与合法转换校验 |
| `consult_claude.py` | Codex → Claude 咨询通道，写入 inbox 与任务板 |
| `parallel_scheduler.py` | 并行任务加载、依赖调度、worker 输出读取、结果聚合 |
| `preflight.py` | 基础环境预检 |
| `startup_diagnostics.py` | 更完整的启动诊断与路径/命令检查 |
| `query_board.py` | 按条目、方向、关键词或上下文查询任务板历史 |

---

## 5. 串行工作流

**入口：** `~/.claude/scripts/codex_workflow.py`

### 5.1 执行流程

```
用户请求 → Claude 分析 → codex_workflow.py
  │
  ├── Step 1: compose_prompt()     # 组装 prompt
  ├── Step 2: dispatch_codex()     # 调 Codex，同步等待
  ├── Step 3: extract_handoff()    # 提取 handoff
  └── Step 4: check_inbox()        # 检查 Codex 咨询
  │
  └── 输出协作报告（5 个 section）
```

### 5.2 CLI 接口

```bash
python codex_workflow.py serial --intent <intent> --task "..." [options]

# intent: implement | fix | refactor | test | research
# mode: serial | parallel | max | arena | record-phase
# options:
#   --task / -t       任务描述（必填）
#   --intent          serial 模式意图（serial 必填）
#   --files / -f      相关文件（可重复）
#   --refs / -R       参考信息（可重复）
#   --repo / -r       仓库路径
#   --workspace / -w  Codex 工作目录
#   --board / -b      任务板路径（默认 workspace/task-board.md）
#   --zh              使用中文模板
#   --read-only       只读模式
#   --dry-run         只组装 prompt，不实际执行
#   --output / -o     保存结果到文件
#   --tasks           JSON 任务列表（切换到并行模式）
#   --max-workers     并行 worker 数（默认 3）
#   --timeout         每任务超时秒数（默认 300）
#   --fail-fast       任一失败则取消后续
#   --agents          arena agent 数（默认 3）
#   --rounds          arena 轮数（默认 2）
```

旧命令 `implement`、`fix`、`refactor`、`test`、`research` 仍可调用，但会被映射为 `serial --intent ...` 并打印弃用警告。例如：

```bash
python codex_workflow.py fix --task "..."
# 等价于
python codex_workflow.py serial --intent fix --task "..."
```

### 5.3 输出格式

```markdown
# Claude <-> Codex Collaboration Result

## 1. Claude's Design & Prompt
（组装后的 prompt）

## 2. Codex's Implementation
（Codex 的输出）

## 3. Handoff Summary
（提取的 handoff 块）

## 4. Inbox Status
（是否有待处理咨询）

## 5. Claude Synthesis & Review
（待 Claude 填写的审查模板）
```

---

## 6. 并行工作流

**入口：** `~/.claude/skills/teammate/scripts/parallel_scheduler.py`

### 6.1 设计动机

串行模式一次只能执行一个 Codex 任务。当有多个相互独立的子任务时，并行调度可以显著缩短总执行时间。

### 6.2 执行流程

```
plan.json → parallel_scheduler.py
  │
  ├── load_parallel_plan()          # 加载任务列表
  ├── validate_independence()       # 检查 write_scope 冲突
  ├── prepare_workspaces()          # 初始化子任务目录
  │
  ├── ThreadPoolExecutor 并行调度
  │     ├── Worker 1: compose → ask_codex.sh → 返回结果
  │     ├── Worker 2: compose → ask_codex.sh → 返回结果
  │     └── Worker N: ...
  │
  ├── aggregate_results()           # 串行写主任务板
  │     ├── 更新 task 状态
  │     ├── 追加 Comm Log
  │     ├── 合并 Decisions
  │     ├── 写 parallel-runs.jsonl
  │     └── 设置 Next Actor = Claude, mode = REVIEW
  │
  └── format_summary()              # 输出汇总报告
```

### 6.3 并发模型：ThreadPoolExecutor

选择理由：
- 任务瓶颈在外部 Codex 子进程等待（I/O 型），不是 Python CPU 计算
- 线程比进程更轻量，无 pickling / Windows spawn 复杂度
- 能直接复用现有 `dispatch_codex()` 函数

### 6.4 依赖感知调度

```python
def ready_tasks():
    for task_id in sorted(pending):
        spec = by_id[task_id]
        # 依赖全部完成 → 可以启动
        if all(dep in results for dep in spec.depends_on):
            ready.append(spec)
        # 依赖有失败 → 直接标记 blocked
        elif any(dep in results and results[dep].status != "completed"
                 for dep in spec.depends_on):
            results[task_id] = _blocked_result(spec, "failed dependencies")
    return ready
```

调度器在每轮循环中：
1. 检查哪些任务的依赖已满足 → 标记为 ready
2. 从 ready 列表中取任务提交到线程池
3. 等待 `FIRST_COMPLETED` 事件
4. 收集结果，更新状态，继续下一轮

### 6.5 冲突检测

`validate_independence()` 检查 `write_scope` 字段：

```python
# 两个独立任务写同一文件 → 冲突警告
[
  {"task_id": "a", "write_scope": ["src/x.py"]},
  {"task_id": "b", "write_scope": ["src/x.py"]}
]
# → "write_scope conflict on src\x.py: a, b"

# 有依赖关系的任务写同一文件 → 不警告（串行执行）
[
  {"task_id": "a", "write_scope": ["src/x.py"]},
  {"task_id": "b", "depends_on": ["a"], "write_scope": ["src/x.py"]}
}
# → 无警告
```

### 6.6 Worker 不写任务板

这是并发安全的关键设计：

| 操作 | 谁执行 |
|------|--------|
| 调 compose_prompt.py | Worker 线程 |
| 调 ask_codex.sh | Worker 线程 |
| 解析输出 | Worker 线程 |
| 提取 handoff | Worker 线程 |
| **写 task-board.md** | **主调度器（串行）** |
| **写 messages.jsonl** | **主调度器（串行）** |
| **写 parallel-runs.jsonl** | **主调度器（串行）** |

Worker 只返回 `ParallelTaskResult` 数据结构，所有文件写入在主线程完成。

### 6.7 Plan JSON 格式

```json
[
  {
    "task_id": "fix-parser",
    "template": "fix",
    "task": "Fix parser bug in src/parser.py",
    "files": ["src/parser.py"],
    "write_scope": ["src/parser.py"],
    "depends_on": [],
    "read_only": false,
    "zh": false
  },
  {
    "task_id": "add-tests",
    "template": "test",
    "task": "Add unit tests for parser",
    "files": ["tests/"],
    "write_scope": ["tests/test_parser.py"],
    "depends_on": ["fix-parser"]
  }
]
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `task_id` | 否 | 唯一 ID（自动生成如 `01-fix-abc12345`） |
| `template` | 是 | implement / fix / refactor / research / test |
| `task` | 是 | 任务描述 |
| `files` | 否 | 相关文件列表 |
| `refs` | 否 | 参考信息 |
| `write_scope` | 否 | 允许修改的文件路径（冲突检测用） |
| `depends_on` | 否 | 依赖的 task_id 列表 |
| `read_only` | 否 | 只读模式 |
| `zh` | 否 | 中文模板 |

---

## 7. 统一入口

**路径：** `~/.claude/scripts/codex_workflow.py`

`codex_workflow.py` 是当前统一入口，模式由第一个位置参数选择：

```bash
# 串行
python codex_workflow.py serial --intent implement --task "..." --files "..."

# 并行
python codex_workflow.py parallel --tasks plan.json --max-workers 3

# Max Mode：强制 research + read_only，prompt 复用 serial 模板
python codex_workflow.py max --task "..." --files "src/"

# Arena Mode：强制 read_only，转调 arena.py 多 agent 辩论
python codex_workflow.py arena --task "..." --agents 3 --rounds 2

# 记录 Claude 阶段事件，不派发 Codex
python codex_workflow.py record-phase --subject "..." --body "..."
```

`parallel` 模式由 `codex_workflow.py` 校验派发确认后转调 `parallel_scheduler.main()`；`arena` 模式转调 `arena.py`。模式细节以 `SKILL.md` 的用户工作流说明为准，避免多处重复维护。

---

## 8. 状态机协议

**引擎：** `~/.claude/skills/teammate/scripts/state_machine.py`

### 8.1 五种状态

```
                    ┌──────────┐
                    │   PLAN   │
                    └────┬─────┘
                    ┌────┴─────┐
                    ▼          ▼
              ┌──────────┐  ┌──────────┐
              │ EXECUTE  │  │ BLOCKED  │
              └────┬─────┘  └────┬─────┘
              ┌────┴─────┐       │
              ▼          ▼       │
        ┌──────────┐ ┌──────────┐│
        │  REVIEW  │ │PLAN_CHANGE│
        └────┬─────┘ └────┬─────┘
             │            │
             └──────┬─────┘
                    ▼
              回到 PLAN
```

### 8.2 状态含义

| 状态 | 含义 | 谁在行动 |
|------|------|----------|
| **PLAN** | 双方共同制定计划、约束、文件范围 | Claude + Codex |
| **EXECUTE** | Codex 按冻结的计划实现，Claude 协调进度 | Codex（Claude 协调） |
| **REVIEW** | Claude 审查 Codex 输出 | Claude |
| **BLOCKED** | 任一方可更新任务板描述阻塞原因 | 任一方 |
| **PLAN_CHANGE** | 任一方可提出计划变更 | 任一方 |

### 8.3 状态转换

```python
TRANSITIONS = {
    PLAN:         [EXECUTE, BLOCKED],
    EXECUTE:      [REVIEW, BLOCKED, PLAN_CHANGE],
    REVIEW:       [PLAN, EXECUTE, BLOCKED],
    BLOCKED:      [PLAN],
    PLAN_CHANGE:  [PLAN, EXECUTE],
}
```

### 8.4 写权限矩阵

每个状态下，谁能写什么：

| 状态 | board | steps | workspace |
|------|-------|-------|-----------|
| PLAN | both | both | none |
| EXECUTE | **claude** | **codex** | **codex** |
| REVIEW | **claude** | none | none |
| BLOCKED | both | none | none |
| PLAN_CHANGE | both | none | none |

`both` = Claude 和 Codex 都可以写
`none` = 任何人都不能写

---

## 9. 任务板

**路径：** `~/.claude/skills/teammate/workspace/task-board.md`

### 9.1 结构

```markdown
Version: 1.0

## Mission
（共享目标描述）

## Protocol State
- **Mode:** EXECUTE
- **Current Step:** 1
- **Step Owner:** Codex

## Active Tasks
| ID | Description | Assignee | Status | Priority |
|----|-------------|----------|--------|----------|
| fix-parser | Fix parser bug | Codex | in_progress | high |

## Communication Log
### [2026-05-12T10:00:00] Claude -> Codex
**Subject:** Dispatched (fix)
**Body:** ...

### [2026-05-12T10:05:00] Codex -> Claude
**Subject:** Codex completed (fix)
**Body:** ...

## Shared Context
### Decisions
- Used recursive descent parser instead of regex

### Discoveries
- None

### Conventions
- None

## Next Actor
- **Next:** Claude
- **Reason:** Codex completed (fix)
- **Last Updated:** 2026-05-12T10:05:00
```

### 9.2 原子写入

所有写入通过 `sync_task_board.py` 的 `write_task_board()` 函数：

1. 获取 `FileLock`
2. 写入临时文件
3. `os.replace()` 原子替换
4. 释放锁

### 9.3 Comm Log 自动裁剪

Communication Log 最多保留 50 条。超出时最旧的条目被移除。

---

## 10. Handoff 协议

**实现：** `~/.claude/scripts/codex_workflow.py` 内联提取；并行结果由 `parallel_scheduler.py` 聚合

### 10.1 格式

每次 Codex 任务完成，输出末尾必须包含：

```text
===HANDOFF===
Completed:
- Fix parser bug in src/parser.py
- Add error handling for malformed input
Pending:
- Update documentation
Decisions:
- Used recursive descent instead of regex for better error messages
Files:
- src/parser.py (rewrote parse_expression function)
- tests/test_parser.py (added 3 edge case tests)
Risks:
- None
Questions:
- Should we support Unicode identifiers?
===END===
```

### 10.2 提取逻辑

`codex_workflow.py` 的 `extract_handoff()` 使用正则匹配：

```python
match = re.search(r"===HANDOFF===\n(.*?)===END===", text, re.DOTALL)
```

如果未找到显式 handoff 块，会回退到启发式解析（最后 80 行）。

### 10.3 应用到任务板

串行完成后由 `codex_workflow.py` 汇总输出并更新任务板；并行完成后由 `parallel_scheduler.py` 在主线程聚合 worker 结果并更新任务板：

1. 追加到 Comm Log
2. 将 Decisions 合并到 Shared Context
3. 设置 Next Actor 为目标方
4. 并行模式写入 `parallel-runs.jsonl`

---

## 11. 通信机制

### 11.1 通信通道总览

| 方向 | 工具 | 模式 |
|------|------|------|
| Claude → Codex | `codex_workflow.py` 内联 `dispatch_codex()` | 同步等待 |
| Codex → Claude | `consult_claude.py` | 写入 inbox + 任务板 |
| 事件日志 | `codex_workflow.py` / `sync_task_board.py` | append-only JSONL + 任务板 |
| 并行事件 | `parallel_scheduler.py` | append-only JSONL |

### 11.2 消息格式

```json
{
  "type": "comm_log",
  "entry_type": "dispatch",
  "timestamp": "2026-05-12T10:00:00",
  "direction": "claude->codex",
  "subject": "Dispatched (fix)",
  "body": "...",
  "session_id": "abc123",
  "output_path": "/path/to/output.md"
}
```

### 11.3 Consult 通道

Codex 在执行过程中遇到阻塞时，可以主动咨询 Claude：

```bash
python consult_claude.py \
  --mode teammate-consult \
  --board "~/.claude/skills/teammate/workspace/task-board.md" \
  "我遇到了 X 问题，应该用方案 A 还是方案 B？"
```

支持 5 种模式：
- `teammate-consult` — 通用咨询
- `teammate-plan` — 协作规划
- `teammate-debug` — 调试帮助
- `teammate-review` — 代码审查
- `teammate-research` — 研究报告

---

## 12. Max Mode 工作流

适用于大规模重构、深度研究、跨多模块方案设计。

### 12.1 PLAN Phase

```
用户需求
  │
  ├── Claude 分析需求，明确目标、范围、约束、验收标准
  │
  ├── Claude 生成方案 A
  │
  ├── Codex 独立生成方案 B（codex_workflow.py max，代码层强制 read_only）
  │
  ├── Claude 对比 A 和 B，标注分歧
  │
  ├── 协商（可能多轮）直至达成共识
  │
  └── 最终 Plan 展示给用户确认
```

**关键规则：**
- 必须用 `max` 让 Codex 独立出方案；代码层会强制 `intent=research` 和 `read_only=True`
- 对比时必须标注哪些同意、哪些有分歧
- 协商结果必须包含三部分：Claude 方案、Codex 方案、Claude 审查意见

### 12.2 Execute Phase

```
最终 Plan
  │
  ├── Claude 拆分为可执行步骤
  │
  ├── 如果步骤独立 → 并行执行（parallel --tasks plan.json）
  │   如果步骤有依赖 → 串行执行
  │
  ├── 每阶段 Claude 审查 Codex 输出
  │
  ├── 如果需要调整 → 回到 PLAN Phase
  │
  └── 所有步骤完成 → 最终审查
```

---

## 13. Default Mode 工作流

适用于单文件修改、bug 修复、简单重构。

```
用户请求 → Claude 分析 → codex_workflow.py serial --intent <intent> --task "..."
  │
  └── 串行 4 步流程
      ├── compose_prompt
      ├── dispatch_codex
      ├── extract_handoff
      └── check_inbox
  │
  └── Claude 审查 + 展示给用户
```

---

## 14. 协商模式

适用于简历、文档等非编码内容的修改。作为轻量 PLAN Phase。

```
1. Claude 分析需求，确定修改方向
2. codex_workflow.py serial --intent research --read-only 发给 Codex
3. Codex 返回评估和建议
4. Claude 审阅，标注同意/分歧
5. 需要时多轮来回
6. 最终版本展示给用户
```

---

## 15. 文件清单

### 共享模块（teammate/scripts/）

| 文件 | 行数 | 职责 |
|------|------|------|
| `sync_task_board.py` | ~1000 | 任务板读写（原子操作、FileLock、状态机集成） |
| `state_machine.py` | ~90 | 5 状态协议引擎 |
| `consult_claude.py` | ~150 | Codex→Claude 咨询通道 |
| `parallel_scheduler.py` | ~750 | 并行调度核心（ThreadPoolExecutor + 依赖感知 + 结果聚合） |
| `arena.py` | ~650 | 多 agent 只读辩论与最终报告生成 |
| `preflight.py` | ~30 | 基础环境预检 |
| `startup_diagnostics.py` | ~350 | 启动诊断、路径检查、命令检查 |
| `query_board.py` | ~120 | 任务板历史查询 |

### 入口脚本（scripts/）

| 文件 | 行数 | 职责 |
|------|------|------|
| `codex_workflow.py` | ~650 | 统一入口 CLI（serial / parallel / max / arena / record-phase） |
| `compose_prompt.py` | ~200 | prompt 模板组装 |
| `check_inbox.py` | ~80 | inbox 检查 |
| `respond_codex.py` | ~100 | 回复 Codex 咨询 |
| `file_lock.py` | ~80 | 跨平台文件锁（Windows msvcrt / Unix fcntl） |

### 数据文件（workspace/）

| 文件 | 说明 |
|------|------|
| `task-board.md` | 共享任务板（单一事实源） |
| `task-board.md.lock` | 任务板锁文件 |
| `messages.jsonl` | 通信日志 |
| `messages.jsonl.lock` | 通信日志锁文件 |
| `next-actor.json` | 轮次标记 |
| `next-actor.json.lock` | 轮次标记锁文件 |
| `parallel-runs.jsonl` | 并行运行事件日志 |

---

## 16. 并发安全

### 16.1 文件锁机制

`file_lock.py` 提供跨平台 advisory file lock：

```python
with FileLock(path):
    # 临界区
    # Windows: msvcrt.locking
    # Unix: fcntl.flock
```

- 创建 `.lock` 同名侧文件
- 可重入（同一线程可多次获取）
- 10 秒超时，50ms 轮询

### 16.2 并行模式的并发策略

| 层面 | 策略 |
|------|------|
| Worker 线程 | 不写任务板，只返回结果 |
| 主调度器 | 串行写所有文件 |
| 任务板 | FileLock + 原子替换 |
| JSONL | FileLock + append + fsync |
| 依赖关系 | 调度器在主线程检查，无竞态 |

### 16.3 为什么 Worker 不能写任务板

如果多个 Worker 同时调用 `set_next_actor()` 或 `set_mode()`：
- 最后一个写入的会覆盖前面的
- 全局 Next Actor 和 mode 会被错误设置
- 任务板状态不一致

所以只有主调度器写任务板，Worker 只做"计算"不做"持久化"。

> 2026-11-25 起，Next Actor 和 mode 本来就只是日志：不同会话的派发可以并行，最后一个写入者覆盖前面的。是否空闲、能不能派发，由 `preflight.py` 按进程表判目录冲突决定（见 SKILL.md Step 1）。本节说的「Worker 不写任务板」仍然成立，理由变成避免日志交错。

---

## 17. Windows 兼容性

### 17.1 Git Bash 查找

```python
def find_bash():
    # 1. 环境变量 CODEX_BASH
    # 2. PATH 中的 bash
    # 3. 常见安装路径
    #    C:\Program Files\Git\bin\bash.exe
    #    C:\Program Files (x86)\Git\bin\bash.exe
```

### 17.2 编码处理

```python
# dispatch_codex 中：
result = subprocess.run(
    cmd,
    input=prompt_text.encode("utf-8"),  # 不用 text=True，避免 cp936 编码问题
    capture_output=True,
    text=False,
)
stdout = result.stdout.decode("utf-8", errors="backslashreplace")
```

### 17.3 MSYS 路径转换

```python
def normalize_msys_path(path):
    # /c/Users/... → C:\Users\...
    if path.startswith("/") and len(path) > 2 and path[2] == "/":
        drive = path[1].upper()
        rest = path[2:].replace("/", "\\")
        return f"{drive}:{rest}"
```

### 17.4 文件锁

```python
# Windows: msvcrt.locking
# Unix: fcntl.flock
# 统一接口：FileLock(path) 上下文管理器
```

---

## 附录：快速参考

### 常用命令

```bash
# 串行执行
python ~/.claude/scripts/codex_workflow.py serial --intent implement --task "..." --files "..."

# 并行执行
python ~/.claude/scripts/codex_workflow.py parallel --tasks plan.json --max-workers 3

# Max Mode
python ~/.claude/scripts/codex_workflow.py max --task "..." --files "src/"

# Arena Mode
python ~/.claude/scripts/codex_workflow.py arena --task "..." --agents 3 --rounds 2

# 旧别名（弃用，会映射为 serial --intent）
python ~/.claude/scripts/codex_workflow.py fix --task "..."

# 检查 inbox
python ~/.claude/scripts/check_inbox.py

# 回复 Codex
python ~/.claude/scripts/respond_codex.py --reply "..." --continue

# 运行测试
cd ~/.claude/skills/teammate/scripts && python -m pytest -v

# 并行 smoke test
python ~/.claude/skills/teammate/scripts/parallel_scheduler.py plan.json --max-workers 2
```

## Arena 内部机制（从 SKILL.md 移入）

### Max Mode 流程概要

#### PLAN Phase
1. Claude 与用户沟通，明确目标、范围、约束
2. 用 `codex_workflow.py max --task "..." --zh` 让 Codex 独立生成计划
3. Claude 对比两份计划，标注分歧，与 Codex 协商至共识
4. 最终 Plan 展示给用户确认

#### Execute Phase
1. Claude 拆分 Plan 为步骤，负责编排和质量控制
2. Codex 按步骤执行编码、测试
3. Claude 审查输出，处理咨询和阻塞
4. 若需调整，回到 PLAN Phase

### Arena 辩论模式

用于关键技术决策分歧，需要多视角独立评估的场合（技术选型、架构评审、高风险方案）。

> ⚠️ **启动要求**：arena 依赖 `parallel_scheduler`（需 Python ≥3.11）。用 3.11+ 的解释器启动，并确保 `codex` 在 PATH 上。worker 靠 `sys.executable` 继承解释器。

#### 入口

```bash
python3 ~/.claude/skills/teammate/scripts/arena.py \
  --task "辩论主题" \
  --files "相关文件" \
  --agents 3 \
  --rounds 2 \
  --timeout 300
```

推荐使用统一入口 `codex_workflow.py arena --task "..." --agents 3 --rounds 2`；`arena.py` 保留为底层直接入口。

#### 预置角色（默认 3 个，最多 5 个）

| 角色 | 视角 | 类型 |
|------|------|------|
| architect | 设计连贯性、接口、可维护性、集成风险 | 提案 |
| critic | 正确性、遗漏证据、边界条件、不安全假设 | **质疑** |
| pragmatist | 简化实现、兼容性、可测试性、交付风险 | 提案 |
| performance | 运行时成本、并发、可伸缩性、资源使用 | 提案 |
| security | 安全、隐私、数据暴露、抗滥用 | **质疑** |

通过 `--roles-json` 可传入自定义角色定义，覆盖默认角色。

#### 流程

```text
Round 1: 并行分派（每个 agent 独立执行）
  agent-0 (architect)  → Recommended Solution + Critique of Opponent + objections
  agent-1 (critic)     → Recommended Solution + Critique of Opponent + objections
  agent-2 (pragmatist) → Recommended Solution + Critique of Opponent + objections
  注：opponents 在 session 初始化时随机静态分配

Round 2: 修订与回应
  agent-0 → Revised Solution + Response to Objections
  agent-1 → Revised Solution + Response to Objections
  agent-2 → Revised Solution + Response to Objections
  每条 objection 需要标记 status: resolved | unresolved
    
Coordinator Merge（内置裁决逻辑）:
  1. 汇总 Round 2 的 revised solution 作为共识方案
  2. 遍历 Round 1 所有 objections：
     - 对方在 Round 2 回应了 → 检查 status 和是否有新证据
       - resolved → 标记为 "resolved"
       - unresolved → 标记为 "unresolved minority report"
     - 无人回应 → 标记为 "unresolved minority report"
  3. 输出最终 Arena Report
```

#### 输出产物

```
Arena Report 包含：
  - 共识/合并方案（Consensus / Merged Solution）
  - 异议状态列表（Resolved / Unresolved Minority Report）
  - Minority Reports（未解决异议的详细记录）
  - 各 agent 输出快照

文件产物：
  .arena/{session_id}/
    ├── metadata.json      # Session 配置
    ├── phase_snapshots/
    │   ├── round_1.json   # Round 1 完整输出
    │   └── round_2.json   # Round 2 完整输出
    └── final_report.md    # 最终 Arena Report
```

#### 其他模式的差异

| 方面 | 其他模式 | Arena 模式 |
|------|---------|-----------|
| 入口 | `codex_workflow.py serial/max/parallel` | `codex_workflow.py arena` |
| 参与者 | 1 个 Codex 实例 | 多个 Codex agent（默认 3） |
| 轮次 | 单次分派 | 多轮辩论（默认 2） |
| 输出 | handoff 块 | Arena Report + objection 裁决 |
| 写文件 | 是（除 `serial --intent research` 或 `--read-only`） | 否（`read_only=True`，仅产生报告） |
| 适用场景 | 执行型审查、调研；用户点名的实现 | 技术决策、架构评审、高风险方案评估 |
