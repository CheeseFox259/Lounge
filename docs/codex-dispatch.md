# Codex 派遣

支持用户在 macOS 上自行安装和更新的 Codex CLI（无版本准入限制；通过运行时 App Server 协议与 CLI 能力探测检查兼容性）。先在 Home 批准项目的 Codex 设备授权与角色范围。派遣接受允许读取和 Shell 的范围。范围另有写入权时，原生沙箱允许修改本次派遣的工作树。

在任务 TUI 中按 `Ctrl+G` 打开派遣，按 c 填写 Codex 范围、角色、Git 起点和指令。填写时按 `Ctrl+L` 可以选取 Codex 原生目录里的模型。在提案详情核对模型，再按 `a` 批准或按 `x` 拒绝。已批准的运行详情显示已核对的 Codex 线程、模型和回合，再按 End 查看最新输出。断开 TUI 后可以返回同一任务补读运行结果。

重启守护进程后，Pi 和 Codex 派遣详情都可按 h 查看原生历史。有更早记录时按 o 翻页。原任务仍可审阅待确认的提案。可继续的运行按 r 输入新消息后沿用原派遣、工作树和原生会话。继续前重新核对授权和工作树身份。如果缺少持久历史、旧进程停止证据或原配置，页面显示具体原因。

每次继续的工作结果都有自己的结果 ID，并保留原运行 ID。`lounge task result-read <任务 ID> --run <运行 ID>` 可读到该运行历次结果，转交指定结果时将它的 `id` 作为 `result-publish --run` 的值。

守护进程使用设备上已有的 `CODEX_HOME` 或默认为 `~/.codex`。启动回合前从已批准的工作树读取登记的项目指导文件，并核对 App Server 版本、原生状态目录、工作树和有效原生权限。受管回合使用限定工作树的权限配置，禁用工具的网络访问和原生权限提升。当前范围支持未启用 MCP 服务器的 Codex Native State。守护进程重启时，尚未结算的 Codex 运行标为 `unknown`，等待核实。

## 版本和来源

协议绑定参考历史生成提交 `3d86e43b075adeba2193ec5c22ac92f55afd82e6`（曾由 `codex app-server generate-ts --experimental` 从参考基线 `0.172.0` 生成），运行时仍以实际协议握手、能力探测与字段兼容为准。 [App Server 协议源码](https://github.com/openai/codex/tree/3d86e43b075adeba2193ec5c22ac92f55afd82e6/codex-rs/app-server-protocol)

`runtime/codex/line-reader.ts` 沿用 Paseo 的字节分帧器并适配 Node 的 TypeScript 类型擦除。`runtime/codex/transport.ts` 改编 Paseo 的请求映射、JSONL 读写和退出逻辑，加入原生字符串或数字请求 ID、字节上限、请求超时、同步回执关联和公开的服务端应答入口。移植源固定为 `8be985cb27b6a787e2945df1476c0ed2a22b9a02`，Copyright (c) 2025-present Mohamed Boudra，Apache-2.0。 [Paseo 分帧器](https://github.com/getpaseo/paseo/blob/8be985cb27b6a787e2945df1476c0ed2a22b9a02/packages/server/src/server/agent/providers/jsonl-frame-decoder.ts) · [Paseo 传输](https://github.com/getpaseo/paseo/blob/8be985cb27b6a787e2945df1476c0ed2a22b9a02/packages/server/src/server/agent/providers/codex/app-server-transport.ts)

## 运行接口

- 原生请求由 `createCodexDispatch(onConnect)` 暴露已核对的连接。`CodexTransport.onServerRequest` 保留原始请求 ID 的串或数字类型。`respond`、`reject` 发送应答。`subscribeNotifications` 可另行订阅原生通知，返回取消函数。`closed` 使该连接上的请求失效。
- `Dispatch.codex` 和 `dispatch.updated` 持久保存 Native State、线程、会话、回合、连接代次、模型和权限。若结果为 `unknown`，核实原生历史后再决定是否继续。`initializeCodex` 和 `verifyCodexThread` 提供启动及显式恢复时需要的检查。
- `runCodexTurn` 绑定回合并投影流式文本。消费者遇到 `dispatch.output.replace` 应使用该文本替换前一份输出，普通事件追加内容。
- `CodexTransport.request` 可发送原生中断等操作。匹配回合的终态及 `exited` 确认 App Server 状态。转移写入权还需核实子进程和后台写入。

## 在 TUI 回答原生请求

按 `Ctrl+G` 打开派遣并进入 Codex 运行详情。在出现原生请求时按 `a` 查看，使用方向键选择请求和选项，按 Enter 发送。请求标明原生线程、回合、连接及工作树。命令和文件更改的原生升级提示可按 Codex 提供的选项拒绝或取消，已批准的 Lounge 范围仍然有效。

详情分别显示已发出的决定、原生请求的状态，以及 Codex 报告的工具结果。用户输入的内容不会复制到 Lounge 任务事件。退出并重新打开 TUI 后，可继续回答守护进程仍持有的请求。原生连接结束后，详情显示请求的失效原因。
