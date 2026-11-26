# Matt skills on Antigravity

技能原文拥有工程方法，本层只处理 Antigravity 平台差异。

- 技能要求调用 `Skill`、`Skill tool` 或读取另一个技能时，从当前技能目录读取对应 `SKILL.md` 并应用它。用户写成 `/skill:<name>` 或 `$<name>` 时，使用 Antigravity 的 `/<name>`。
- 技能中的 `/clear` 表示用户在新会话中打开自包含 ticket；`/compact` 使用 Antigravity 原生压缩命令。模型相关的上下文阈值只是参考，以当前会话实际状态为准。
- 使用 Antigravity 原生文件、终端、搜索、浏览器和 subagent 工具完成技能步骤。技能提到其他 Agent 的专属工具时，选择具有相同能力的原生工具；缺少关键能力时明确报告。
- 提交、推送、远程写入、发布、聊天创建和额外委派遵循用户与当前任务的授权。技能中的自动提交措辞不扩大授权；未获提交授权时保留已验证的本地改动。
- 项目自己的规则、测试命令、领域文档和 tracker 配置优先于通用工作流。普通局部实现不要求初始化 Matt tracker。
- 从 Agent Lounge 调用项目技能时，先明确目标仓库。setup、grilling、spec、ticket、领域文档和 ADR 的效果归属于目标仓库；官方技能与本层定制分别维护，不用定制内容覆盖上游目录。
