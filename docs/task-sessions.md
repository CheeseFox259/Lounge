# Lounge 任务会话

从源码检出安装锁定的 Pi 运行时依赖。需要 Node.js 22.19 或更高版本。

```sh
npm ci --prefix runtime
./bin/lounge --home /path/to/home
```

安装独立发布包后，直接运行 `lounge` 即可进入工作区，也可用 `--project PROJECT` 或 `--conversation TASK_ID` 定位。按 `/` 可打开斜杠命令补全，按 `Tab` 补全命令或切换焦点。

`Enter` 将输入发送给当前对话，或执行输入的 `/` 命令（支持 `/help`、`/status`、`/context`、`/cost`、`/new`、`/clear`、`/switch`、`/rename`、`/compact`、`/fork`、`/stop`、`/copy`、`/export` 等）。Lounge 正在回复时，`Enter` 提交转向，`Alt+Enter` 将消息排到下一轮，`Esc` 或 `/stop` 请求中断。空闲时 `Esc` 保留当前对话及草稿。用 `/switch`（或 `/resume`）切换对话，用 `Ctrl+C` 或 `/quit` 断开。已接收的消息继续由守护进程处理。

WarpOSS 0.1.0 的拼音组字可跨流式重绘，并用空格选词上屏。该版本在组字时也可能把 `Esc` 传给终端，导致当前 Lounge 回合同时中断。需要使用 Cuckoo 的字母快捷键时，若按键被输入法接收，可切换回英文输入源。

使用 `/env`（或 `/permissions`）可查看项目位置、设备授权、任务范围和 Environment Receipt；使用 `/home`、`/projects`、`/kb`、`/presets` 与 `/approvals` 可浏览和审批 Home 与项目资源。

## 审阅 Home 变更

在任务里可以用自然语言查项目登记、Bookshelf 共享知识和 Preset，也可以准备这些内容的变更计划。Lounge 使用现有的 JSON CLI 读取 Home 或生成 Change Plan，工具结果会提供给配置的模型。读和预览保留 Home 文件原样。

会话显示已保存计划的摘要。输入 `/approvals` 打开审批面板查看和批准计划，也可用 `lounge --approval DIGEST` 直接打开指定摘要。审阅页显示写入目标、前置条件和文件差异。执行前若文件发生变化或计划过期，重新预览并审阅新的摘要。

## 纯终端 Cuckoo

在 Lounge、Home 面板或 Lounge 打开的原生终端中按 `Ctrl+]` 或点击提醒计数打开 Cuckoo。提醒列表每行显示状态和来源。用上下键选择本页提醒，左右键翻页，按 `Enter` 打开，`X` 忽略，`Esc` 交还焦点。Lounge 在页头显示计数，原生终端的计数位于底部。在原生终端打开 Cuckoo 后按 `G` 回城。Lounge 提醒跳转后用 `Ctrl+B` 恢复之前的页面和输入草稿。Lounge 也支持 `Ctrl+T` 打开 Cuckoo。

终端从任务守护进程读取提醒。Codex 原生 TUI 的审批通知用于定位会话，打开后在原生界面处理。成功定位会消费该提醒，定位失败会保留。当前 Codex 只向终端发出提醒文本，已在原生界面处理的请求仍可能留在 Cuckoo，可按 `X` 忽略。后台 Codex 委派的审批提醒随结构化请求状态更新。

Product 已包含终端 Cuckoo 像素鸟的逐帧素材，由内置的 `runtime/assets/cuckoo/cuckoo-idle.rgba.gz` 提供。

## 打开与接回原生终端

输入 `/terminal` 打开原生 CLI 终端入口，可按各 CLI 的原生配置和权限启动 Pi、Codex，以及本机已有的 Claude Code、Kimi Code 和 Antigravity 入口。选择正在运行的条目会接回原 tmux pane 和输入。Pi 或 Codex 退出后有可核对的 Native State 时，可按界面提示显式续作历史。

