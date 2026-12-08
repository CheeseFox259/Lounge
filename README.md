# Agent Lounge

> 统一的多 Agent 开发工作台与 Home Repo（开源许可：[`MIT`](LICENSE) · `Copyright (c) 2026 CheeseFox`）。

Agent Lounge 是一个 Home Repo 与跨仓库协调控制面：Pi、Kimi Code、Claude Code、Codex 和 Antigravity 都从这里启动，通过简短索引进入独立业务仓库。公共技能、工作台控制面和跨项目改进在这里版本化；各业务代码、领域知识与 Git 历史仍属于各自目标仓库。

## 核心特性（v0.3）

- **统一终端 TUI 与管理 CLI**：提供对话协调主视图、Home 管理台（项目/知识库/预设/变更审批/系统维护）、派遣面板与终端 Cuckoo 提醒。
- **外部 CLI 零版本准入限制**：支持用户自由安装和升级各 Harness CLI（Pi / Codex / Claude / Kimi / Antigravity），通过运行时协议、参数与沙箱能力探测兼容性，仅将版本用于诊断记录。
- **隔离工作树与强安全边界**：每次受管派遣坚持 `ADR-0004` 逐次人类审批；执行防重入 `fence_epoch` 隔离、PID/PGID/Boot UUID 防复用校验，以及 `AgentSemanticResult` vs `ExecutionReceipt` 双重证据防漂移核验。
- **持久化 Agent 邮箱与轻量可演进规划**：基于 SQLite 版本化迁移（带迁移前 `VACUUM INTO` 备份），提供按 `idempotency_key` 去重与 `queue_only` 安全唤醒的邮箱通信，以及默认零开销、按需可升降级的清单/DAG 规划器。
- **纯本地 FTS5 知识检索与 15 条文档能力**：内置支持中文 bigram 分词与默认密钥脱敏（`redact=true`）的可重建 SQLite FTS5 索引，以及覆盖 PDF / DOCX / XLSX × 5 Harness 的按需受控文档能力路线。

## v1.0 管理入口

在交互终端直接运行 `./bin/lounge --source`（或安装后的 `lounge`）即可打开统一工作区；`./bin/lounge help` 可查看全部 CLI 模块命令。用 `./bin/lounge --source status` 检查当前检出的 Home，或用 `--home` 指定另一个 Home。默认状态只读取本机记录，加入 `--live` 后才会探测各 Harness 的 CLI 版本。交互工作区的界面与 `/` 命令操作见 [TUI 指南](docs/tui.md) 与 [任务会话](docs/task-sessions.md)。

从固定归档安装或接入已有 Home，见 [安装指南](docs/install.md)。项目登记、权限回执、诊断和恢复命令见 [管理 CLI 与运行时契约](docs/lounge-cli.md)。

## 启动

```bash
cd "$HOME/Codefield/Agent_Lounge"
source "$HOME/Codefield/Agent_Lounge/harnesses/codex/lounge.sh"

pi
kimi
claude
codex
```

- Codex 的项目配置不能按路径关闭用户技能；薄 Shell 函数只在客厅目录中禁用与仓库同名的用户副本，其他目录直接调用原生 `codex`。未加载该函数时，原生发现可能报告重复技能。
- Pi 首次发现项目技能时使用交互式 `/trust` 审阅并保存信任；不要用全局默认信任代替审阅。
- Claude Code 和 Codex 首次启动时，需要分别接受 Agent Lounge 的信任提示，之后项目级目录配置才会生效。
- Claude、Codex、Kimi 的配置只授权索引中的具体目录和 `~/Codefield/worktrees`，不修改其他项目。

Antigravity 使用专用主 Agent：

```bash
agy --project Agent_Lounge --agent lounge
```

当前 Antigravity CLI 不会把 `--add-dir` 持久保存到 Project。需要全部跨仓库目录时，使用薄 Shell 函数：

```bash
source "$HOME/Codefield/Agent_Lounge/harnesses/antigravity/lounge.sh"
agent-lounge
```

该函数只组合现有 CLI 参数，不关闭沙箱或扩大全局权限。是否把 `source` 行加入自己的 shell 启动文件由你决定，本仓库不会自动修改。

Claude Code 通过根目录 `CLAUDE.md` 引入 `AGENTS.md`；Kimi Code、Codex、Pi 和 Antigravity 直接读取 `AGENTS.md`。各 Agent 已有的全局配置继续生效。

### 从 Git 检出重建

使用保留符号链接的 Git 检出。`.agents/skills/`、`.claude/skills` 和 Antigravity 插件链接随版本恢复。换设备时，先核对 `repos/` 中的项目位置，再同步 `repos/workspaces.txt`、`.claude/settings.json` 和 `.codex/config.toml` 的目录范围。项目依赖、账户认证和工作区信任由各 Harness 在新设备上办理。

