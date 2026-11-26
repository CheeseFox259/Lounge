# Agent Lounge

所有 Agent 的统一开发入口。业务代码、知识和 Git 历史属于各目标仓库。

## Other Repos

- Agent 基础设施：见 `repos/agent-infrastructure.md`。
- 应用与工具：见 `repos/applications.md`。
- 研究与工作项目：见 `repos/research-and-work.md`。

## Shared Skills

- 官方上游技能：`skills/upstream/`。
- 跨 Agent 本地定制：`skills/local/`。
- Harness 专属定制：对应 `harnesses/<agent>/` 或该 Harness 的现有受管配置。
- 模型专属定制：沿用 Perfect Pi 等现有模型习惯机制，不写入 Harness 通用规则。
- 同名定制只影响其声明的 Harness 或模型范围；不要覆盖上游副本。
- 领域术语与已确认决策：见 `GLOSSARY.md` 和 `docs/adr/`。

## Working Across Repos

- 修改前读取目标仓库的指导文件、领域文档和相关 ADR。
- 项目技能产生的 tracker、术语和 ADR 写入目标仓库，不写入 Home Repo。
- Git 操作使用 `git -C <目标仓库>`，保留已有改动。非 Git 工作区不自动初始化。
- 并行任务使用 `~/Codefield/worktrees/` 下的独立 worktree。
- 提交、推送和远程写入需要明确授权。
- 复盘改进的归属见 `docs/retro-ownership.md`。
