# Agent Lounge 管理 CLI 与运行时契约

`lounge help` 列出 Bookshelf、Noticeboard、Workbench、Toolbox、Wardrobe、Door。用 `lounge help Noticeboard` 或 `lounge project add --help` 查看下一层。全局参数 `--home`、`--json`、`--non-interactive`、`--verbose` 可写在命令前或末尾。

## 开发版安装

需要 macOS 和 Python 3.11 或更高版本。下面的例子把 bundle、Home、可执行入口和 Local State 放在一个临时目录。在项目根目录运行。

```sh
sandbox="$(mktemp -d)"
export XDG_DATA_HOME="$sandbox/data"
export XDG_STATE_HOME="$sandbox/state"
export XDG_CACHE_HOME="$sandbox/cache"
python3 tools/build-product.py --working-tree --output "$sandbox/bundle"
./bin/lounge --home "$sandbox/home" install --from "$sandbox/bundle" --bin-dir "$sandbox/bin"
```

核对预览中的路径、所有者和摘要。确认后重跑最后一条命令，加入 `--apply <完整摘要>`。再运行 `"$sandbox/bin/lounge" status` 和 `"$sandbox/bin/lounge" doctor`。已有目标 Home 中的同名模板继续由用户拥有。安装只写计划内的目标。固定归档、已有 Home 接入、CLI 启动入口和故障处理见 [安装指南](install.md)。

从固定 Git 快照打包时，使用 `--ref <提交>` 代替 `--working-tree`。使用工作树打包只能产生开发版。两个模式都按允许列表打包。

| 所有者 | 存放位置与责任 |
| --- | --- |
| Product | `${XDG_DATA_HOME:-~/.local/share}/agent-lounge/products/<version>-<manifest-digest>/`。文件来自 Product Manifest。入口放在明确选择的 `--bin-dir`。 |
| Home | 由安装时的 `--home` 选择，默认选取 Local State 中的当前安装。采用后的模板属于用户。 |
| Local State | `${XDG_STATE_HOME:-~/.local/state}/agent-lounge/`。本机安装回执、审批计划、操作日志与备份。源码模式使用单独的开发状态目录。缓存由 `XDG_CACHE_HOME` 定位。 |
| Native State | 原生 Harness 的认证、信任、模型、会话和权限。由对应 Harness 解释和维护。 |

## 状态和诊断

- `lounge status` 显示安装记录和本机机械事实。`--task ID --effective` 单独读取一条任务的有效环境回执。`--live` 显式探测 Harness 的 CLI 版本。尚无事实的模型、激活或原生权限标为 unknown。
- `lounge doctor` 验证回执列出的 Product 文件和入口，显示适配器依赖状态与未完成操作。Home 正常编辑不影响 Product 健康。
- `lounge repair --operation DIGEST` 可以查看已开始操作的记录和目标当前状态。当前置内容仍匹配并且记录可续作时，使用原摘要 `--apply DIGEST` 续作。`--rollback --apply DIGEST` 撤回其中仍可安全恢复的写入。若输入漂移，先检查诊断中列出的目标。安装中断且还没有回执时，用 `--home` 指回原计划的 Home。继续安装需要原归档内容和相同的已选 CLI 依赖，回退只需要本机保存的计划。

## 项目和共享知识