Kimi 的 `.kimi-code/local.toml` 保存在本机。在仓库根目录运行以下命令，按已审阅的目录清单创建该文件。已有本机文件时，命令会停止，请先审阅其中的配置。

```bash
python3 - <<'PY'
import json
from pathlib import Path

manifest = Path("repos/workspaces.txt")
directories = [
    line for line in manifest.read_text().splitlines()
    if line and not line.startswith("#")
]
config = Path(".kimi-code/local.toml")
config.parent.mkdir(exist_ok=True)
with config.open("x") as output:
    output.write("[workspace]\nadditional_dir = [\n")
    for directory in directories:
        output.write(f"  {json.dumps(directory, ensure_ascii=False)},\n")
    output.write("]\n")
PY
```

如果 Antigravity 尚未登记客厅，从客厅目录运行 `agy --new-project`，在原生界面登记当前目录为 `Agent_Lounge`。薄启动函数使用 `~/Codefield/Agent_Lounge`。最后运行 `./tools/check-home.sh` 核对本机的目录范围、技能链接和插件。

## 工作方式

开发 Agent Lounge 本身时，以本仓库为修改和验收范围。项目发现、权限漂移、移除登记和跨仓库联合检查可以在临时 Git 仓库中复验。

从 Agent Lounge 开始业务任务时，按下面的路径定位项目并使用目标项目自己的开发流程。

1. Agent 根据 `AGENTS.md` 选择一个仓库索引。
2. 目标仓库自己的指导文件、架构文档、构建和测试命令保持权威。
3. 跨仓库任务在同一个会话中统一设计，再分别修改和验证。
4. 项目技能产生的 tracker、术语和 ADR 写入目标仓库，不写入 Home Repo。
5. Git 仓库中的开发任务使用独立分支；并行任务在 `~/Codefield/worktrees/` 建立 worktree。非 Git 工作区不自动初始化。
6. 未经明确要求不提交、不推送、不执行远程写入。

需要换 Harness 时，显式交接任务目标、项目与工作树、已确认决策、有效 Preset 或环境引用、验证结果、未解决问题和下一步。以原会话和已有工件为依据，在目标 Harness 的原生入口继续，保留原会话。桌面端的信任、目录授权和恢复需要分别在实际使用的原生界面验证。

当前索引来自 Codex 的本地项目与非归档用户会话记录，最近活跃时间仅用于导航，不代表代码健康度或 Git 提交时间。

### 在一次 Pi 派遣中共享任务工具

创建 Pi 派遣时，若任务已有生成工具，TUI 会列出当前修订。输入要共享的 `TOOL_ID@REVISION`，可用逗号分隔多个修订。预览中核对仓库、工具修订和摘要，再按 `F8` 批准。

```sh
lounge task tool-list TASK --json
lounge task dispatch-propose TASK --project PROJECT --scope SCOPE --role ROLE --instructions 'Run the readiness check' --tool-revision TOOL_ID@1
```

使用 `lounge task tool-receipt TASK --json` 查看调用回执。每次工作 Agent 调用都记录原任务、仓库、派遣、运行和工具修订。

### 验证并整合任务成果

为任务中的目标仓库登记起点和检查命令。使用多个 `--check` 时，Lounge 按给定顺序运行各项检查。

```sh
lounge task integration-configure TASK --project PROJECT --base HEAD --check 'bash scripts/check.sh'
lounge task integration-list TASK --project PROJECT --json
```

配置后，Lounge 按成果结算顺序尝试整合有独立干净提交的合格派遣。登记前已经结算的成果可以通过 `lounge task integrate TASK --project PROJECT --result RESULT_ID --request-id REQUEST_ID` 加入队列。用同一个请求 ID 查询同一回执。组合失败后，使用新的请求 ID 才会重新运行检查。任务 TUI 的仓库详情显示最近的整合回执。

Lounge 分别在独立只读 Git 工作树检查源提交和组合提交。命令使用 macOS 系统工具、当前工作树和 `/usr/bin:/bin`，没有网络、Git 元数据或其他项目目录访问。检查通过后，Lounge 以检查开始时的旧值推进 `refs/heads/lounge/integration/…`，并保留派遣工作树、检查工作树和回执供审阅。

冲突回执保留来源、冲突时的目标提交和文件路径。先在回执指定的派遣工作树查看状态，然后用 `git merge --no-commit TARGET_COMMIT` 准备合并。仓库详情中的 `p` 可以让原 Agent 在同一会话修复最近的冲突。也可以指定回执编号。

```sh
lounge task integration-repair TASK --project PROJECT --sequence RECEIPT_NUMBER --request-id REQUEST_ID
```

审阅 Agent 的修改，显式暂存解决的文件并提交合并。再按一次 `p` 或用新的请求 ID 继续同一冲突，让 Agent 报告已提交的修复。Lounge 分别检查保留双方提交的修复和它与当前目标的组合。需要新 Agent 时，可以从回执中的来源提交发起派遣并单独批准，再在新派遣的工作树准备和解决同一合并。

