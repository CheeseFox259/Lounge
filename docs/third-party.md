# 第三方来源与许可证

| 组件 | 随包内容 | 许可证和来源 |
| --- | --- | --- |
| Antigravity 插件描述 | `harnesses/antigravity/plugin.json` | MIT。版权与许可原文见 `harnesses/antigravity/LICENSE`。 |
| Matt Pocock Skills | Daily Coding 的 `implement`、`tdd`、`code-review` 和 `diagnosing-bugs`，来源摘要见 `skills/upstream/matt.lock.json` | 上游仓库 `mattpocock/skills`，MIT 版权和许可原文见 `skills/upstream/matt/LICENSE`。 |
| Perfect Pi | 派生来源引用 `skills/resources/implement.json` | 修订、派生基线和摘要收录在同一引用文件。 |
| Lounge 的 Pi 运行时 | `pi-ai`、`pi-agent-core`、`pi-codemode`、`pi-coding-agent`、`pi-schema`、`pi-tui`，由运行时锁文件固定为 1.6.0 | MIT。[固定源码与许可证](https://github.com/earendil-works/pi/blob/v1.6.0/LICENSE) |
| QuickJS WASI | `quickjs-wasi@3.6.2` 提供生成任务工具使用的 WASM 引擎 | MIT。包装层版权见 npm 包内的 `LICENSE`。内置 QuickJS-NG 与其他组件保留各自的版权与许可声明。[固定源码](https://github.com/vercel-labs/quickjs-wasi/tree/5a7a0eeda87c99542f8cf3095b6d61ecfa755977) |
| Char 图标素材与许可 | 终端 Cuckoo 的像素鸟图标与固定提交 `runtime/assets/cuckoo/char-revision.txt`。 | MIT。原始版权与许可文本见 `runtime/assets/cuckoo/Char-LICENSE.txt`。[固定源码](https://github.com/CheeseFox259/Char/tree/42554fd55b5e8858dc21fdcf784de052699e83c3) |
| Paseo | Codex App Server 的 JSONL 分帧和传输移植，固定提交 `8be985cb27b6a787e2945df1476c0ed2a22b9a02` | Copyright (c) 2025-present Mohamed Boudra，Apache-2.0。许可全文见 `runtime/codex/PASEO-LICENSE`。原始路径和本地修改见 [Codex 派遣](codex-dispatch.md)。 |
| Node.js 22.19.0 | 完整 macOS Product 以内嵌共享库及命令行运行时使用固定源码。源码归档摘要记录在 `macosRuntime.nodeSourceSha256`。 | Node.js 及随附组件的版权和许可见 `runtime/Node-LICENSE.txt`。[固定源码](https://nodejs.org/dist/v22.19.0/) |
| Pi SDK、Codemode 与 npm 依赖 | 完整 macOS Product 按 `runtime/package-lock.json` 的版本与 integrity 安装生产依赖，包括 Codemode Worker 与 quickjs-wasi WASM。 | Product Manifest 按锁文件逐项记录许可。随包保留项目自带的许可文件。 |
| Pi、Pi Wardrobe、Codex、Claude Code、Kimi Code、Antigravity 和 Char | 原生运行时或外部集成引用 | 通过各自管理器取得，适用各自的授权条款。 |
| Node.js、Poppler 的 `pdftotext` | PDF 能力可选运行时 | 通过各自管理器取得，适用各自的授权条款。 |
| `python-docx` | DOCX 能力可选运行时，由使用者的 Python 环境提供 | MIT。[上游许可证](https://github.com/python-openxml/python-docx/blob/master/LICENSE) |
| `openpyxl` | XLSX 能力的外部 Python 依赖，实测 3.1.5 | MIT，由设备维护者提供。[上游发布](https://pypi.org/project/openpyxl/3.1.5/) |

Product Manifest 逐项记录包内文件的许可证标签和 SHA-256。终端 Cuckoo 的像素鸟来自 Agent Lounge 的工作区原型。Agent Lounge 第一方原创内容与随附原型资产采用 **MIT** 许可证发布（`Copyright (c) 2026 CheeseFox`，许可原文见根目录 `LICENSE`）。

## 架构审计与洁净室复用基线（`docs/research/upstream-audit/`）

- 完整上游锁定提交、核验许可证与分类（`ADOPT` / `PORT` / `ADAPT` / `FORK` / `KEEP` / `BUILD` / `DEFER` / `REJECT`）见 [source-lock.json](research/upstream-audit/source-lock.json) 与 [reuse-matrix.md](research/upstream-audit/reuse-matrix.md)。
- 后续按需集成的仅限于确认 **MIT / Apache-2.0** 的独立实现参考与算法模块（例如 `Orca` MIT、`Agentplane` MIT、`Pi Subagents` MIT、`OpenAI Symphony` Apache-2.0、`OpenAI Codex` Apache-2.0、`QMD` MIT、`Claude-Mem` Apache-2.0、`CC-Switch` MIT、`Skills-Registry` Apache-2.0、`Skills-Manager` MIT、`Porch` MIT、`Omnigent` Apache-2.0、`Beads` MIT 子集及 `SkillEvaluator`/`agent-skills-eval`/`inspect_ai`）。
- 明确禁止引入任何含附加限制条款、强传染性 copyleft 或无许可证仓库的源码与提示词（包括 `mcp_agent_mail` MIT+Rider、`oh-my-openagent` SUL-1.0/EULA、`basic-memory` AGPL-3.0、`herdsman`/`skills-switch-tui`/`agent-skills-manager`/`agent-manager-gstark` 及 `anthropics/skills/doc-coauthoring` 无许可证目录）。
