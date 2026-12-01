# Agent Lounge 管理 CLI 与运行时契约

`lounge help` 列出 Bookshelf、Noticeboard、Workbench、Toolbox、Wardrobe、Door。用 `lounge help Noticeboard` 或 `lounge project add --help` 查看下一层。全局参数 `--home`、`--json`、`--non-interactive`、`--verbose` 可写在命令前或末尾。使用 `--non-interactive` 时，`door launch` 要求非空 `--prompt`，并关闭原生子进程的标准输入。

## 终端 TUI

`lounge tui` 进入 Door；可指定模块、`--task TASK`、`--project PROJECT` 或 `--read-only`。TUI 需要交互 TTY 和至少 48×8 的终端，普通启动不执行 live 探测或完整 doctor。Quick start 复用原生配置，受管任务与所有模块写操作继续使用精确 Change Plan。完整按键和交互见 [TUI 指南](tui.md)。

TUI 和脚本共用三个只读聚合：`door list` 列出已批准任务范围与已有环境摘要，`project access PROJECT` 显示设备授权与任务范围，`status --operations` 显式列出已保存计划和操作状态。默认 `status` 不扫描计划，任务列表不扫描原生聊天历史。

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
- `lounge repair --operation DIGEST` 可以查看已开始操作的记录和目标当前状态。当前置内容仍匹配并且记录可续作时，使用原摘要 `--apply DIGEST` 续作。安装和 Home 操作用 `--rollback --apply DIGEST` 撤回其中仍可安全恢复的写入。升级和卸载先用 `--rollback` 生成恢复计划，再用 `--rollback --apply RECOVERY_DIGEST` 应用。若输入漂移，先检查诊断中列出的目标。安装中断且还没有回执时，用 `--home` 指回原计划的 Home。继续安装需要原归档内容和相同的已选 CLI 依赖，回退只需要本机保存的计划。

## 项目和共享知识