守护进程在更新整合引用时中断，重启会先显示观察到的结果。选择用新的整合请求重试后，Lounge 才会再运行检查。

### 交付到已授权的本地分支

为任务的每个仓库显式授权已有的本地分支。之后可在该仓库的 TUI 详情按 `d` 交付，或用 CLI 发起单个仓库的交付。

```sh
lounge task delivery-authorize TASK --project PROJECT --branch release
lounge task deliver TASK --project PROJECT --request-id REQUEST_ID
lounge task delivery-list TASK --json
```

Lounge 将当前已验收的集成提交与目标分支组合，在独立工作树重新运行项目检查。目标被检出、有未提交的修改、发生冲突或缺少授权时，回执保留阻塞原因。处理阻塞后，用新的请求 ID 重试该仓库。用 `lounge task delivery-revoke TASK --project PROJECT` 可撤销分支授权。

## 目录

- `AGENTS.md`：轻量入口和跨仓库边界。
- `repos/`：按需读取的项目指针。
- `skills/upstream/`：官方上游技能，当前来源与哈希见锁文件。
- `skills/local/`：跨 Agent 的本地定制或保留技能。
- [按需能力目录](capabilities/pdf-text/README.md) 供显式查找和启用。
- [独立 Reviewer](presets/reviewer.md) 说明 Pi 只读审查的启动方式和证据边界。
- [Preset 分享](docs/preset-sharing.md) 说明可移植定义、公共资源与本机绑定的处理方式。
- [历史 Preset 恢复](docs/preset-recovery.md) 说明如何检查会话绑定、恢复原修订或创建安全分支。
- [Pi Preset 生命周期](docs/preset-lifecycle.md) 说明如何审阅、安装、选择和检查 Minimal Coding 与 Reviewer。
- `harnesses/`：Agent 专属适配；Antigravity 公共技能只引用上游目录，不再拥有其实体。
- `.agents/skills/`、`.claude/skills/`：组合上游和本地技能的项目级入口。
- `docs/retro-ownership.md`：复盘改进的归属和人在回路中原则。

项目生命周期由用户决定或确认。确认后，在 `repos/` 对应项目标题下添加或更新状态行，例如 `` - 状态：`active` ``。支持活跃（`active`）、维护（`maintenance`）、暂停（`paused`）和归档（`archived`）。省略该行表示状态未登记。最近活跃时间仅用于导航，目录授权独立维护。

新增或移除项目时更新分类索引、`repos/workspaces.txt` 和各 Harness 的项目级目录配置。移除登记只更新 Home 中的指针与授权，本地目录和远程仓库仍由原项目管理。项目数量增长后先增加分类索引，不把全部项目说明堆进根入口。

## 更新与验证

全局已安装技能继续使用各自原有安装器。Home 内上游更新需要审查目录差异、保留本地定制并更新 `skills/upstream/matt.lock.json`，不能把某个 Agent 的定制写回上游副本。

完整健康检查：

```bash
./tools/check-home.sh
```

它只读检查项目索引和生命周期状态、实际与嵌套 Git 根、各 Agent 的目录授权一致性、技能链接、固定上游提交及目录哈希，并复用 `agy plugin validate --strict`。不会联网更新、自动修复或修改业务仓库。

开发 Agent Lounge 时，运行 `python3 -B -m unittest discover -s tests` 可在隔离环境复验项目登记、跨仓库授权、技能资源和 Preset。安装 Pi、Kimi Code 和 Poppler 后，可用 `LOUNGE_TEST_PI=1 LOUNGE_TEST_KIMI=1` 开启离线原生夹具。跨仓库夹具使用各自的 Git 工作树，分别运行项目检查与联合验收。真实业务仓库初始化和桌面任务保留为独立验收。

也可单独验证 Antigravity 工作区插件：

```bash
agy plugin validate --strict harnesses/antigravity
```

`.agents/plugins/agent-lounge` 在 Agent Lounge 内优先于同名全局插件。既有全局安装快照不随本次更新改写，因此其他项目的 Antigravity 行为保持不变。

设计依据：[Matt Pocock 的 Home Repo Pattern](https://www.aihero.dev/the-home-repo-pattern)、[技能仓库](https://github.com/mattpocock/skills) 与 [Antigravity 插件文档](https://antigravity.google/docs/build-plugins/)。
架构决策与领域约定：[领域术语表](GLOSSARY.md) · [ADR 目录](docs/adr/0001-separate-upstream-and-local-skills.md) · [支持矩阵](docs/support-matrix.md) · [评测体系](evals/README.md)。

## 许可证（License）

本项目第一方原创代码、文档与资产采用 [MIT License](LICENSE)（`Copyright (c) 2026 CheeseFox`）。
随包集成的第三方开源组件、许可证原文与洁净室上游审计记录见 [第三方来源与许可证](docs/third-party.md) 与 [上游审计基线](docs/research/upstream-audit/README.md)。
