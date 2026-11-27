# 按需能力 · DOCX 读写

`agent-lounge/docx` 使用本机的 `python-docx` 读取 DOCX 正文中的段落和表格，在新文档写入段落，或把段落追加到已有文档的副本。读取结果是按正文顺序列出的 JSON `blocks`，表格按行列出单元格文本。编辑范围限于追加正文段落。复杂排版和格式保真未验证。库由环境所有者管理，Agent Lounge 发行物包含 [适配器](document.py) 和 [能力声明](capability.json)。 [python-docx 文档](https://python-docx.readthedocs.io/)

## 取得和执行

需要 Python 3.11 或更新版本，以及同一 Python 环境中的 `python-docx` 1.1 或更新版本。可运行 `python3 -I -B -c 'import docx; print(docx.__version__)'` 检查。缺少依赖时将已有且含该库的 Python 环境排在本次任务的 PATH 前面。若设备上没有这样的环境，由环境所有者明确批准后在专用虚拟环境中安装 `python-docx`。Toolbox 的准备和交接不会安装库或联网下载。

以 `lounge capability show docx` 查看能力。按照 [Toolbox 操作](../../docs/lounge-cli.md#按需-capability) 审阅并应用 `lounge capability install docx`。使用 `project grant` 和 `door scope` 批准同一个项目及任务。读取需要 `read,shell`，生成或编辑还需要 `write`。

```sh
lounge capability use docx --harness codex --task report --allow-script --input report.docx
lounge capability use docx --harness codex --task report-edit --allow-script --input report.docx --output report-revised.docx
```

每次先审阅计划，再对同一条命令附加 `--apply DIGEST`。在返回的 `projectPath` 启动相应的原生会话，由终端工具执行交接中的完整 `argv`。交接绑定该次批准的操作和路径。读取直接执行 `argv`，写入在返回的 `argv` 后追加一个或多个 `--text`。路径已在取得计划中确定。读取和编辑使用各自批准的交接。以下用变量表示从两次交接复制的命令数组。

```sh
"${READ_ARGV[@]}"
"${WRITE_ARGV[@]}" --text '已核对预算。'
```

生成新文档时在计划中只给 `--output`。输出文件必须是项目目录中尚不存在的 `.docx`，父目录须存在。Lounge 调用前复查设备授权、任务范围、输入摘要、输出父目录和适配器依赖。适配器拒绝绝对路径、越界路径和符号链接，并以独占方式创建输出。原生 Shell 权限由各 CLI 管理。通过 `document.py --help` 可查看独立适配器的直接用法。

| Harness | 原生取得方式 |
| --- | --- |
| Pi | 在项目会话使用现有 `bash` 工具执行受管交接。 |
| Codex | 在项目会话使用现有 Shell，需写入时使用 `workspace-write`。 |
| Claude Code | 通过现有 `Bash` 执行，逐次审阅命令授权。单次非交互会话可用 `--restricted --permission-mode dontAsk --tools Bash` 并用 `--allowedTools` 授权本次固定命令。 |
| Kimi Code | 通过现有 `Bash` 执行，`cwd` 使用交接中的 `projectPath`。 |
| Antigravity CLI | 在项目目录运行 `agy --sandbox --mode accept-edits`，通过现有 `run_command` 执行受管交接。单次非交互会话的 `--settings` 可用 `command(regex:^…$)` 匹配每条已批准的完整命令。正则部分须转义命令中的元字符。 |

结束后审阅并应用 `lounge capability release docx --harness HARNESS --task TASK`，关闭专用会话并返回普通 Coding 会话。已结束会话中的工具调用和历史由 Harness 保留。

## 原生验证

2026-11-27 从固定开发归档 `44942726955be1ea702514549b364751ef29fa81` 隔离安装，验证了直接调用 DOCX 适配器的旧版交接。五个 CLI 读取同一正文校验文本，向新文件追加已批准的段落。每项均从原生工具事件核对文本和文件名，并用 ZIP 校验及 macOS `textutil` 重开检查正文。原文件摘要一致，两个交接记录均已释放。开发归档 SHA-256 为 `346243beddd18b61671d0b76a27f32952e161477a44246e7005432a72924ea0a`。

| Harness | 模型 | 原生工具和验证方式 |
| --- | --- | --- |
| Pi 1.6.0 | `lounge-fixture/offline` | 受控模型经原生 `bash` 完成两次调用。恢复会话的系统指导和工具投影与对照一致。 |
| Codex 0.172.0 | `unknown` | 真实模型经原生 `command_execution` 执行。任务会话使用 `--ignore-user-config --ephemeral --sandbox workspace-write`。 |
| Claude Code 2.1.332 | `minimax-cn/MiniMax-M3.1-Flash[1m]` | 真实模型经受限会话中的 `Bash` 执行。两条命令分别显式批准，CLI 退出后会话不保留。 |
| Kimi Code 2.7.2 | `lounge-offline` | 回环模型经原生 `Bash` 完成两次调用。恢复会话的系统指导和工具投影与对照一致。 |
| Antigravity CLI 1.5.18 | `unknown` | 真实模型经沙箱内的 `run_command` 执行。仅为该进程提供两条命令及适配器读取规则。 |

DOCX 由 Product 按需登记。安装不添加 Harness 技能、工具定义、扩展或 Hook。Pi 和 Kimi 的原生夹具通过 G1 零增量断言，读取和编辑各启一个短时 Python 进程，普通及恢复会话未启动适配器进程。Codex、Claude Code 和 Antigravity 的普通/恢复会话模型输入投影及增量 Token 仍为 `unknown`。固定开发归档证据位于开发环境的 `.scratch/agent-lounge-v1/evidence/V1-07/`，正式候选需复验。 [G1 性能证据](../../docs/v1.0-g1-evidence.md)
