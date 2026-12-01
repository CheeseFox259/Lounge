# 从 Home 启动 Lounge 任务会话并持续编排项目

状态：已接受，适用于下一代 Lounge。

Lounge 本身是为多 Agent 编排设计的 Agent，拥有自己的任务会话。它从统一的 Home 起点启动，通过项目指针等项目信息把开发工作路由到目标项目。启动项目时使用的 Lounge 任务会话继续承担该项目后续的编排和其他非开发工作，生成的编排工具默认随这段会话保存。

开发工作由路由到目标项目的 Agent 会话承接。目标仓库仍拥有自己的业务代码、项目知识和 Git 历史，外部 Harness 继续拥有自己的原生会话。 [运行归属与接手](0003-manage-agent-runs-and-transfer-worktree-writes.md) · [生成工具与派遣确认](0004-generate-orchestration-tools-and-confirm-dispatches.md)

新版默认接入现有 Home，继续使用项目登记、公共知识、Preset 和定制。需要转换格式时先预览并备份。同一开发目标涉及多个仓库时，共用一段 Lounge 任务会话。各仓库分别管理授权、工作树、集成分支和最终合入目标。 [并行成果整合](0006-integrate-parallel-results-in-a-task-branch.md)