- `lounge project add demo --path /path/to/project --category applications --guidance AGENTS.md` 先审阅登记计划，再按摘要写入 Home 分类索引。项目文件由自己的仓库拥有。
- `lounge project grant demo --harness kimi --operation read --operation write --operation shell` 单独审批本机设备范围。用 `lounge door scope task-1 --project demo --harness kimi --role daily-coding --operation read --operation write --operation shell` 单独审批本次任务。两个命令均需按各自的摘要应用。
- `lounge door launch kimi --project demo --task task-1 --preset daily-coding` 从已登记的项目根打开原生会话。管理入口核对项目、设备、任务和角色的权限交集。当前项目启动适配接受 `read`、`write`、`shell` 均获准的任务。默认以交互方式使用原生 CLI。指定 `--prompt` 可运行一轮非交互任务，搭配 `--json` 返回原生进程输出。该模式会把明确登记的指导入口加到请求中。
- 项目启动可调用 Pi、Codex、Claude Code 和 Kimi Code 的 CLI。`--preset` 在项目启动中匹配已批准范围里的角色。Antigravity 需要已验证的原生 Project 绑定。`lounge project permissions demo --harness kimi --task task-1 --role daily-coding` 显示四层交集。受管目录申请和角色范围属于 advisory，原生权限强制力由单独的运行时证据确认。
- `lounge project revoke demo --harness kimi` 应用后阻止原任务通过受管入口启动新会话。重新授权之后需要为任务审批新范围。回执分别报告受管的新会话效果、独立原生启动及活动原生会话的已知状态。
- 旧 Home 的 `repos/workspaces.txt` 和项目级原生配置继续由原入口使用。撤销预览会列出仍引用该项目的已知旧配置。移动或移除登记时，CLI 会先核对此配置，并标出需要通过原入口撤销的条目。
- `lounge bookshelf list` 和 `lounge bookshelf show README.md` 读取 Home 的共享知识。
- `lounge maintain inventory --live` 显示固定上游技能、已登记的派生源、Product 资源、兼容组、CLI 版本和 Antigravity Desktop bundle 元数据。`lounge maintain check matt/implement` 在有源码的检出中校验上游树摘要。

- `lounge maintain support --harness pi` 显示首发目标、对应验收任务及证据状态。可加 `--frontend cli` 或 `--frontend desktop`。
- `lounge maintain performance --harness pi` 显示 G1 原生夹具基线、测量与估算、待验证指标和已冻结的对应量化限制。各目标的真实验收状态见 [G1 证据](v1.0-g1-evidence.md)。

## 多资源 Workbench

`lounge maintain inventory` 列出资源与兼容组 ID。`maintain preview` 可审阅一个资源或整个组，用 `--also ID` 加入其它资源或组。传入本地 Matt Git 对象库和完整目标提交。Perfect Pi 对象库默认是 `~/perfect-pi`，可用 `--perfect-pi-repo` 指定。缺少 Git 对象时输出 `INVESTIGATION_FAILED`，对象内容相同则输出 `NO_CHANGES`。需要复查历史上的 Perfect Pi 派生版本时，显式指定 `--perfect-pi-ref COMMIT`。

```sh
lounge maintain preview perfect-pi/implementation-workflow \
  --also matt/implementation-workflow --upstream-repo /path/to/matt-skills.git \
  --ref COMMIT --decisions decisions.json --json
```

预览给出每项旧基线、本地内容、新上游、受影响和计划采用的 Preset、冲突以及固定文件摘要。`--decisions` 使用资源 ID 作为键。条目可为 `"adopt"`、`"keep-local"`、`"defer"` 或 `"retire"`。`"adapt"` 按算法自动合并不冲突的文件，显式适配则提供 `{"decision":"adapt","files":{"SKILL.md":"完整文本"}}`。`files` 值为 `null` 时从候选移除该文件。`defer` 保留本地文件与旧修订的基线，`keep-local` 则明确选用本地实现。冲突或缺少组合依赖时，修订决定并重新生成候选。

使用 `maintain verify CANDIDATE` 审阅验证命令的原生可执行文件绑定和权限，然后以该命令返回的摘要运行 `--apply DIGEST`。Workbench 在独立临时环境中启动 Pi 和 Kimi Code 受控任务，按候选范围选择 Harness。在每种 Harness 的同一个任务中读取全部有效技能与技能依赖。手动调用的技能也会读取并校验，但模型列表仍遵循其 frontmatter。运行库声明需有受支持的固定安装路径，技能附带脚本只列入计划。

使用 `maintain install CANDIDATE --owner perfect-pi --owner upstream` 预览多所有者写入，也可只选一个所有者。再次按命令返回的摘要应用。Workbench 将文件作为非活动投影各自保存在私有 Local State，记录已安装、失败与未执行项目。部分成功时，检查各项诊断后重试同一审批，或用 `maintain repair REVISION --owner OWNER` 从已批准的固定内容恢复。安装项、Workbench 默认与 Harness 默认独立。

