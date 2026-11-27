# 检查 `implement` 的来源与适用范围

在 Agent Lounge 根目录运行对应命令，读取 JSON 回执。

```bash
./tools/check-home.sh --inspect-skill implement --harness pi
./tools/check-home.sh --inspect-skill implement --harness codex
```

`resolved` 记录 Lounge 解析的选择、适用或排除的定制及其原因。Pi 选择 Perfect Pi 的 `implement`，因为 `perfect-pi-workflow` 只匹配 Pi。Codex 选择 `.agents/skills/implement` 指向的官方上游。`sources` 保留两项权威来源，`observedCopies` 单列默认本机目录里的副本及摘要。`native` 表示当前会话的原生证据，缺失时显示未知。

- 官方版本由 `mattpocock/skills` 所有。Lounge 的 `skills/upstream/matt.lock.json` 固定提交 `6f7f7831a625f040a8e06a0e7954826b87ce775a` 和完整技能目录的 SHA-256。保留符号链接的 Git 检出从 `../../skills/upstream/matt/implement` 恢复工作区副本。
- Pi 定制由 Perfect Pi 所有。其 `716a6fd3ae47caf7b037bf466d3d6482d02e044a` 提交中的 `components.json` 将该定制关联到 Matt 上游提交 `c55ee46073ed923f86ce59a5eb3b6d895095d1b7`。现场核验时，`~/.pi/agent/skills/implement/SKILL.md` 与该 Perfect Pi 提交中的受管文件摘要相同。Perfect Pi 继续负责同步其受管文件，Pi Wardrobe 继续负责原生 Preset 与会话绑定。Lounge 的登记记录的是选择这个独立版本的理由与精确来源。
- 本机也有 `~/.agents/skills/implement` 和 `~/.codex/skills/implement`。Codex 全局定制的 `~/.codex/matt-codex/lineage.json` 记录了它们之间的派生关系。它们在本次检查中属于本机观察记录。

## 独立的原生证据

- Pi 1.6.0 的离线 RPC `get_commands` 在隔离 HOME 中报告一个 `skill:implement`。当项目与用户副本同时存在且项目受信任时，报告路径指向项目上游。显式提供 `--no-skills --skill` 和匹配固定摘要的文件后，RPC 只报告提供的 Perfect Pi 路径。该参数组合会关闭其它自动发现的技能，适用于此单技能验证；日常 Pi 的 Preset 选择仍由 Wardrobe 管理。
- Codex CLI 0.172.0 的原生 `app-server` 在本机默认配置中报告 30 组同名启用技能。项目 `.codex/config.toml` 中的路径禁用项不参与解析；通过 CLI 合并 `skills.config` 后，48 份启用技能不再包含同名项，`implement` 只有仓库副本启用。其他目录的原生启动不追加这些覆盖。证据见 `.scratch/agent-lounge/evidence/ticket-06/`。

以下命令在 Lounge 中显式选择本样本。Pi 命令使用 `observedCopies` 报告为 `matches` 的已安装文件。Codex 薄入口保留现有用户配置，只覆盖客厅中重复的用户副本。

```bash
pi --no-skills --skill "$HOME/.pi/agent/skills/implement/SKILL.md"

source "$HOME/Codefield/Agent_Lounge/harnesses/codex/lounge.sh"
codex
```

## 模型、项目、任务与权限

用 `--project` 和 `--task` 指定登记中使用的标识。`--model-preference` 记录选择意图。模型定制只匹配 `--native-report` 中由调用方提供的会话模型。该 JSON 文件允许 `model`（字符串）和 `writableRoots`（绝对路径数组）两个可选字段。缺失或 `null` 表示未知，空数组表示确认无写入目录。输出明确标注该报告来自调用方。

定制登记在 [`implement.json`](implement.json)。选择器支持共享、Harness、模型、Harness × 模型、项目、任务六种范围。各自使用独立冲突键的变更会保留。同一键的不同值会显示对应的定制身份，返回退出码 `1` 并暂停选择。`restrictWrites` 只与已报告的原生可写目录取交集。项目和任务可定义收紧范围，原生 Harness 执行实际授权。

完整的 `./tools/check-home.sh` 额外检查重复身份、过期基线、引用逃逸与来源重建失败。Perfect Pi 精确提交需已存在于 `~/perfect-pi` 的本地 Git 对象库中。检查只读取这些来源和摘要，无须凭据或远程请求。隔离夹具用 `python3 -B -m unittest discover -s tests -p test_skill_inspection.py` 运行。

## 预览固定上游更新

```bash
./tools/preview-skill.sh implement --upstream-repo /path/to/local/matt-skills --target FULL_COMMIT_SHA
```

