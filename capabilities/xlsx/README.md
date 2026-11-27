# XLSX 工作簿读取与分析

`agent-lounge/xlsx` 使用 [openpyxl](https://openpyxl.readthedocs.io/en/stable/) 以只读方式解析项目中的 `.xlsx` 文件。实测 openpyxl 3.1.5，采用 MIT 许可证。`python3` 和该解释器隔离模式可导入的 `openpyxl` 由设备维护者提供。Agent Lounge 不安装依赖。

## 取得和恢复

普通 Minimal Coding 和 Daily Coding 不注册 XLSX 技能摘要、工具 schema、Hook 或 Extension。先用 `lounge capability show xlsx` 查看定义，再按 [Toolbox 流程](../../docs/lounge-cli.md#按需-capability) 审批准备和取得。任务需要 `read` 和 `shell` 权限，并显式传入 `--allow-script --input reports/harbor.xlsx`。读取输出使用 stdout。该能力没有写入策略。

| CLI | 调用方式 |
| --- | --- |
| Pi | 按需使用现有 `bash` 工具。 |
| Codex | 按需使用现有命令执行工具。 |
| Claude Code | 按需使用现有 `Bash` 工具。 |
| Kimi Code | 按需使用现有 `Bash` 工具。 |
| Antigravity CLI | 在项目目录中使用沙箱会话的 `run_command`。用会话级 `--settings` 允许执行本次批准的完整命令。 |

在取得结果的 `projectPath` 下执行完整 `argv`。交接已绑定取得时审阅的工作簿。可在同一个 `argv` 后追加 `--sheet`、`--range` 和 `--sum` 来选择或汇总单元格。下例用变量表示从交接复制的命令数组。

```sh
"${XLSX_ARGV[@]}"
"${XLSX_ARGV[@]}" --sheet North --range B2:B6 --sum
```

Toolbox 在应用取得计划和调用时复查设备授权、任务范围、项目位置、输入摘要及依赖。输入内容变化后须重新取得。原生 Shell 权限由各 CLI 管理。`read.py --help` 提供独立适配器的直接用法。

Antigravity CLI 可用 `agy --mode accept-edits --sandbox --settings … --print …` 开启一次性会话。在 `--settings` 的 JSON 中将 `enableTerminalSandbox` 设为 `true`，用 `permissions.allow` 的 `command(regex:^完整命令的正则转义$)` 绑定到该次调用。输入工作簿放在当前项目目录。每条待执行的命令分别列入会话设置。

完成后审批 `lounge capability release xlsx --harness HARNESS --task TASK`，关闭一次性原生会话或返回新开的普通会话。旧会话历史会保留已经读取的内容。

## 读取与计算规则

- 无筛选时列出工作表的名称、可见状态及文件声明的 `declaredRange`。图表工作表不参与单元格读取。文件未声明范围时返回 `null`。用 `--sheet` 和 `--range` 指定工作表及单个坐标或矩形范围，可读取已隐藏的工作表和未填单元格。
- 空白返回 `null` 与类型 `blank`。数字、布尔值、文本和 Excel 错误分别保留；日期和时间采用 openpyxl 对格式及工作簿日期系统的解释，并以 ISO 字符串表示。持续时间以 Python `timedelta` 字符串表示。金额保留为数字，百分比、货币等显示格式不重建。
- 公式文本与文件保存的缓存类型和值独立返回。没有可读缓存时，`cachedValue` 为 `null`。openpyxl 能提供数组公式的范围或表格公式范围时会保留 `formulaRange`。缓存可能过期。适配器不会计算工作簿公式、跟随外部链接或运行宏。
- `--sum` 将 openpyxl 读出的数字字面量转换成十进制字符串进行求和，返回结果、参与运算的坐标和值，以及排除项的坐标和类型。公式及其缓存、空白、文本、日期、布尔值和错误均排除。空集合之和为 `"0"`。
- 仅接收当前项目内的相对 `.xlsx` 路径和普通文件，路径各级禁止符号链接。上限为 32 MiB 输入、64 MiB 解压体积、2,048 个归档条目、1,000 个所选单元格和 256 KiB JSON 输出。超限时缩小范围或选用更小的工作簿。支持范围为本地工作簿读取和显式数字求和。各类 OLE 对象、嵌入式文件、显示保真和完整编辑均没有服务承诺。

## 已验证的 CLI

在同一台 macOS 设备，用 Pi 1.6.0、Codex 0.172.0、Claude Code 2.1.332、Kimi Code 2.7.2 和 Antigravity CLI 1.5.18 验证了直接调用 XLSX 适配器的旧版交接。五条原生调用路径都返回两个工作表、数字字面量 `12.4 + 7.6 = 20.0`、日期、空单元格以及分开的公式与缓存。每次释放后，受管取得记录均已清除，项目仅保留原始工作簿。
