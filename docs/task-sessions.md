# Lounge 任务会话

从源码检出安装锁定的 Pi 运行时依赖。需要 Node.js 22.19 或更高版本。

```sh
npm ci --prefix runtime
./bin/lounge --home /path/to/home tui --conversation
```

打开终端界面后，用方向键选择已登记的项目或已保存的任务，按 Enter 打开。也可用 `tui --conversation --project PROJECT` 为指定项目新建任务，或用 `tui --conversation TASK_ID` 返回已有任务。

Enter 将输入发送给 Lounge。F2 查看项目位置、Git 根和登记的指导入口。F3 打开 Home 管理界面，可浏览项目、Preset 和审批。退出该界面后返回对话。Esc 返回任务列表，Ctrl+C 断开终端。已接收的消息继续由守护进程处理。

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

## 派遣内置 Pi

在 Home 中为项目批准 Pi 设备授权，再用 `lounge door scope` 为选定项目和角色批准一个范围。打开任务后按 F6 进入派遣列表，按 n 填写范围 ID、角色、Git 起点和给 Pi 的指令。建议从 `minimal-coding` 角色和 `HEAD` 开始。

预览显示当前解析到的 Git 提交、计划创建的独立工作树、指令、Preset 修订和有效工具。用 PgUp 或 PgDn 阅读，按 F8 批准本次派遣，按 F9 拒绝。若起点或批准依据在预览后变化，重新提交提案。

运行输出保存在派遣详情中，按 End 看最新输出。关闭 TUI 后派遣继续运行。守护进程停止时，原任务和运行历史保留供查看。工作树保存在该 Home 的 Local State 下，原项目检出的未提交改动不会进入工作树。派遣使用 macOS 沙箱，允许已批准的工作树操作和系统命令，限制网络、Git 元数据和工作树外文件访问。

```sh
lounge task dispatch-propose plan-1 --scope approved-pi --role minimal-coding --instructions '实现任务中的改动' --json
lounge task dispatch-list plan-1 --json
lounge task dispatch-show plan-1 DISPATCH_ID --json
lounge task dispatch-decide plan-1 DISPATCH_ID DIGEST approve --json
```

重试相同派遣和决定会返回原回执。用 `task events` 按任务游标读取 `dispatch.updated` 和 `dispatch.output` 事件。
