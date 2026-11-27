# Agent Lounge for Antigravity

这个工作区插件包含 Lounge 主 Agent 和 Antigravity 平台适配规则。公共技能实体位于 `skills/upstream/matt/`，本地保留技能位于 `skills/local/`，插件不再拥有公共技能源文件。

## 使用

已创建原生 Project `Agent_Lounge`。直接启动该 Project：

```bash
agy --project Agent_Lounge --agent lounge
```

当前 CLI 不会把 `--add-dir` 持久保存进 Project。需要全部跨仓库目录时，加载薄 Shell 函数：

```bash
source "$HOME/Codefield/Agent_Lounge/harnesses/antigravity/lounge.sh"
agent-lounge
```

该函数只组合 `--project`、`--agent` 和明确目录的 `--add-dir`，不改变全局权限。若长期需要，你可以自行决定是否把 `source` 行加入 shell 启动文件；Agent Lounge 不自动修改它。

交互会话中可用 `/agents` 切换 Lounge、`/skills` 检查技能、`/<skill-name>` 显式调用技能。

## 验证

```bash
agy plugin validate --strict "$PWD/harnesses/antigravity"
```

`.agents/plugins/agent-lounge` 是工作区插件入口，优先于同名的全局安装。既有全局快照 `~/.gemini/config/plugins/agent-lounge` 保持不动，因此其他项目不会因为本次上游更新而改变行为。

## Char 桌面监控

Antigravity 的 Char 集成由 Char 仓库独立拥有，位于 `~/Codefield/char/integrations/antigravity`。CLI 与 Desktop 是不同 `.charintegration`，通过 Char 的集成插件设置导入，不是 Agent Lounge 的 Antigravity 插件资源，也不复制到本仓库。Desktop 包面向 `com.google.antigravity`，只承诺应用级跳转；真实桌面加载、气泡和交接以其 `USER-ACCEPTANCE.md` 为准。

## 来源与适配

当前上游提交和目录哈希记录在 `skills/upstream/matt.lock.json`。上游技能保持不变，`rules/AGENTS.md` 集中处理平台工具、命令和授权差异。本地或 Antigravity 专属定制使用独立范围，不写回上游目录。
