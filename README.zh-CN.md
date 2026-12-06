# claude-teammate

[English](README.md) | 简体中文

这是一个 Claude Code skill。它请另一家厂商的模型检查 Claude 的工作。

- **Codex CLI**（能跑命令）：对已完成的改动做执行型审查（跑测试、构造边界与异常输入、检查非法输入是否被拒绝），对高风险决策给双盲第二意见（`arena`），以及跨厂商调研。
- **Gemini，经 Antigravity CLI `agy` 调用**（只读）：对工作区的过滤副本做审查或给第二意见。默认用你的 Google AI 订阅登录。

实现工作仍由 Claude 做。这个 skill 只负责第二道独立检查。

## 依赖

- [Claude Code](https://docs.claude.com/en/docs/claude-code)
- [Codex CLI](https://github.com/openai/codex)：已登录，并且在 `PATH` 上
- Python 3.11 或更新版本，命令名为 `python3`（只有跑测试需要 pytest）
- `bash`、`jq`、`git`
- 只有 Gemini 路径需要：Antigravity CLI `agy`（在终端运行一次 `agy` 完成登录）和 [`gitleaks`](https://github.com/gitleaks/gitleaks)

已在 macOS 上测试。

## 安装

仓库的目录结构对应 `~/.claude/` 和 `~/.codex/`。把各部分复制到对应位置：

```bash
git clone https://github.com/yangchenghan2515/claude-teammate.git
cd claude-teammate
mkdir -p ~/.claude/skills ~/.claude/scripts ~/.claude/prompts ~/.codex/skills
cp -R skills/teammate skills/codex ~/.claude/skills/
cp scripts/*.py ~/.claude/scripts/
cp prompts/* ~/.claude/prompts/
cp -R codex-skills/codex-teammate ~/.codex/skills/
mkdir -p ~/.claude/skills/teammate/workspace
cp ~/.claude/skills/teammate/templates/task-board-template.md ~/.claude/skills/teammate/workspace/task-board.md
```

检查安装：

```bash
python3 ~/.claude/skills/teammate/scripts/startup_diagnostics.py
```

输出 `fail=0` 表示安装完整。新任务板会报一条 `Next Actor` 警告，这是正常的。

第一次运行前，检查两项设置：

1. **Codex 模型**：模型钉在 `~/.claude/skills/codex/scripts/ask_codex.sh` 的 `model="..."`。把它改成你的 Codex 账号能用的模型。只想换一次时，在命令前设 `CODEX_MODEL=<型号>`。
2. **沙盒**：`codex_workflow.py` 要联网，还要往 `~/.claude/` 写状态文件，所以 Claude Code 的 Bash 沙盒会拦它。在 `~/.claude/settings.json` 里只放行这一个脚本（`sandbox.excludedCommands` 和 `permissions.allow`，收窄到脚本路径）。

## 使用

在 Claude Code 里输入 `/teammate`，或直接说，例如：

- 「让 Codex 对这次改动做执行型审查。」
- 「让 Codex 对这个设计给一份双盲第二意见。」
- 「让 Gemini 只读审一下 `src/`。」

Claude 先跑 preflight 检查，再派发任务，然后对照原文核实结果。汇报分三部分：问了什么、Codex 或 Gemini 的回答、Claude 自己的判断。

发给 Gemini 之前，`ask_gemini.py --dry-run` 会列出将要发送的文件。疑似密钥文件、软链接和 agent 配置目录一律不发。gitleaks 命中时，脚本停止运行。

## 测试

```bash
cd ~/.claude/skills/teammate/scripts && python3 -m pytest -q
python3 ~/.claude/scripts/codex_workflow_test.py
python3 ~/.claude/skills/teammate/scripts/ask_gemini_selftest.py
python3 -I ~/.claude/skills/codex/scripts/ask_codex_selftest.py   # 约 1.5 分钟，用假的 codex 替身
```

## 目录

```
skills/teammate/        skill 本体：SKILL.md、ARCHITECTURE.md、scripts/、templates/
skills/codex/           放 scripts/ask_codex.sh（Codex 派发桥）的支持目录
scripts/                codex_workflow.py 及辅助脚本（装到 ~/.claude/scripts/）
prompts/                提示词模板（装到 ~/.claude/prompts/）
codex-skills/           Codex 侧的 skill（装到 ~/.codex/skills/）
```

## 已知限制

- **Codex 能看到整个工作区。** Codex 读文件前没有任何过滤，所以工作区里的 `.env` 等密钥可能发给 OpenAI。写模式下 Codex 不经确认就执行命令，也能读工作区外的文件。审不可信或含密钥的代码时，拼一个只含必要文件的快照，并用 `--read-only`。
- **Gemini 的过滤是拒发名单。** 它拦截疑似密钥文件名、部分敏感目录和 gitleaks 命中。不符合这些规则的数据（例如纯文本里的个人信息）照样会发出。请看 `--dry-run` 的清单。
- **Codex 和 Gemini 的输出不可信。** 里面可能带着被审代码里埋的指令。SKILL.md 要求 Claude 把它当数据读。
- `codex_workflow.py` 不限制 `--workspace`，也不限制 arena 轮数和并行 worker 数。
- 对来路不明的 `.git` 目录（来自压缩包，不是正常 clone）跑 `git diff`，可能执行该仓库配置的 filter。

## 出处与许可证

本项目派生自 UIengF 的 `claude-codex-teamwork`。原仓库已下线；[Charlesaitime/claude-codex-teamwork](https://github.com/Charlesaitime/claude-codex-teamwork) 还留着一份副本，没有许可证文件。上游许可证无法确定。

- `yangchenghan2515` 新写的文件和全部修改，按 [Apache License 2.0](LICENSE) 授权。`LICENSE` 只覆盖这些部分，不覆盖上游代码。
- 上游代码的权利仍归原作者。每个源文件的文件头写明属于哪种情况，详见 [NOTICE](NOTICE)。
- 再分发时，请保留 `NOTICE` 和各文件头。

如果你是原作者，对许可有疑问，请开 issue。

与 Anthropic、OpenAI、Google 均无关联。