- `lounge project add demo --path /path/to/project --category applications --guidance AGENTS.md` 先审阅登记计划，再按摘要同步 Home 分类索引和本机受管项目配置。所有受管 Harness 从同一登记解析项目名、目录和指导入口。`lounge project show demo` 核对本机副本。`catalog-only` 表示当前设备直接使用 Home 索引，`drift` 可用 `lounge project update demo` 审阅修复。移动目录会撤销旧路径的受管设备授权。移除登记同时移除受管副本。项目文件由自己的仓库拥有。
- `lounge project grant demo --harness kimi --operation read --operation write --operation shell` 单独审批本机设备范围。用 `lounge door scope task-1 --project demo --harness kimi --role daily-coding --operation read --operation write --operation shell` 单独审批本次任务。两个命令均需按各自的摘要应用。
- `lounge door launch kimi --project demo --task task-1 --preset daily-coding` 从已登记的项目根打开原生会话。先准备 Preset 并用 `lounge preset use` 审批本次任务的环境回执。管理入口在启动前核对精确修订及项目、设备、任务和角色的权限交集。默认以交互方式使用原生 CLI。指定 `--prompt` 可运行一轮非交互任务，搭配 `--json` 返回原生进程输出。该模式会把明确登记的指导入口加到请求中。
- 项目启动可调用 Pi、Codex、Claude Code 和 Kimi Code 的 CLI。`--preset` 必须匹配该任务环境回执中已选的角色。`lounge project permissions demo --harness kimi --task task-1 --role daily-coding` 显示四层交集。受管目录申请和角色范围属于 advisory，原生权限强制力由单独的运行时证据确认。
- `lounge door launch antigravity --project demo --task task-1 --preset daily-coding --plan-session` 从登记目录打开 Antigravity CLI 的原生 sandboxed plan 模式。先审批任务的 Daily Coding 规划环境，回执记录 `native-plan`，原生权限强制力为 unknown。需要编辑、使用 Shell 或继续既有原生 Project 的任务须另选入口并检查其原生权限。
- 需要在 Antigravity CLI 编辑时，为该任务分别批准 `read`、`write` 和 `shell`，准备 `daily-coding`，再预览并应用 `lounge preset use daily-coding --harness antigravity --task task-1 --allow-fallback --native-edit`。`lounge door launch antigravity --project demo --task task-1 --preset daily-coding --prompt '本次变更'` 从登记目录启动新的原生 Project，使用 `accept-edits` 和原生终端沙箱。Lounge 记录受管授权和原生结果。Antigravity 管理原生项目、模型和权限。恢复会选择原先的固定环境，后续启动会创建新 Project。需要原生历史时，回到对应的 Antigravity 会话。
- 省略 Antigravity 编辑入口的 `--prompt` 可进入原生交互界面，并在 Antigravity 中逐项处理权限提示。`--prompt` 模式无法交互批准额外命令，遇到拒绝时先核对工作树，确认哪些步骤已完成，再从原生交互界面继续需要额外权限的检查。
- Codex 的单轮 `--prompt` 可以显式加 `--clean-session`，跳过 Codex 用户配置并关闭会话持久化，仍使用原生认证和 `workspace-write` 沙箱。回执的 `nativeConfiguration` 字段记录 `clean-session`。后续需要继续原生会话时，使用默认启动方式。
- `lounge project revoke demo --harness kimi` 应用后阻止原任务通过受管入口启动新会话。重新授权之后需要为任务审批新范围。回执分别报告受管的新会话效果、独立原生启动及活动原生会话的已知状态。
- 旧 Home 的 `repos/workspaces.txt` 和项目级原生配置继续由原入口使用。撤销预览会列出仍引用该项目的已知旧配置。移动或移除登记时，CLI 会先核对此配置，并标出需要通过原入口撤销的条目。
- `lounge bookshelf list` 和 `lounge bookshelf show README.md` 读取 Home 的共享知识。
- 用 `lounge bookshelf add team/guide.md --from DRAFT.md` 或 `lounge bookshelf update team/guide.md --from DRAFT.md` 审阅一份共享 Markdown 草稿，再用同一命令和 `--apply DIGEST` 更新 `knowledge/` 中的权威文件。所有 Harness 从同一份文件读取。用 `lounge bookshelf remove team/guide.md` 审阅和批准移除。如果 `AGENTS.md` 仍指向这份文件，先移除该导航链接。`bookshelf show` 也可读取 `AGENTS.md` 的共享知识链接。
- `lounge maintain inventory --live` 显示固定上游技能、已登记的派生源、Product 资源、兼容组、CLI 版本和 Antigravity Desktop bundle 元数据。`lounge maintain check matt/implement` 在有源码的检出中校验上游树摘要。

- `lounge maintain support --harness pi` 显示首发目标、对应验收任务及证据状态。可加 `--frontend cli` 或 `--frontend desktop`。
- `lounge maintain performance --harness pi` 显示 G1 原生夹具基线、测量与估算、待验证指标和已冻结的对应量化限制。各目标的真实验收状态见 [G1 证据](v1.0-g1-evidence.md)。

## 独立 Reviewer

为登记的 Git 工作树审批当前设备的 `read` 授权，再审批 `reviewer` 任务范围。每条预览命令返回各自的审批摘要。

```sh
lounge project grant demo --harness claude --operation read
lounge door scope review-1 --project demo --harness claude --role reviewer --operation read
```

获得本次独立审查的授权后运行以下命令。`--base` 解析到固定 Git 提交。重复 `--file` 选择代码范围，项目登记的指导会自动纳入，也可用 `--guidance` 指定额外文件。请仅选择可提交给所选模型提供方的内容。

```sh
lounge door review claude --project demo --task review-1 --base HEAD \
  --file src/config.py --goal 'Review the configuration change for regressions.' --authorized --json
```

