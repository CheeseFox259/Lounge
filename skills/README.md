# Agent Lounge Skills

## 所有权

- `upstream/matt/`：来自 `mattpocock/skills` 的可审查上游副本。稳定核心为当前 Engineering 与 Productivity 的 27 个技能，另保留 `migrate-to-shoehorn`、`setup-pre-commit`、`setup-ts-deep-modules` 三个上游额外技能。
- `local/`：跨 Agent 的本地定制或保留技能。当前仅有上游最新目录中不再包含的 `resolving-merge-conflicts`，不与稳定核心混放。
- `../harnesses/<agent>/` 或 Harness 已有受管目录：平台适配和 Harness 专属定制。Pi 继续使用 Perfect Pi，Codex、Claude、Kimi 的现有全局配置不被这里覆盖。

同名技能需要定制时，保留上游目录不动，在对应本地或 Agent 范围内提供覆盖。先验证该 Agent 的优先级，不把某个 Agent 的定制同步成所有 Agent 的默认值。

## 发现入口

`.agents/skills/` 使用逐技能相对链接组合上游和本地目录；`.claude/skills/` 指向该组合。Antigravity 工作区插件通过 `harnesses/antigravity/skills` 引用上游目录，本地技能仍由 `.agents/skills/` 加载。

## 检查来源和定制

使用 `./tools/check-home.sh --inspect-skill implement --harness pi` 检查真实技能的来源和适用范围。Pi 与 Codex 的选择、原生核验与重建关系见 [检查 `implement`](resources/README.md)。

## 更新

当前上游提交和实际目录哈希见 `upstream/matt.lock.json`。全局已安装副本继续使用其原有安装器；官方安装方式见 [mattpocock/skills](https://github.com/mattpocock/skills)。Home 内更新应逐个目录审查上游差异，保留本地定制，更新锁文件后运行 `tools/check-home.sh` 和必要的 Agent 加载检查。不要把 Pi 或其他 Agent 的覆盖文件反写到上游目录。
