# Agent Lounge 快速上手

Agent Lounge 将项目导航、公共知识、任务环境和按需能力放在统一入口。任务由你选择的原生 Harness 执行，项目使用自己的 Git、指导和检查。

## 安装并检查

在 macOS 准备 Python 3.11+ 和至少一种原生 Harness。核对归档随附的 SHA-256 后，将归档解压到空目录。示例从解压目录运行，安装 Codex 的短入口。

```sh
./bin/lounge --home "$HOME/agent-lounge" install --from . \
  --bin-dir "$HOME/.local/bin" --harness codex --dry-run
```

核对计划路径与依赖。去掉 `--dry-run` 生成可应用的计划，随后给同一命令加 `--apply PLAN_DIGEST`，用预览中的完整摘要替换 `PLAN_DIGEST`。让 `$HOME/.local/bin` 位于 PATH 中，运行 `lounge doctor` 和 `lounge help`。在交互终端直接运行 `lounge` 即可进入工作区（通过 `/projects`、`/help` 等命令完成项目登记、初始化、审批与对话），详见 [TUI 指南](tui.md)。已有 Home 的接入见 [安装指南](install.md)。

## 登记项目并启动第一次开发

把下方路径替换为你要工作的 Git 根或独立 worktree。示例假设它有自己的 `AGENTS.md`。每条准备命令都先预览，再用该命令返回的摘要应用。

```sh
lounge project add demo --path /path/to/worktree --guidance AGENTS.md
lounge project grant demo --harness codex --operation read --operation write --operation shell
lounge door scope first-task --project demo --harness codex --role daily-coding \
  --operation read --operation write --operation shell
lounge preset install daily-coding --harness codex
lounge preset use daily-coding --harness codex --task first-task --allow-fallback
```

应用 `preset use` 的审批摘要后再启动。将提示替换为一个具体修改和验收条件。脚本可加 `--non-interactive` 并传入非空 `--prompt`。交互会话可以省略 `--prompt`，在原生界面开始任务。各 Harness 的启动方式见 [管理 CLI](lounge-cli.md)。

```sh
lounge door launch codex --project demo --task first-task --preset daily-coding \
  --prompt '按项目指导完成这次修改，运行项目检查，并报告实际结果。'
lounge status --task first-task --effective
```

结束时审阅并应用 `lounge preset release first-task`。需要重建已选环境时，审阅 `lounge door restore first-task`。需要原生历史时，使用支持记录中的原生恢复入口。各组合的运行边界见 [支持矩阵](support-matrix.md)。

## 按需使用共享资源

- 用 `lounge project list` 和 `lounge project show demo` 查找项目，用 `lounge bookshelf list` 查找 Home 中的共享知识。
- 用 `lounge preset list` 选择角色。内置 Reviewer 有独立只读入口 `lounge door review`。
- 用 `lounge capability search pdf` 查找 PDF。通过 Toolbox 为当前任务逐项准备、审批和释放所需的 [PDF](../capabilities/pdf-text/README.md)、[DOCX](../capabilities/docx/README.md) 或 [XLSX](../capabilities/xlsx/README.md) 能力。
- 遇到中断时运行 `lounge doctor`，再按 [恢复指南](install.md#排查安装) 核对日志和原目标。