- Codex、Claude Code、Pi 和 Kimi Code 可运行独立 Reviewer。Antigravity 需显式传入 `--fallback claude`、`--fallback codex`、`--fallback pi` 或 `--fallback kimi`，并为申请与实际运行的两个 Harness 各审批设备读取授权。任务范围绑定到命令中的申请 Harness。结果记录两者。
- Reviewer 的模型只能获得冻结的文本范围。Pi 暴露范围内的读取和检索工具，其余独立路径直接在请求里提供选定的内容。macOS 文件系统策略拒绝进程及其子进程写入临时目录之外，也禁止直接访问真实项目文件。运行时配置关闭委派和自动加载的工具资源。审查准则和完成标准属于角色说明。
- 输出按严重度排列，并给出文件、版本侧、行号、原文证据、影响、未运行检查及不确定项。`lounge status --task review-1 --effective` 读取环境回执。回执保留 Preset 修订、固定基线和范围摘要。审查正文与源文件内容只出现在本次运行中。
- 自定义只读 Preset 使用 `--preset namespace/name --revision DIGEST`。先保存修订并对实际运行的 Harness 执行 `preset install`，再用完整 identity 审批任务角色。该路由允许 `code.read` 和 `code.search`，不加载额外资源，不委派。`preset release review-1` 释放任务环境，`preset restore review-1` 核对原修订、项目和授权。应用恢复后，再提供文件范围和本次授权启动新的独立审查。

## macOS Cuckoo 开发包

在 macOS 13.5 或更新版本的图形登录会话中，从 Lounge 源码检出运行以下命令。需要 Swift 6 工具链、包含头文件和共享库的 Homebrew Node，以及已包含固定提交的本地 Char Git 仓库。可用 `LOUNGE_NODE_PREFIX` 选择共享库与头文件所在目录。

```sh
npm ci --prefix runtime
desktop/build.sh /path/to/char
bin/lounge --source --home /path/to/home task desktop
bin/lounge --source --home /path/to/home task connect
```

构建输出为 `desktop/.build/Lounge.app`。守护进程在同一进程中运行桌宠和 Pi。点击完成或失败提醒的 Lounge 气泡，macOS Terminal 会打开对应任务。点击 Cuckoo 或按 `Ctrl+B` 可回到此前的应用或 Char 能识别的标签页。断开 TUI 后 Cuckoo 会继续运行。通过菜单退出 Lounge，或对同一 Home 运行 `task stop`。如果该 Home 已运行无界面守护进程，先结束该守护进程再启动桌面。

在任务界面按 `F10` 查看 Codex 会话，或运行 `lounge task codex-sessions TASK`。列表显示本任务派出的受管会话，以及在本任务已登记仓库中手动启动、能从本机 Codex Native State 查询到的会话。进入受管会话可打开对应运行。进入手动会话可读最近十轮历史，命令行也可用 `lounge task codex-history TASK THREAD`。Native State 无法确认会话时，界面显示原因。

手动会话保持由原生 Codex 控制。仍在运行时回到原终端。已结束且可恢复时，使用详情中的 `codex resume THREAD`。Lounge 的 `codex-attach` 会核对任务范围和运行身份。固定版 Codex 允许两个客户端向同一个已加载线程发送输入，但从另一个 App Server 读取已保存历史时，无法确认原实例的控制接口。该情况下接入请求会返回原因，历史仍可查看。

## Desktop 与 Handoff

为 Antigravity 审批项目设备授权和 `daily-coding` 任务范围后，运行 `lounge door desktop TASK` 查看项目根目录、获准操作和固定 Daily Coding 定义。按输出在 Antigravity Desktop 打开原生 Project，创建命名会话，并在 Desktop 核对模型和权限预设。此路径通过原生 Project 和显式角色指引选择环境。使用原生会话查看 Diff 和浏览器。Reviewer 使用独立的 CLI 只读路径。

