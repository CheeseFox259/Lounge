# Lounge 任务会话

从源码检出安装锁定的 Pi 运行时依赖。需要 Node.js 22.19 或更高版本。

```sh
npm ci --prefix runtime
./bin/lounge --home /path/to/home tui --conversation
```

打开终端界面后，用方向键选择已登记的项目或已保存的任务，按 Enter 打开。也可用 `tui --conversation --project PROJECT` 为指定项目新建任务，或用 `tui --conversation TASK_ID` 返回已有任务。

Enter 将输入发送给输入框显示的接收者。F2 查看项目位置、Git 根和登记的指导入口。F3 打开 Home 管理界面，可浏览项目、Bookshelf、Preset 和审批。退出该界面后返回对话。Esc 返回任务列表，Ctrl+C 断开终端。已接收的消息继续由守护进程处理。

## 审阅 Home 变更

在任务里可以用自然语言查项目登记、Bookshelf 共享知识和 Preset，也可以准备这些内容的变更计划。Lounge 使用现有的 JSON CLI 读取 Home 或生成 Change Plan，工具结果会提供给配置的模型。读和预览保留 Home 文件原样。

会话显示已保存计划的摘要。按 F5 用 Home 审批页审阅最近一份计划，或从 F3 进入审批列表查看其他计划。也可用 `lounge tui --approval DIGEST` 直接打开指定摘要。审阅页显示写入目标、前置条件和文件差异。按 `a` 应用当前显示的摘要，按 `q` 退出。执行前若文件发生变化或计划过期，重新预览并审阅新的摘要。

## 纯终端 Cuckoo

在任务列表或对话中按 `F8` 查看 Cuckoo。终端空间足够时显示 Cream Square 动画。窄屏保留提醒短状态，操作键一致。用方向键挑选提醒后按 `Enter` 打开对应对话，按 `F9` 回到之前的位置和输入草稿。`Ctrl+B` 也可以回城，tmux 默认将它用作前缀键。

纯终端从任务守护进程读取与桌面共用的提醒。Product 已包含终端帧。有需要时，可在 macOS 的源码检出中用 `tools/generate-cuckoo-frames.sh /path/to/char` 对固定 Char 提交重新采样。

## 配置模型

在首次启动该 Home 的任务守护进程前，通过环境变量选择模型：

- Pi 内置提供方使用 `LOUNGE_MODEL_PROVIDER`、`LOUNGE_MODEL_ID` 以及该提供方支持的凭据环境变量。
- OpenAI 兼容端点使用 `LOUNGE_MODEL_BASE_URL`、`LOUNGE_MODEL_ID` 和 `LOUNGE_MODEL_API_KEY`。基础 URL 包含服务所需的版本路径，例如 `/v1`。

变更后运行 `lounge task stop`，再从更新后的环境重新连接。读取列表、打开历史或重新启动守护进程都不会发送模型请求。中断的回复标为 `interrupted`，发送新消息后可继续对话。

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

F4 把另一个已登记的仓库加入当前任务。宽屏左侧常驻任务对话和仓库分组。窄屏按 Tab 打开导航，方向键移动高亮，Enter 打开选中的对话或仓库详情。标题显示当前任务的仓库数和待确认数。

受管 Pi 和 Codex 会话列在各自的仓库下。按 Tab 后可浏览分组，按 Enter 打开选中的会话并切换接收者。输入框显示接收者、仓库和当前分支，分离 HEAD 的工作树显示当前提交。各会话保留自己的草稿和阅读位置。运行忙或当前授权不允许继续时，发送请求会显示原因并保留草稿。

用原有的 `project grant` 和 `door scope` 按各自的摘要批准设备授权和任务范围。打开对应仓库的详情，按 F7 输入该范围的 ID，也可通过 CLI 关联已有批准。

```sh
lounge task add-repository plan-1 docs --json
lounge task link-scope plan-1 --project docs --scope docs-read --json
lounge task repositories plan-1 --json
```

仓库详情显示 Git 根、工作位置、指导入口、已关联的 Harness 和角色范围，以及当前受管操作。详情会自动刷新，也可按 R 重新查询。授权撤销或位置漂移后，对应仓库的范围收紧，其他仓库继续依据自己的批准。对于登记位置未变的仓库，可重新关联范围以接受更新后的批准。

## 派遣内置 Pi

在 Home 中为项目批准 Pi 设备授权，再用 `lounge door scope` 为选定项目和角色批准一个范围。从任务对话按 F6 查看全部派遣，从仓库详情按 F6 查看该仓库的派遣。按 n 填写范围 ID、角色、Git 起点和给 Pi 的指令。建议从 `minimal-coding` 角色和 `HEAD` 开始。

预览显示当前解析到的 Git 提交、计划创建的独立工作树、指令、Preset 修订和有效工具。用 PgUp 或 PgDn 阅读，按 F8 批准本次派遣，按 F9 拒绝。若起点或批准依据在预览后变化，重新提交提案。

运行输出保存在派遣详情中，按 End 看最新输出。关闭 TUI 后派遣继续运行。守护进程停止时，原任务和运行历史保留供查看。工作树保存在该 Home 的 Local State 下，原项目检出的未提交改动不会进入工作树。派遣使用 macOS 沙箱，允许已批准的工作树操作和系统命令，限制网络、Git 元数据和工作树外文件访问。

```sh
lounge task dispatch-propose plan-1 --scope approved-pi --role minimal-coding --instructions '实现任务中的改动' --json
lounge task dispatch-list plan-1 --json
lounge task dispatch-show plan-1 DISPATCH_ID --json
lounge task dispatch-decide plan-1 DISPATCH_ID DIGEST approve --json
```

重试相同派遣和决定会返回原回执。用 `task events` 按任务游标读取 `dispatch.updated` 和 `dispatch.output` 事件。

派遣列表按 c 可提出 Codex 派遣。Codex 会话使用设备的 Native State，并在运行详情显示独立的原生线程与回合。 [Codex 派遣](codex-dispatch.md)

## 将 Pi 的工作树交给 Codex

打开已批准的 Pi 派遣详情，按 w 填写目标 Codex 的可写范围和角色。Lounge 等待当前 Pi 回合结算，并暂停新的继续请求。可按 s 后按 Enter 确认提前停止当前回合，也可在写入权转移前按 x 取消接手。

停笔后按 p 查看简报、原工作树、目标角色和工具。按 F8 单独批准 Codex 派遣后，Codex 在同一工作树继续，Pi 的未提交改动和历史保留。启动失败时，从原 Pi 派遣的 w 页面查看恢复位置。如果目标进程已确认退出，可按 t 生成新的派遣审批。若无法确认旧 Shell 子进程已经退出，界面显示阻塞和原工作树位置。

简报沿用既有 Handoff 的字段校验，并将任务、已知结果、检查和下一步作为目标背景。 [Paseo 交接技能的固定版本](https://github.com/getpaseo/paseo/blob/8be985cb27b6a787e2945df1476c0ed2a22b9a02/skills/paseo-handoff/SKILL.md)

## 异步委派与工作回报

在任务对话中说明要委派的目标。Lounge 可查看当前任务的仓库与已关联范围，选用匹配的角色。需要独立审阅时，可用已批准的 Reviewer 范围并要求提供文件、行号和影响。提出派遣后，在 F6 的详情按 F8 批准对应摘要。父任务可继续处理其他事项。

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