本地 Git 仓库需要包含 Lounge 锁定的旧提交、Perfect Pi 登记的上游基线和新目标提交。命令只读 Git 对象。Perfect Pi 的本地内容取自登记的 Perfect Pi 提交。回执同时显示 `components.json` 声明的旧上游路径和固定提交中找到的实际路径，支持 `skills/implement` 到 `skills/engineering/implement` 的迁移。若同一提交出现两个位置，预览停止并报告歧义。官方版本预览完整技能目录。Pi 版本单独预览 Perfect Pi 权威目录中已有的覆盖文件和辅助文件。当前技能、原生设置及启动默认维持原状。

相同内容返回 `NO_CHANGES`，无需生成候选。可审阅的候选返回 `PENDING_REVIEW`。冲突返回 `NEEDS_REPAIR` 并附旧版、本地、新版内容、影响和解决选项。Git 对象缺失、路径无效或登记有误时，`INVESTIGATION_FAILED` 记录输入和诊断。后两种结果使用退出码 `1`。

JSON 回执的 `workbenchDirectory` 指向忽略目录 `.scratch/workbench/` 内一次独立运行。该目录的 `manifest.json` 包含来源、逐文件决定、有效基线、候选文件的模式与摘要，以及静态安装计划。计划列出依赖声明、引用、脚本、待验证的兼容性与风险。`pinnedFiles` 列出从固定来源解析的同级技能及传递依赖文件，`resolutionError` 记录无法生成完整文件清单的原因。验证会比对同一份计划和待打包文件。安装或执行脚本需要另行授权。

审阅人可以用 JSON 文件选择冲突的处理方式，并用相同目标重新预览。键为清单 `decisions` 中的 `resource`，值为该项可用的 `adopt`、`keep-local`、`defer` 或 `retire`。

```json
{"perfect-pi/SKILL.md": "defer"}
```

```bash
./tools/preview-skill.sh implement --upstream-repo /path/to/local/matt-skills --target FULL_COMMIT_SHA --decisions decisions.json
```

`defer` 保留本地内容和该文件自己的旧基线。每次成功预览会生成一份独立的清单和候选文件。后续验证读取 `schemaVersion: 1` 的清单。其 `candidateDigest` 是移除该字段后对按键排序、紧凑 UTF-8 JSON 所作的 SHA-256，文件内容则通过 `artifacts` 中的 `sha256` 与 Git 文件模式绑定。

隔离夹具用 `python3 -B -m unittest discover -s tests -p test_skill_preview.py` 检查。

## 验证、显式试用与恢复

审阅预览清单和物化文件后，将预览返回的 `workbenchDirectory` 与 `candidateDigest` 交给 Workbench。以下操作需要本机 Pi CLI。`verify` 和 `install` 分别确认相同的已审阅摘要。

```bash
./tools/workbench-skill.sh verify "$candidate" --approve "$digest"
./tools/workbench-skill.sh install "$candidate" --approve "$digest"
./tools/workbench-skill.sh use --revision "$digest" --project /path/to/isolated/project
./tools/workbench-skill.sh use --revision "$digest" --project /path/to/project --model provider/model
```

`verify` 核对候选字节、文件模式及引用，按固定 Git 提交解析支持的技能依赖。它在隔离的 Pi 配置中检查原生命令，再经 Pi 的 `read` 工具读取实际候选。`READY_TO_INSTALL` 回执包括实际 Pi CLI 版本、可执行入口与适配器摘要、已解析的文件摘要及检查结果。安装会重跑检查并比较回执。验证失败时，候选目录中的 `verification.json` 保留诊断，可据此调整审阅决定并重新预览。外部依赖安装和候选脚本执行需要后续支持。本地技能正文与依赖被视作数据。

旧预览若缺少 `pinnedFiles`，用相同来源、目标和审阅决定重新生成清单，再批准新的摘要。

安装在 `.scratch/workbench/revisions/` 生成独立修订。`use` 在选定项目目录下开启干净的原生 Pi 会话，回执返回原生会话日志位置。省略 `--model` 时使用离线受控模型完成一次只读验收任务。使用 `--model` 时，在终端开启原生交互会话，从调用环境读取提供商 API key。隔离环境需要显式选择模型及对应凭据。两条路径都显式装载该修订的 Pi 技能及其固定依赖，仅启用 `read` 工具，并记录 Workbench 引用。试用只影响本次命令。Perfect Pi 的安装、Pi Wardrobe 的 Preset、其它项目与 Harness 的启动配置继续由其原有入口管理。

```bash
./tools/workbench-skill.sh health "$digest"
./tools/workbench-skill.sh repair "$digest"
./tools/workbench-skill.sh rollback "$digest"
./tools/workbench-skill.sh remove "$unused_digest"
```

`health` 检查已安装文件及原生任务。`repair` 从安装时保存的固定计划重建同一修订，先在临时位置验证，再替换损坏的安装副本。`rollback` 先验证指定的健康修订，再切换 Workbench 自身的默认修订。之后可省略 `use` 的 `--revision`。默认、原生会话与运行实例均保护引用的修订。这里的恢复范围是该技能运行环境。

本机 Pi 验收可用 `python3 -B -m unittest discover -s tests -p test_skill_workbench.py` 运行。
