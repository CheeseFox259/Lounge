# 在 Pi 中使用 Preset

| Preset | 适用任务 | 提供给模型的工具 |
| --- | --- | --- |
| [Minimal Coding](../presets/minimal-coding.json) | 对已选项目和工作树做有范围的改动并验证 | `read`、`edit`、`write`、`bash` |
| [Reviewer](../presets/reviewer.json) | 审阅给定变更、代码范围和项目指导，按严重程度报告带有代码位置、证据与影响的问题 | `read`、`grep`、`find`、`ls` |

Reviewer 的角色约定要求只读、覆盖指定范围并报告未知项。需要机械限制文件范围时，使用 [独立 Reviewer 入口](../presets/reviewer.md)。Pi 的模型认证、项目授权和已信任扩展由 Pi 管理。

Minimal Coding 的 `skillSummaries` 默认是空列表。Pi 适配器按技能名过滤系统提示中的自动摘要。编辑草稿时可以显式列出所需技能。项目指导和模型按需读取文件仍由原生 Pi 管理。

## 创建和审阅

从 Agent Lounge 根目录开始。`draft` 写入一个新文件，由人或智能体编辑草稿。`review` 显示 Capability 增删、给 Pi 的工具、作用范围、设备需求、风险和验证步骤。审阅摘要同时绑定定义及生成扩展的字节。

```sh
python3 -B tools/presets.py draft reviewer-draft.json --from reviewer
python3 -B tools/presets.py review reviewer-draft.json
python3 -B tools/presets.py prepare-pi reviewer-draft.json reviewer-pi --reviewed '<digest>'
```

Minimal Coding 使用 `--from minimal-coding`。从已有可移植定义开始时传入该 JSON 路径。默认沿用身份并保留来源摘要。通过 `--id local/new-name` 创建不同身份；`--from blank` 需要 `--id` 和 `--name`，从空 Capability 列表开始。

在已安装 Wardrobe 的 Pi 中运行 `prepare-pi` 输出的 `/wardrobe import` 命令。查看待保存的定义、固定依赖和资源选择，确认后保存为非活动修订。已有 Pi 环境也可直接在 Wardrobe 中创建草稿。

| 操作 | Pi Wardrobe 命令 |
| --- | --- |
| 首次保护既有配置 | `/wardrobe adopt`，在原生界面确认接入 |
| 从当前环境创建草稿 | `/wardrobe create --name "My Preset"` |
| 从指定 Preset 创建草稿 | `/wardrobe create --from REVISION --name "My Preset"` |
| 从空白创建 | `/wardrobe create --blank --name "My Preset"` |
| 编辑已有 Preset 的派生草稿 | `/wardrobe edit REVISION` |
| 复制为新身份 | `/wardrobe copy REVISION --name "My Preset"` |
| 查看或保存草稿 | `/wardrobe manual DRAFT` 或 `/wardrobe save DRAFT`，保存时审阅资源变化 |

可移植定义由 Lounge 工具维护。改变其 Capability 时重新运行 `review` 和 `prepare-pi`，让工具约束与草稿保持一致。Wardrobe 管理本机草稿、安装修订、别名和会话绑定。

## 使用、默认与环境检查

- `/wardrobe use REVISION` 在干净的新会话中显式使用该修订。确认实际工具和项目授权后再继续任务。
- `/wardrobe default REVISION` 单独设置以后启动的默认。先明确目标项目，再参考项目文档的环境偏好。跨项目任务沿用显式选定的会话 Preset，在任务交接中记录各项目的偏好。

项目可以在自己的 `.agent-lounge/preset.json` 声明 `{"preset":"agent-lounge/minimal-coding"}`。目标明确后，从 Lounge 运行 `python3 -B tools/presets.py suggest --project /path/to/project`；重复 `--project` 可检查跨仓库任务。输出仅为建议，`environmentChanged` 始终为 `false`：没有偏好返回 `NO_PREFERENCE`，不同偏好返回 `CONFLICT` 和失败退出码，不选择任何版本；显式 `--preset <namespace/name>` 返回 `EXPLICIT`，由调用者决定是否开启新会话。该命令不读取启动目录推断目标，也不调用 `/wardrobe use` 或 `/wardrobe default`。
- `/wardrobe rename REVISION "My Display Name"` 设置本机显示别名，身份和历史修订绑定继续沿用。
- `/lounge-environment` 回执记录 Pi 前端、运行时、当前目录与可观测的 Git 状态、实际模型、Preset、Customization、原生项目授权和设备需求。`registered` 与 `active` 来自 Pi 的工具列表，`called` 来自当前会话分支的工具执行事件。`visible` 记录同一会话与模型最近一次观测到的 Pi 模型上下文中的工具声明，首次模型请求前显示 `unknown`。提供商传输数据由对应提供商适配器处理。
- `preset.definition` 和 `revisionPolicy` 来自生成适配器的可移植定义。原生进程修订与会话登记的修订分别显示，未观测到的选择来源显示 `unknown`。`verification.state: recorded` 表示当前分支有匹配修订的 `/wardrobe verify` 历史回执。复制或派生后的原生身份可用 `/wardrobe current` 核对，恢复前检查使用 [历史恢复入口](preset-recovery.md)。

[按需 PDF](../capabilities/pdf-text/README.md) 使用独立原生 Pi 会话。该命令显式指定 PDF 工具并跳过 Wardrobe 扩展及启动默认，完成后返回普通 `pi` 会话即可继续使用原有 Preset。跨设备流转见 [分享 Preset](preset-sharing.md)。
