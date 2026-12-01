# Agent Lounge TUI

TUI 是现有 Agent Lounge 控制面的终端适配器，不是新的 Agent 运行时。原生 Harness 继续负责模型、认证、工具、权限和会话；TUI 复用同一组 Module、Change Plan、Environment Receipt 和恢复接口。

使用 `lounge tui --conversation` 可打开 Lounge 自有任务对话。按 F3 可从对话进入本文的 Home 管理界面。见 [任务会话](task-sessions.md)。

## 启动

```sh
lounge tui
lounge tui wardrobe
lounge tui --task TASK
lounge tui --project PROJECT
lounge tui --read-only
```

源码检出使用 `./bin/lounge --source tui`。裸 `lounge` 仍显示帮助，原有命令和 `--json` 自动化不变。

全屏界面需要交互 TTY、至少 48 列和 8 行；80×24 可完成核心流程。非 TTY 或过小终端会返回确定性错误及 CLI 替代提示。普通启动不执行 live 探测、模型请求、上游检查、全历史扫描或完整 doctor。

首版使用 macOS Python 标准库终端能力，不需要 Textual 或其他新增依赖。

## 页面与按键

- Door：Quick start、受管任务、环境详情、恢复、Handoff 和 Desktop 指引。
- Noticeboard：项目登记、生命周期、设备授权与任务范围。
- Wardrobe：参考和个人 Preset、草稿、修订、准备、选择、默认与分享。
- Toolbox：默认隐藏的 Capability、任务取得、受管调用和释放。
- Workbench：资源、三方候选、验证、非活动安装、修复和回退。
- Bookshelf：共享知识浏览和候选编辑。
- System：Product/Home/Local State、显式诊断、live 探测和产品生命周期。
- Approvals：跨模块计划、完整摘要、前置条件、变更和恢复信息。

| 按键 | 操作 |
| --- | --- |
| `1`–`7` | 切换模块 |
| `j/k`、方向键 | 移动或滚动 |
| `Enter` | 打开对象、Quick start 或当前动作 |
| `/` | 过滤当前目录；Enter 应用，Esc 取消 |
| `m` / `Ctrl+P` | 当前上下文动作与命令面板 |
| `n` | 当前模块新建 |
| `A` | 全局 Approvals |
| `a` | 仅在计划审阅页应用当前精确计划 |
| `Esc` | 返回，不撤销已应用操作 |
| `r` | 重新读取当前本地视图 |
| `?` | 帮助 |
| `q` | 退出 |

文本输入独占字符键，支持中文宽字符。长结果和完整回执可滚动；状态同时使用文字，不依赖颜色。

## Door 两条路径

Quick start 直接启动已配置 Harness，复用既有原生信任和目录配置，不创建受管任务或新增权限。交互式原生进程接管终端，退出后恢复 TUI。

受管任务按 `n` 打开单页表单。提交后逐项准备：

1. 项目登记。
2. 设备授权。
3. 任务范围。
4. Preset 非活动准备。
5. Environment Receipt。

每项先预览再批准，已存在项跳过；应用一项不会自动批准下一项。按 `p` 预览下一项，全部满足后按 `L` 启动。单轮模式显示有界捕获的原生结果；交互模式交还原生终端。

任务详情中：

- `L`：启动已选环境。
- `X`：预览释放环境。
- `R`：预览精确恢复。
- `H`：从人工审阅的 JSON 摘要准备 Handoff。
- `D`：查看 Antigravity Desktop 原生入口和限制。

Reviewer 继续使用现有独立只读契约；普通 Launch 不能绕过它。

## 模块维护

对象详情和 `m` 菜单提供该对象的主要操作。常用快捷键包括 Noticeboard 的 `g` 授权、Wardrobe 的 `i` 准备、Toolbox 的 `i/g/X` 安装/取得/释放、Workbench 的 `p` 预览、Bookshelf 的 `e` 从草稿更新、System 的 `d/l` 诊断/live 探测。

Bookshelf 按 `E` 使用 `$EDITOR` 编辑临时候选。编辑器返回后仍需审批，临时文件保留到会话结束以支持前置摘要复查，并在退出时清理。直接编辑权威文件不属于该受管路径。

Workbench 候选和 Preset 导出等自定义计划同样显示精确摘要；应用时使用原结构化命令，不拼接 Shell。

## 审批与只读模式

审批页显示完整计划摘要、intent、前置条件、CREATE/UPDATE/DELETE、权限、外部影响和恢复方式。应用时把选定完整摘要交给现有 apply 接口。过期、漂移、未知所有者和部分失败不能显示为完整成功。

`--read-only` 禁止持久变更、计划应用、Quick start、受管启动、外部编辑和 Capability 执行；查询、回执、帮助和显式诊断仍可用。

## 只读聚合

TUI 使用以下公共查询，脚本也可使用：

```sh
lounge door list --json
lounge project access PROJECT --json
lounge status --operations --json
```

默认 `status` 不扫描已保存计划。任务摘要只读取已批准任务范围和已有 Environment Receipt，不扫描原生聊天历史。

## 验证边界

组件和伪终端测试覆盖首屏、导航、Quick start、受管任务、精确审批、PDF 取得/释放、自定义 Preset、候选知识编辑、Handoff、中文输入和终端尺寸。真实 Harness、Desktop、不同终端和模型组合仍分别以实际支持证据为准，不能由受控夹具外推。