在 `/env` 中选择已准备的 Pi 或 Codex 范围进入受管终端，可读取模型目录或沿用 CLI 默认模型，并在审阅工作树、角色、操作、Preset、模型和起始指令后确认启动。配置或授权漂移时需要重新审阅。受管终端目前要求 macOS 和受支持的直接启动回执，兼容性原因会显示在启动页。接回和续作会重新核对设备授权与环境回执。

## 配置模型

在任务对话中输入 `/models`（或 `/model`）打开模型面板，也可用 `/models <模型名>` 快速切换已保存模型，或输入 `/settings`（`/config`）进入设置中心。首次连接供应商时选择平台和模型并粘贴密钥即可保存到当前 Home 对应的本机任务状态目录（权限为 `0600`）。支持 MiniMax 国际站 / 中国站、OpenAI、Anthropic、Google Gemini、DeepSeek 和 OpenRouter。 [MiniMax 国际站模型文档](https://platform.minimax.io/docs/guides/text-generation) · [MiniMax 中国站模型文档](https://platform.minimax.cn/docs/guides/text-generation)

不同供应商各自保存密钥。为已配置的站点添加模型时，直接按 `Enter` 复用密钥。选中已保存的模型后按 `e` 可更新该供应商的密钥。输入密钥时界面只显示掩码。配置保存在当前 Home 对应的本机任务状态目录，文件权限为 `0600`。密钥不进入 Home、任务历史、派遣或命令行参数。保存后可立即发送消息，无需重启守护进程。

私有 OpenAI 兼容端点继续使用 `LOUNGE_MODEL_BASE_URL`、`LOUNGE_MODEL_ID` 和 `LOUNGE_MODEL_API_KEY` 环境变量。基础地址应包含服务所需的版本路径，例如 `/v1`。此前保存的自定义配置仍可选用或更新密钥。

方向键选择已保存的模型，按 `Enter` 用于当前任务，按 `d` 设为 Home 默认。输入框显示选中的模型，回复记录保留本轮模型 ID。任务目录里打开同一个面板可设置 Home 默认。删除供应商的最后一个模型会同时删除其保存的密钥，仍引用该模型的任务需要重新选择。

```sh
lounge task model-save minimax MiniMax-M3.1-Flash
lounge task model-list --task TASK_ID
lounge task model-select minimax/MiniMax-M3.1-Flash --task TASK_ID
lounge task model-select openai/MODEL_ID
```

`model-save` 默认在终端内提示输入密钥。自动化可用 `--api-key-stdin` 从标准输入读取，或用 `--reuse-key` 复用 Lounge 已存的密钥。旧的 `LOUNGE_MODEL_*` 环境变量在没有保存模型时仍可给 Lounge 对话提供默认模型。已有旧 Pi 运行需要原有绑定才能继续。

### 查看和选择 CLI 原生模型

模型设置页的 `p`、`c`、`u`、`k`、`a` 分别查看 Pi、Codex、Claude Code、Kimi Code 和 Antigravity 报告的模型。脚本可用 `lounge task model-catalog HARNESS --json`。原生凭据与默认模型继续在各 CLI 管理。Pi 原生目录通过 `pi --list-models` 读取，包含 Pi 启动时由扩展注册的模型。受管 Pi 派遣使用受管目录，可用 `lounge task model-catalog pi --managed --json` 查看。

新建 Pi 或 Codex 派遣时按 `Ctrl+L`，可按 `/` 筛选，再用方向键和 `Enter` 选模型。审批会显示所选模型，批准后才启动回合。受管 Pi 使用原生 Pi 模型、已配置凭据和缓存目录，扩展提供的模型可通过 Pi 自己的启动路径使用。受管 Codex 从 App Server 的 `model/list` 读取目录，并检查 `thread/start` 实际返回的模型。继续已有运行时沿用原模型。

在 Home 的「快速启动」选中 CLI，或在已准备好的授权项目任务页，按 `v` 浏览并选择新会话的模型。已有绑定的原生会话可按 `L` 继续。命令行可用 `lounge door launch HARNESS --project PROJECT --task TASK_ID --preset ROLE --model MODEL_ID`。此参数只用于本次启动。CLI 的目录可能因认证、版本或网络不可用，界面会显示诊断。

[Pi 自定义模型配置](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/models.md) · [Codex App Server 模型目录](https://learn.chatgpt.com/docs/app-server#list-models-modellist) · [Antigravity CLI 模型参数](https://antigravity.google/docs/cli/headless/)

现有 `lounge tui`、`lounge door launch`、设备授权、Preset 和各 Harness 的原生入口照常使用。对话及顺序事件保存于对应 Home 的 Local State，模型收到用户输入及该任务的对话历史。

## 结构化入口

```sh
lounge task start PROJECT --id plan-1 --json
lounge task list --json
lounge task show plan-1 --json
lounge task send plan-1 --message '梳理这次任务' --request-id turn-1 --json
lounge task events plan-1 --after 0 --json
lounge task connect plan-1
```

`show` 返回快照和 `lastSeq`。随后用 `events --after` 从该游标补读，处理完事件后保存新的 `lastSeq`。同一任务内，使用相同的 `--request-id` 和正文重试会返回原回执。相同请求 ID 搭配不同正文时返回冲突。回执表示消息已持久接收，完整回复通过快照或事件读取。

`home.plan.previewed` 事件提供已保存的 Home Change Plan 摘要。任务快照在有对应事件时将这些引用列在 `homePlans` 中。

## 在同一任务中管理多个仓库

输入 `/add-repo` 可以把另一个已登记的仓库加入当前任务，按 `Tab` 可在当前任务关联的仓库工作树间切换，输入 `/env` 可查看与管理当前仓库环境与范围。

原生终端和后台派遣记录保存在当前任务下，通过 `/terminal` 与 `/dispatch`（或 `Ctrl+G`）查看。Lounge 输入框显示当前项目、分支和模型，分离 HEAD 的工作树显示当前提交。

用原有的 `project grant` 和 `door scope` 按各自的摘要批准设备授权和任务范围，再在 `/env` 中关联已批准的范围，也可通过 CLI 关联已有批准。

```sh
lounge task add-repository plan-1 docs --json
lounge task link-scope plan-1 --project docs --scope docs-read --json
lounge task repositories plan-1 --json
```

仓库详情显示 Git 根、工作位置、指导入口、已关联的 Harness 和角色范围，以及当前受管操作。详情会自动刷新，也可按 R 重新查询。授权撤销或位置漂移后，对应仓库的范围收紧，其他仓库继续依据自己的批准。对于登记位置未变的仓库，可重新关联范围以接受更新后的批准。

## 派遣内置 Pi

在 Home 中为项目批准 Pi 设备授权，再用 `lounge door scope` 为选定项目和角色批准一个范围。从任务对话按 `Ctrl+G` 查看全部派遣，从仓库详情按 `Ctrl+G` 查看该仓库的派遣。按 n 填写范围 ID、角色、Git 起点和给 Pi 的指令。建议从 `minimal-coding` 角色和 `HEAD` 开始。

预览显示当前解析到的 Git 提交、计划创建的独立工作树、指令、Preset 修订和有效工具。用 PgUp 或 PgDn 阅读，按 `a` 批准本次派遣，按 `x` 拒绝。若起点或批准依据在预览后变化，重新提交提案。

运行输出保存在派遣详情中，按 End 看最新输出。关闭 TUI 后派遣继续运行。守护进程停止时，原任务和运行历史保留供查看。工作树保存在该 Home 的 Local State 下，原项目检出的未提交改动不会进入工作树。派遣使用 macOS 沙箱，允许已批准的工作树操作和系统命令，限制网络、Git 元数据和工作树外文件访问。

```sh
lounge task dispatch-propose plan-1 --scope approved-pi --role minimal-coding --instructions '实现任务中的改动' --json
lounge task dispatch-list plan-1 --json
lounge task dispatch-show plan-1 DISPATCH_ID --json
lounge task dispatch-decide plan-1 DISPATCH_ID DIGEST approve --json
```

重试相同派遣和决定会返回原回执。用 `task events` 按任务游标读取 `dispatch.updated` 和 `dispatch.output` 事件。

派遣列表按 c 可提出 Codex 派遣。Codex 会话使用设备的 Native State，并在运行详情显示独立的原生线程与回合。 [Codex 派遣](codex-dispatch.md)

## 接手后台运行的原生终端

在已批准的派遣详情按 `t`，选择接手所用的任务范围和角色。Lounge 等待原运行结算并核实旧写入者和 Shell 子进程已停止。可按 `s` 提前申请停笔，或在交接前按 `x` 取消。

按 `p` 预览原工作树、交接简报、原生配置和启动摘要，再按 `Enter` 确认。同一个 Harness 在原工作树打开受管 tmux 终端，源派遣及回报仍可查看。授权或配置变化时需重新预览。若终端启动失败，回到派遣详情查看错误并重试已确认的接手。

## 将 Pi 的工作树交给 Codex

打开已批准的 Pi 派遣详情，按 w 填写目标 Codex 的可写范围和角色。Lounge 等待当前 Pi 回合结算，并暂停新的继续请求。可按 s 后按 Enter 确认提前停止当前回合，也可在写入权转移前按 x 取消接手。

停笔后按 p 查看简报、原工作树、目标角色和工具。按 `a` 单独批准 Codex 派遣后，Codex 在同一工作树继续，Pi 的未提交改动和历史保留。启动失败时，从原 Pi 派遣的 w 页面查看恢复位置。如果目标进程已确认退出，可按 t 生成新的派遣审批。若无法确认旧 Shell 子进程已经退出，界面显示阻塞和原工作树位置。

简报沿用既有 Handoff 的字段校验，并将任务、已知结果、检查和下一步作为目标背景。 [Paseo 交接技能的固定版本](https://github.com/getpaseo/paseo/blob/8be985cb27b6a787e2945df1476c0ed2a22b9a02/skills/paseo-handoff/SKILL.md)

## 异步委派与工作回报

在任务对话中说明要委派的目标。Lounge 可查看当前任务的仓库与已关联范围，选用匹配的角色。需要独立审阅时，可用已批准的 Reviewer 范围并要求提供文件、行号和影响。提出派遣后，在派遣详情按 `a` 批准对应摘要。父任务可继续处理其他事项。

Pi 退出后，完成、阻塞或失败的回报进入原会话。可以在对话里询问回报证据，再决定下一步。启动后断开 TUI 不影响运行。恢复后的历史保留已有结果和被中断的尝试。用 `--retry-of DISPATCH_ID` 指定新尝试替代哪次已经批准的派遣。新尝试使用独立工作树和独立确认，前一尝试晚些收到的结果标记为 `late`。

```sh
lounge task run-status plan-1 --json
lounge task event-wait plan-1 --after 15 --dispatch DISPATCH_ID --wait-ms 5000 --json
lounge task result-read plan-1 --run RUN_ID --json
lounge task result-publish plan-1 --run RUN_ID --request-id handover-1 --note '下一步补齐审阅清单' --json
```

`event-wait` 补读同一任务的派遣与结果事件，可选短暂等待。处理完返回页后使用 `lastSeq` 继续。每个运行产生一个 `result.recorded`，引用任务、仓库、派遣、运行和原生会话。已有结果可以用 `result-publish` 转交给原任务并添加备注，同一请求 ID 和内容返回同一回执。

开发宿主可通过任务上下文使用 `run.status`、`dispatch.request`、`event.wait`、`result.read` 和 `result.publish`。`dispatch.request` 保存待人工确认的提案。`result.publish` 引用宿主已结算的结果。回报中 `evidence.git` 是宿主在运行退出后的工作树观察。 `checks` 记录派遣期间实际执行的沙箱命令和退出码。整合时要在选定提交和组合候选上运行所需检查。

角色选择、后台继续工作和返回结果的交互沿用了 Paseo 的编排做法。 [Paseo 编排技能的固定版本](https://github.com/getpaseo/paseo/blob/8be985cb27b6a787e2945df1476c0ed2a22b9a02/skills/paseo/SKILL.md)
