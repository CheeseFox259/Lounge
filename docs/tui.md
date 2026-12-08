# Agent Lounge TUI

TUI 是 Agent Lounge 的统一终端工作区。原生 Harness 继续负责各自仓库内的代码编辑、认证与会话；TUI 复用同一组 Home 索引、Change Plan、Environment Receipt、任务会话与派遣/交付接口。

在交互终端直接运行 `lounge`（或 `lounge tui`）即可打开统一工作区。使用 `--project PROJECT`、`--conversation TASK`、`--approval DIGEST` 可直接定位项目、对话或待审批计划；`--read-only` 进入只读内存/查看模式。详细对话与派遣交互见 [任务会话](task-sessions.md)。

## 启动

```sh
lounge
lounge --project PROJECT
lounge --conversation TASK
lounge --approval DIGEST
lounge --read-only
lounge help
```

源码检出运行 `./bin/lounge --source`。管道或 `--json` 等非交互调用仍返回 CLI 帮助，现有子命令和 `--json` 自动化不变。

统一工作区需要交互 TTY 与足够的终端尺寸（使用 `--ignore-size` 可跳过尺寸检查），并依赖 Product 随附或本机可用的 Node.js 22.19+ 运行时。

## 导航与常用 `/` 命令

工作区默认保持对话主视图，Home 与项目管理面板通过 `/` 命令按需打开（输入 `/` 触发自动补全提示，按 `Tab` 补全或 `↑`/`↓` 选择后 `Enter` 执行）：

- 对话与上下文：`/new`（`/clear`、`/reset`）、`/switch`（`/resume`）、`/rename`（`/name`）、`/compact`、`/fork`（`/clone`）、`/stop`（`/abort`）、`/copy`、`/export`、`/status`（`/context`、`/cost`、`/usage`）
- 派遣与交付：`/dispatch`、`/timeline`、`/approve`、`/deny`、`/auto-approve`、`/tools`、`/codex`、`/queue`、`/env`（`/permissions`）、`/add-repo`、`/terminal`、`/review`、`/deliver`、`/cleanup`
- Home 管理：`/home`、`/projects`（`/init`）、`/scan`、`/add-project`、`/kb`（`/bookshelf`、`/knowledge`）、`/presets`（`/capabilities`）、`/approvals`、`/doctor`（`/system`）
- 设置与帮助：`/settings`（`/config`）、`/models`（`/model`）、`/reload`、`/cuckoo`、`/help`（`/commands`、`/hotkeys`、`/?`）、`/quit`（`/exit`）

常用全局快捷键：

| 按键 | 操作 |
| --- | --- |
| `Tab` | 空行时切换焦点或循环项目工作树；输入 `/` 时补全命令 |
| `Enter` | 发送消息或执行当前 `/` 命令（流式回复中提交转向） |
| `Shift+Enter` | 换行 |
| `Alt+Enter` | 将消息排入下一轮队列 |
| `Ctrl+G` | 打开后台派遣面板 |
| `Ctrl+J` | 打开时间线中的最新派遣运行 |
| `Ctrl+]` / `Ctrl+T` | 打开终端 Cuckoo 提醒面板 |
| `Esc` | 返回上一层浮层或请求中断当前回复 |
| `Ctrl+C` | 退出 TUI（保留后台守护进程） |

## 审批与只读模式

- 审批浮层（`/approvals` 或 `lounge --approval DIGEST`）显示完整计划摘要、intent、前置条件、文件变更、`externalEffects` 与恢复方式。
- `--read-only` 禁止持久变更、计划应用、发送写操作及更改目录配置；只读查询、`/help`、`/status`、`/copy`、`/export` 与浏览面板仍可使用。

## 只读聚合

脚本和 TUI 共用以下只读查询：

```sh
lounge door list --json
lounge project access PROJECT --json
lounge status --operations --json
```
