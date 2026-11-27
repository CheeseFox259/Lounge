# 恢复历史 Preset 环境

## Pi 精确恢复

通过 Agent Lounge 生成并由 Pi Wardrobe 安装的共享 Preset 使用精确模式。恢复以 Pi Wardrobe 的原生会话索引为准。可以指定完整会话 ID 或原生会话文件。检查报告显示 Preset 身份、精确修订、审核摘要、资源、工具、适配 schema、当前与已验证的运行时，以及设备需求标识和可用状态。设备需求的本机路径和值由 Pi Wardrobe 私有保存。

从 Agent Lounge 根目录运行以下命令。`LOUNGE_WARDROBE_DIR` 指向你信任的本机 Pi Wardrobe 安装中的 `packages/wardrobe`，命令会加载其原生管理代码。此入口要求该版本提供 `native-bootstrap.mjs` 的原生恢复接口。已在本机 Wardrobe 开发快照、Pi 1.6.0 和 Node 26.5.0 中复验；Wardrobe 提交 `db7b6e3f` 缺少该接口。遇到不兼容版本时可使用下面的任务级记录。`WARDROBE_NATIVE_AGENT_DIR` 指向拥有会话索引的 Pi agent 目录，`WARDROBE_PI_CLI` 指向实际的 Pi CLI 文件。也可以显式使用 `--wardrobe-dir`、`--agent-dir` 和 `--pi`。进程交接需要 macOS 或 Linux 上支持 `execve` 的 Node 22.19+。

```bash
node tools/preset-recovery.mjs inspect-pi "$SESSION"
node tools/preset-recovery.mjs resume-pi "$SESSION"
```

`inspect-pi` 只读。`resume-pi` 再次检查并显示解析结果，通过原生 Pi 在会话记录的项目目录继续。回执区分会话绑定选择、项目目录、当前与已验证运行时、有效资源和验证摘要。原生 Pi 恢复接口没有提供仓库根或 worktree 身份时，相关字段显示 `unknown`。可在 `--` 后附加 `--offline`、`--print`、`--mode`、`--model`、`--provider` 和消息。工具、资源和会话选择由已绑定的环境决定。`adapter.version` 是当前 Pi Wardrobe 管理器版本，`adapter.presetSchemaVersion` 来自已批准修订。原生缓存记录上次校验的 Pi、Node 和平台。

`verification.state` 在当前运行时、设备需求、已安装资源和工具选择检查通过后显示 `verified`。检查阻塞时，回执注明原因，保留可读取的历史批准摘要以供修复。

检查失败时，根据报告中的操作选择下一步。

- **修复**。资源损坏时，在 Pi 中运行报告给出的 `/wardrobe repair REVISION`，由 Pi Wardrobe 按原批准计划重建。Wardrobe 会保留本机偏好。如果报告指出 `defaultTools` 被更改，先结束该修订的会话，再按报告的 `expectedTools` 恢复对应修订的 Pi 设置。运行时变化可切回报告中的已验证运行时，或显式运行 `/wardrobe verify REVISION` 重新验证。必需设备绑定使用 `/wardrobe bind REVISION REQUIREMENT_ID LOCAL_PATH`。如果注册或批准计划丢失，从本机备份找回原修订再检查。
- **安全新分支**。在已初始化的 Pi Wardrobe 中运行 `node tools/preset-recovery.mjs fork-pi "$SESSION"`。使用 Pi 原生分支 API 建立新会话并在内置 Pi 环境打开。原会话文件和原绑定保留。若索引缺失，需显式传入可读取的原生会话文件。
- **取消**。结束于检查结果，或在 Pi Wardrobe 原生恢复菜单选择取消。检查不会启动 Pi。没有索引或原修订不可用时，`resume-pi` 会停止。

使用原生 `/wardrobe resume SESSION_ID` 进入 Pi Wardrobe 自己的恢复菜单。它提供原修订修复提示及故障时的「用 Pi 继续」和「取消」。删除已安装修订应使用 Pi Wardrobe 的 `/wardrobe uninstall REVISION`，由它检查启动默认、运行实例和历史会话引用。

## Pi 专属 Preset 的跟随模式

Pi 专属 Preset 可以使用 Pi Wardrobe 的独立跟随绑定。先用 `/wardrobe bind PRESET --mode follow` 确认该 Preset 的跟随模式。跟随只解析同一身份下按批准顺序安装且可用的修订。跟随解析由 Pi Wardrobe 原生入口执行，Agent Lounge 的 `preset-recovery.mjs` 只检查会话索引的精确绑定，不解析或重写跟随绑定。

```bash
wardrobe use "$PRESET" --agent-dir "$WARDROBE_NATIVE_AGENT_DIR"
wardrobe run "$PRESET" --agent-dir "$WARDROBE_NATIVE_AGENT_DIR" --resume "$SESSION_FILE"
```

`wardrobe use` 显示当前会选中的修订。`wardrobe run` 在启动时再次解析，实际修订可在 Pi 的 `/wardrobe status` 和原生运行记录查看。跟随是对 Pi 专属 Preset 的显式选择。共享 Preset 的历史恢复使用原生按会话索引的精确入口。跟随行为的可复验参考记录见 `.scratch/agent-lounge/evidence/ticket-12/wardrobe-reference/bindings-resume.json`，记录覆盖 Pi Wardrobe 原生夹具，不等同于 Agent Lounge CLI 对跟随模式的独立集成测试。

## 任务级环境记录

对于尚无已验证原生恢复接口的 Harness，把下面的 JSON 输出保存在任务交接记录中。`preset` 和 `revision` 选填，用于引用已观察到的环境。

```bash
node tools/preset-recovery.mjs record-task --harness kimi --task task-12 \
  --preset agent-lounge/reviewer --revision 1.0.0
```

任务级记录的 `nativeRecovery` 为 `false`。项目代码使用 Git 历史恢复，项目知识、模型服务及认证状态由各自系统管理。

## 验证

`WARDROBE_TEST_ROOT` 指向含原生测试 fixture 的 Pi Wardrobe 检出。测试使用临时 agent、项目和会话目录及离线模型，通过真实 Pi 验证恢复和安全分支。

```bash
WARDROBE_TEST_ROOT=/path/to/pi-wardrobe node --test tests/test_preset_recovery.mjs
```
