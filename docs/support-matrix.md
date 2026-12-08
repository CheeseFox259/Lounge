# v1.0 候选支持矩阵

验收目标为 Apple Silicon 上的 macOS 27.0.1。管理入口需要 Python 3.11+，已测 3.13.5。共享 PDF 提取和 Wardrobe 需要 Node.js 22.19+，已测 26.5.0。共享 PDF、DOCX 和 XLSX 所需的 Poppler 26.06.0、`python-docx` 1.2.0、`openpyxl` 3.1.5 均由设备维护者供给。运行 `lounge maintain inventory --live` 查看当前机器找到的原生版本。

下表列出候选的入口、历史验收观察基准版本与原生执行方式。外部 Agent CLI 不设版本准入限制：用户可自由安装与升级各 Harness CLI，实际兼容性由协议、工具、命令与沙箱能力探测确定（版本字段仅作诊断记录，未观测到的项目保持 `unknown`）。运行 `lounge maintain support --harness HARNESS --frontend FRONTEND` 查看逐项验收目标，运行 `lounge maintain inventory --live` 查看当前机器探测到的版本与能力。

| Harness | 历史观察基准（非准入门槛） | Daily Coding | Reviewer | PDF / DOCX / XLSX |
| --- | --- | --- | --- | --- |
| Pi CLI | 1.6.0 | 精确 Wardrobe 修订或显式选择直接投影 | 独立会话，限定读取和检索工具 | PDF 可投影到独立原生会话，DOCX 和 XLSX 按需使用原生文件和 Shell 工具 |
| Codex CLI | 0.172.0 | 项目根的原生编码会话 | 独立会话，提供冻结的选定文本 | 按需交接给原生 Shell 工具 |
| Claude Code CLI | 2.1.332 | 项目根的原生编码会话 | 独立会话，提供冻结的选定文本 | 按需交接给原生 Shell 工具 |
| Kimi Code CLI | 2.7.2 | 项目根的原生编码会话 | 独立会话，提供冻结的选定文本 | 按需交接给原生 Shell 工具 |
| Antigravity CLI | 1.5.18 | 沙箱规划，或单独审批原生编辑 | 显式选择另一个有设备授权的 Harness | PDF 使用原生文件读取。DOCX 和 XLSX 用授权的原生编辑或检查路线 |
| Antigravity Desktop | 2.35.2 | 受管环境检查后进入原生 Project | 用独立 CLI 路线 | 显式取得 PDF 后，按批准路径在原生 Project 读取。候选的真实桌面任务仍待验证 |

## 安装包协作

macOS 独立安装包在隔离 Home 下验收 Pi/Codex 运行时、双仓交付、恢复与终端 Cuckoo 入口；实际模型、权限与能力边界以对应会话的回执与本机实测为准。

## 参考 Preset

运行 `lounge preset show ID` 查看当前定义、精确修订、任务所需输入和完成条件。

| ID | 用途与入口 |
| --- | --- |
| `minimal-coding` | 精简编码任务，见 [Preset 生命周期](lounge-cli.md#选择与维护-preset) |
| `daily-coding` | 带项目检查和聚焦审查的日常开发，同上 |
| `reviewer` | 固定文件范围的 [独立只读审查](lounge-cli.md#独立-reviewer) |
| `frontend` | 独立 worktree 中的界面开发与浏览器验收 |
| `backend` | 受管项目沙箱中的服务或数据开发，见 [Backend](preset-backend.md) |
| `project-manager` | 将需求梳理为可审阅规格及有依赖顺序的工单 |
| `researcher` | 围绕已批准来源进行研究并核对引用，按需使用学术文档能力 |

## 已知运行边界

- 项目登记提供导航。设备授权、任务审批和角色共同决定 Lounge 所允许的范围。原生信任、系统沙箱、活动会话与工具权限由对应 Harness 管理。撤销 Lounge 设备授权会拦截后续受管启动。活动会话的实际权限变化须在原生界面检查。
- 精确恢复会重新检查记录的修订、项目、依赖和授权。带原生会话绑定的 Wardrobe 可继续相应会话，其余 CLI 路线按回执重新进入环境。Desktop 可以回到原生 Project 或显式交接。
- Antigravity CLI 的无交互命令可能需要原生事先授权。若已有文件变更且任务结果失败，先检查工作树，再用交互路径完成余下检查。
- 文档能力默认按需取得。依赖缺失时先通过设备原有工具处理，再审阅现有固定能力。调用方式和可用证据见三种文档能力各自的说明。
- 第三方认证、模型额度和可用性独立于 Lounge 安装。跨版本、不同 CPU 或未测目标的表现需要对应证据。 [性能预算与范围](v1.0-g1-evidence.md)