`maintain use REVISION --harness pi` 或 `--harness kimi` 审阅并启动一次受控原生任务。获得检查回执和会话引用后可继续使用其它修订。用 `maintain health REVISION` 复验整组。用 `maintain rollback REVISION` 审阅将健康修订设置为 Workbench 默认的计划，之后可以用 `maintain use default --harness pi`。`maintain remove REVISION` 仅能移除无默认或会话引用的本地修订。

`maintain contrast perfect-pi/model-habits` 审阅并按摘要执行固定 Perfect Pi 扩展的 Pi 模型对照。受控模型提供方保持本机认证与真实提供方独立。它比较同一原生任务实际发送给匹配模型和对照模型的提示。Workbench 的验收只覆盖受控原生任务。用旧版 `tools/workbench-skill.sh use --model PROVIDER/MODEL` 可显式打开单资源 Pi 交互会话。

验收过程见 [多资源 Workbench 证据](v1.0-workbench-evidence.md)。

## 共同对象

JSON 对象使用 `schemaVersion: 1`。带 SHA-256 的公开标识使用完整小写十六进制。文档摘要以 UTF-8 编码、按键排序的紧凑 JSON 计算。文件摘要以原始字节计算，文件状态同时带权限模式。

| 对象 | 必需内容 |
| --- | --- |
| Change Plan | `operationId`、`scope`、`intent`、`inputDigest`、`createdAt`、`expiresAt`、`steps`、`dependencies`、`permissions`、`preconditions`、`externalEffects`。步骤列出所有者、路径、前后摘要、备份与回退方式。公开视图附加 `digest`、`approvable`。 |
| Product Manifest | `version`、`sourceCommit`、`platforms`、`python`、`files`、`entrypoint`、`verification`、`migrationVersion`、`generators`、`thirdPartyNotices`。文件项包含 `path`、`kind`、`sha256`、`mode`、`license`。 |
| Install Receipt | `version`、`manifestDigest`、`home`、`product`、`launcher`、`launcherState`、`files`、`migrationVersion`、`adapters`、`verification`、`previousProduct`、`backups`。文件清单仅包括 Product 所有的条目。 |
| Support Record | `harness`、`frontend`、`runtime`、`model`、`operation`、`strategy`、`evidence`、`limits`、`verifiedAt`、`enforcement`。支持方式包括 `native`、`adapter`、`new-session`、`independent-session`、`unsupported`、`unverified`。支持声明需要带日期的证据。权限证据区分 `runtime` 和 `guidance`。 |
| 有效环境回执 | `taskId`、`harness`、`frontend`、`runtime`、`model`、`preset`、`project`、`permissions`、`resources`、`customizations`、`capabilities`、`deviceRequirements`、`degradations`、`verification`、`recovery`、`evidence`。证据分为 `declared`、`native`、`mechanical`。 |
| 性能记录 | `harness`、`frontend`、`runtime`、`model`、`scenario`、`metrics`。摘要和工具分别计数及计字节。另含重复技能、输入 Token、冷/热启动、激活/恢复时间、额外进程及占用、任务质量与高频动作步数。每项带 `kind`、`unit`、`value`、`evidence`。 |

性能测量的 `kind` 为 `measured`、`estimated` 或 `unknown`。不可观测指标使用 `null`。对照使用同一设备、同一 Harness，并尽量使用同模型和历史。用 `lounge maintain support-record FILE` 或 `lounge maintain performance-record FILE` 校验记录。

## 操作语义

预览将审批材料写入私有 Local State，等待完整摘要批准。加 `--dry-run` 时不写入任何状态，结果不可应用。变更按 Home 或安装范围串行。日志持久化前后状态和已完成步骤；失败时仅用匹配的备份恢复本次写入。冲突保留并发的用户内容。日志中的部分成功需要显式处理。

JSON 模式输出一个含 `status`、`facts`、`unknowns`、`diagnostics` 和 `nextActions` 的对象。普通模式将结果写入 stdout，诊断写入 stderr。

| 退出码 | 含义 |
| --- | --- |
| 0 | 成功或没有变更 |
| 1 | 执行失败 |
| 2 | 参数错误 |
| 3 | 审批、依赖、权限或并发阻塞 |
| 4 | 输入漂移或冲突 |
| 5 | 部分成功，需检查操作回执 |
