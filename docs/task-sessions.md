# Lounge 任务会话

从源码检出安装锁定的 Pi 运行时依赖。需要 Node.js 22.19 或更高版本。

```sh
npm ci --prefix runtime
./bin/lounge --home /path/to/home tui --conversation
```

打开终端界面后，用方向键选择已登记的项目或已保存的任务，按 Enter 打开。也可用 `tui --conversation --project PROJECT` 为指定项目新建任务，或用 `tui --conversation TASK_ID` 返回已有任务。

Enter 将输入发送给 Lounge。F2 查看项目位置、Git 根和登记的指导入口。F3 打开 Home 管理界面，可浏览项目、Preset 和审批。退出该界面后返回对话。Esc 返回任务列表，Ctrl+C 断开终端。已接收的消息继续由守护进程处理。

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