需要读取 PDF 时，按 [按需 Capability](#按需-capability) 准备并审批 `lounge capability use pdf-text --harness antigravity --task TASK --input PROJECT_PATH`。运行 `lounge door desktop TASK --capability pdf-text` 核对当前授权和精确输入，再在同一 Desktop 会话中用原生文件读取。结束时按计划释放该 Capability。`lounge status --task TASK --effective` 查看已登记的环境回执。桌面模型、工具使用和原生会话由 Desktop 单独核对。

继续使用桌面时，从原生 Project 重新打开原会话。CLI 的受管环境可用 `lounge door restore TASK` 预览固定修订和当前依赖，再加入 `--apply PLAN_DIGEST` 应用。恢复结果记录受管环境选择。跨前端续作使用下面的 Handoff。

需要跨 Harness 继续时，手动整理必要上下文为 JSON。`goal` 和 `nextStep` 是短文本。`decisions`、`checks` 和 `openQuestions` 是短文本数组，可以留空。

```json
{"schemaVersion":1,"goal":"检查状态页","decisions":[],"checks":[],"openQuestions":[],"nextStep":"运行项目检查"}
```

```sh
lounge door handoff TASK --from summary.json --from-frontend desktop --to codex
lounge door handoff TASK --from summary.json --from-frontend desktop --to codex --apply PLAN_DIGEST
```

如果来源是 CLI，省略 `--from-frontend desktop`。发给 Antigravity Desktop 时使用 `--to antigravity --to-frontend desktop`。预览显示源项目、Git 根、worktree、可用的环境引用及待接收方确认的条件。按摘要应用会把交接保存到私有 Local State。将其中必要内容交给接收会话前，检查摘要可分享，并为接收任务重新确认目录、权限、模型和 Preset。原生会话继续留在原 Project 中。交接材料不自动发送，也不读取聊天历史或认证。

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

`lounge maintain inspect matt/implement --harness pi --json` 检查 `implement` 的固定官方上游和 Perfect Pi 派生，并解释适用的 Customization。也可选择 `--harness codex`。需要本机 Perfect Pi Git 对象库，默认读取 `~/perfect-pi`，也可通过 `--perfect-pi-repo PATH` 指定路径。命令从本地固定提交读取内容，不启动原生 Harness。

用 `--project ID` 和 `--task ID` 指定上下文。`--native-report FILE` 接受含 `model` 和 `writableRoots` 的 JSON，记录调用方观测到的模型和可写目录。只传 `--model-preference` 时模型身份仍未知，模型定制不会匹配。`--customizations FILE` 可载入额外规则，文件为 JSON 数组，每项含 `id`、`scope`、匹配固定上游提交的 `baseline` 和 `changes`。`scope` 支持空对象、单独的 `harness`、`model`、`project` 或 `task`，以及 `harness` 与 `model` 的组合。同一变更键上的不兼容值会列出各自来源并暂停实现选择。可选的 `restrictWrites` 只与已报告的原生可写路径取交集。

验收过程见 [多资源 Workbench 证据](v1.0-workbench-evidence.md)。

## 选择与维护 Preset

`lounge preset list` 列出 Product 参考定义和 Home 定义。`lounge preset show daily-coding` 显示准确修订、工具、角色契约和适配策略。Daily 的高频技能为 `implement`、`tdd`、`code-review` 与 `diagnosing-bugs`。Pi 中的 `implement` 仍为手动调用。Minimal Coding 提供精简工具基线，PDF、DOCX 和 XLSX 等低频资源通过 Toolbox 按需取得。

以下例子假定已登记 `demo`，并已为 Codex 批准设备范围与 `daily` 任务范围。每个写入命令先预览，再用该命令返回的 `--apply DIGEST` 明确批准。

```sh
lounge preset install daily-coding --harness codex
lounge preset use daily-coding --harness codex --task daily --allow-fallback
lounge door launch codex --project demo --task daily --preset daily-coding --prompt '实现并验证已批准的任务。'
lounge status --task daily --effective
lounge preset release daily
lounge preset restore daily
```

Codex、Claude Code 和 Kimi Code 的编码替代路径要求任务同时批准读、写和 Shell。Antigravity 使用原生 `--sandbox --mode plan` 进行只读规划，另行批准 `--native-edit` 后可进行编辑。选择备用路径需要 `--allow-fallback`。回执将原生进程退出、资源准备和实际模型可见性独立记录。原生模型、工具权限和上下文无法确认时标为 `unknown`。`door launch` 将角色契约和已批准的资源交接加入 `--prompt`。在交互会话中，可用 `preset show` 查看角色契约。内置 Reviewer 使用独立只读 `lounge door review`。

Kimi Code 2.7.2 和 2.8.1 的原生交互测试中，首轮模型请求未包含 `--agent-file` 传入的任务角色和已登记指导入口。需要把所选角色、指导入口和已批准资源交接传给模型时，使用 `lounge door launch kimi --project demo --task daily --preset daily-coding --prompt '执行已批准的任务。'`。

带 `--prompt` 的 Antigravity 受管规划会记录原生结果状态。原生结果报告失败或返回空计划时，Door 以失败退出，并保留原生进程退出码供诊断。

Pi 路径可用 `preset install ID --harness pi` 生成不激活的导入包。按 CLI 说明在 Pi 执行 `/wardrobe import …`、检查原生修订，并用 `/wardrobe bind` 绑定所需本机命令。用 `preset use ID --harness pi --task ID --native-revision REVISION` 绑定已批准的原生修订。设置 `LOUNGE_WARDROBE_DIR`、`WARDROBE_NATIVE_AGENT_DIR` 和 `WARDROBE_PI_CLI`，分别指向 Wardrobe manager 目录、Pi 原生 agent 目录以及 Pi 的模块化 CLI 入口。Wardrobe 缺失或版本不兼容时，`--allow-fallback` 可选择直接 Pi 工具和技能投影。直接路径要求无必需的设备绑定。确认工作目录的原生信任和真实模型后启动。直接投影和其他备用路径的恢复重建任务级选择。Wardrobe 路径取得原生会话绑定后，恢复并再次启动会继续准确绑定的会话。

用 `--capability ID` 将已通过 Toolbox 为同一任务取得的合同加入回执，用 `--group DIGEST` 选择 Workbench 已安装的完整验证组合。必须先完成各自的审批，Preset 审批再次检查选中的资源和输入。文件交接、能力激活与调用各自记录。需要单独会话的能力使用 Toolbox 回执里的原生路线。带有未解析的模型偏好、扩展或可选绑定时，先审阅降级再明确传入 `--allow-degraded`。

[Researcher](preset-researcher.md) 使用独立 Claude CLI 会话，只接收已批准的 PDF、DOCX、XLSX 摘录和来源记录。研究环境按任务选择。

用 `lounge preset create personal/auditor --from blank --name 'Authorization Auditor'` 创建空白草稿，或用 `--from daily-coding` 复制已有定义。`--from current --task daily` 从任务回执复制共享定义及已选资源。用 `preset draft ID --json` 读取已保存的草稿，取 `facts.draft` 写入编辑用的 JSON 文件。用 `preset edit ID --from FILE` 审阅并应用编辑，`preset review ID` 查看权限、资源、模型偏好、设备需求和适配差异，最后审批 `preset save ID` 创建精确修订。

- `preset update ID --from FILE` 为已保存的角色准备新草稿，`preset save ID` 保存。`preset rollback ID --revision DIGEST` 选择 Home 的旧修订。任务回执继续保留原批准的修订。
- `preset repair ID --harness HARNESS --revision DIGEST` 从相同定义重建设备上的准备文件。修复原生 Pi 环境使用 `/wardrobe repair` 或 `/wardrobe verify`。
- `preset default ID --harness codex` 审批今后 Lounge 任务选择使用的默认修订。之后用 `preset use default --harness codex --task ID`。Pi 的原生启动默认由 `/wardrobe default` 管理。安装、使用、恢复和导入独立于默认设置。
- `preset export ID --revision DIGEST --output FILE` 审批导出可移植定义，`preset import FILE` 审批后在接收方 Home 记录为不活动修订。身份冲突时先审阅更新。导出不携带本机绑定、认证或会话。
- `preset remove ID --revision DIGEST` 在核对任务、已批准范围和受管默认引用后移除 Home 定义。原生修订及其会话继续由所属 Harness 在自身入口管理。

## 按需 Capability

`lounge capability search pdf` 和 `lounge capability show pdf-text` 查看目录、来源、资源摘要、适用 Harness 和取得方式。低频能力延迟到显式查找或取得时读取。

DOCX 的读取、生成和编辑使用同一取得流程，具体参数见 [DOCX 读写](../capabilities/docx/README.md)。

1. 用 `lounge capability install pdf-text` 预览，再用 `--apply DIGEST` 在 Local State 准备固定版本。相关依赖继续由其原安装工具维护。
2. 用 `lounge capability use pdf-text --harness antigravity --task task-1 --input reports/sample.pdf` 预览并应用取得计划。任务须已有匹配的目录和操作授权。每个 `--input` 应为项目内的相对路径，文件字节和权限模式进入审批。可执行交接还要求任务有 `shell` 权限，并显式传入 `--allow-script`。写入策略须有 `write` 权限，并为每个输出传入 `--output`，绑定项目内现有目录中的新文件路径。
3. 使用批准结果中的 `projectPath`、`inputs`、`outputs`、`resource` 和 `argv` 在原生会话完成工作。可执行 PDF 交接使用完整 `argv`，已绑定计划选择的文件。Antigravity 原生读取根据交接指示选择文件。进程启动和 Harness 权限由原生环境控制。实际写入由工具保护目标文件。各 PDF 路径的用法与证据见 [PDF 文本提取](../capabilities/pdf-text/README.md)。
4. 工作结束后用 `lounge capability release pdf-text --harness antigravity --task task-1` 预览并应用回退到精简环境。另开的原生会话需要退出；若要用干净历史继续工作，请开启普通会话。既有会话保留自己的历史。

`lounge status --capability pdf-text --task task-1 --harness antigravity` 分别显示注册来源、准备回执、取得记录和本机可用性。缺少原生观测时，模型可见性、激活和调用为 `unknown`。已记录的取得是审批与交接事实。

用 `lounge capability validate DEFINITION` 校验自定义定义，再用 `lounge capability add DEFINITION` 审阅和登记。定义使用 JSON `schemaVersion: 1`。身份为 `namespace/name`，名称在目录中唯一，`agent-lounge/` 由 Product 所有。自定义 `resources` 条目包含 `root`、`path`、`sha256`。`home` 根使用 Home 相对路径，`external` 根使用固定的绝对路径。选择 `native` 或 `on-demand-read`、`command: null`、`args: []` 和 `operations: ["read"]`，即可给相应 Harness 交接独立维护的指令文档。完整字段可参考 [内置定义](../capabilities/pdf-text/capability.json)。依赖声明支持 `command:` 与 `python-module:`，本机预检检查声明依赖是否可找到。

自定义脚本交接使用固定摘要的资源和声明的本机命令。`args` 的第一项为 `{resource}`，后续参数固定在定义中，`operations` 为 `read` 和 `shell`。取得时同时需要当前任务的 Shell 授权和显式 `--allow-script`。取得回执以 `executionPolicy: manual-external` 标明由用户在 `projectPath` 手动运行所列 `argv`。执行进程的实际权限由用户选择的运行环境决定。脚本交接不接受 `--output`，注册、安装、取得和 Preset 启动均不运行脚本。

用 `lounge capability update ID --from DEFINITION` 审阅相同身份的新定义和资源摘要。`lounge capability repair ID` 核对并准备登记的固定版本。先释放相关取得记录，再应用 `lounge capability remove ID` 移除 Home 登记和本机回执。内置定义随 Product 维护。外部文件仍归声明的资源所有者。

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
