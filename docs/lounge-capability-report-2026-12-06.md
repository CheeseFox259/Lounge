# Lounge 开发版能力报告

2026-12-06 · macOS arm64 · 从普通任务对话出发

**当前的 Lounge 能从空 Home 开始协调一项工作。** 主对话可以查项目、知识和角色，准备 Home 变更，向已获授权的仓库提出派遣，读回执行证据，还可以现场编写并运行任务专用工具。代码开发由工作 Agent 执行。最影响使用体验的落差出现在交接处：选了哪个 Preset、实际走哪条启动路线、谁获得了哪些工具和技能，是三个需要分别回答的问题。

## 调查基准与当前现场

本机 `lounge --json version` 返回 `1.0.0-dev`，清单的 `sourceCommit` 为空。12 月 6 日安装包的清单 SHA-256 为 `0128480bddac15963af293f3a69c5963ed205f7d470bda1546c1aff918b5266c`。对应开发工作树是 `codex/agent-lounge-next-merge-22`，HEAD 为 `77396c4`，含未提交开发内容。对安装包中 runtime、lounge、presets、skills 下的 TS、Python、JSON、Markdown 逐字节比对，分别 70、44、7、16 个文件与此工作树一致，排除了 node_modules 和缓存。仅用同一 HEAD 的主检出会漏掉新版 TUI、Home 起聊、上下文操作、沙箱自动批准等行为。下文的相对链接指向这份开发工作树。

安装版 CLI 实查默认 Home 有 **0 个登记项目、1 篇知识笔记 README.md、7 个 Product Preset**。通过附件首句在本机任务事件中唯一匹配到该对话，以只读查询确认其仓库、关联 scope、派遣、结果和自建工具修订均为 0，沙箱自动批准关闭。附件中的两次工具名错误确实出现在对话记录中。空任务当时可以做规划、读写任务工具、准备 Home 计划；发起仓库开发还缺目标和授权。[任务入口](../runtime/task-model.ts) · [项目与角色的授权校验](../lounge/task_dispatch.py)

## 任务对话可以直接调用什么

普通任务轮由守护进程组装 **17 个模型工具**。工具列表里没有通用 shell、任意读写文件、网页搜索或浏览器。用户从终端打开的原生 CLI、审批面板以及工作 Agent 收到的工具各走独立入口。`--read-only` 的临时问答使用空工具列表，历史保存在内存。[工具装配](../runtime/task-daemon.ts) · [普通轮和只读轮](../runtime/task-model.ts)

| 用途 | 模型可见的准确工具名 | 调用后发生什么 |
| --- | --- | --- |
| 项目登记 | `home_project_read`、`home_project_preview` | 列表或按 ID 读位置与指导入口。预览增、改、删项目指针，可指定分类、生命周期和指导文件。 |
| 共享知识 | `home_knowledge_read`、`home_knowledge_preview` | 按路径列出或读取 Markdown。新增、更新提交完整正文，也可提出移除。 |
| 角色定义 | `home_preset_read`、`home_preset_preview` | 列出完整定义、看单个角色、草稿或修订。可从空白、已有定义或已有 Preset 派生，准备编辑、保存和回滚。 |
| 状态与派遣 | `lounge_run_status`、`lounge_request_dispatch` | 读仓库、范围、派遣和运行状态；以角色、scope、指令提出一次派遣，可指定项目、ref、harness、retryOf。 |
| 进度与回报 | `lounge_progress`、`lounge_read_results`、`lounge_publish_result` | 按游标读取事件，可短等至 10 秒；读结构化回报与证据，以稳定请求 ID 转发已有回报到本任务。 |
| 自建工具的发现 | `lounge_tool_interface`、`lounge_tool_list`、`lounge_tool_show` | 读编写技能全文和宿主声明，列当前任务工具，读源码、schema 或精确修订。 |
| 自建工具的使用 | `lounge_tool_save`、`lounge_tool_invoke`、`lounge_tool_receipt` | 直接保存修订、按修订执行、读调用回执。保存或基础调用本身不经过 Home 审批面板。 |

三个 Home 预览工具走现有 CLI。有效预览会在 Local State 留下待审计划，含正文的候选可保留到应用时复核。Home 目标内容在批准后才改。用户自己走项目管理面板时，还有直接维护轻量项目指针的路线。[Home 工具](../runtime/home-tools.ts) · [项目直接维护](../lounge/home_setup.py) · [编排工具](../runtime/orchestration-tools.ts) · [任务工具](../runtime/task-tool-model.ts)

### 生成的工具可以做多远

`task-tools` 是主对话通过接口按需取得的第一方编写技能。它规定用 JS 异步函数体、`load("input")`、JSON 输入输出 schema 和精确修订；更新要提交完整定义和当前 `baseRevision`。每次调用有独立脚本状态，回执记录修订、调用者、子调用和结果。职责清单中的“0 个工具”只统计这段任务创建的工具。[技能正文](../skills/local/task-tools/SKILL.md) · [保存和运行](../runtime/task-tool-service.ts)

- 默认五项宿主函数是 `run_status`、`event_wait`、`result_read`、`result_publish`、`dispatch_request`。它们供脚本组合，不应重复计入上表。典型用法是等待指定派遣的回报，核对 outcome 后把回报和说明传回任务。转发参数虽名为 `run`，精确转发要用 `result.id`，因为同一次运行的续作可以产生另一条结果。
- 带事件类型和游标的等待可挂起工具，让用户继续聊天。等待 `result.recorded` 还须给出派遣和运行 ID。守护进程重启后，用户检查中断回执再显式继续；回放按已记录调用处理，不能保证任意外部副作用都可重试。
- 额外能力有三种：`directory_read` 读取已批目录下的 UTF-8 文件，`script_run` 在只读项目环境运行内容已审阅的无参脚本，`service_get` 访问固定 GET 端点。授权绑定工具修订、目标和关联范围；可撤销，更新修订需重新授予。
- 用户可以在特定 **Pi 派遣**中共享固定修订，工作 Agent 的调用受本次仓库与派遣约束。普通对话的 `lounge_request_dispatch` 参数没有修订选择字段；需通过相应面板或 CLI 选择。受管 Codex 派遣不接受这种共享。

依据见[宿主声明和执行器](../runtime/task-tool-executor.ts)、[额外能力](../runtime/task-tool-capabilities.ts)、[派遣准备与共享](../runtime/dispatch-service.ts)和[结果身份](../runtime/dispatch-store.ts)。

## 七个角色以及真正加载的技能

下表的“技能”来自 Product 定义，表示该角色声明的方法。原生路线指 Door 中的角色入口；任务对话发起的后台派遣另有一套装配方式。能力栏采用角色声明的粒度，执行时还要核对本机授权和具体适配器。[角色定义目录](../presets) · [原生路线选择](../lounge/preset_native.py)

| Preset | 职责与交回物 | 声明的技能 | 执行条件与边界 |
| --- | --- | --- | --- |
| Daily Coding | 小范围实现、项目检查、聚焦评审和遗漏 | implement、tdd、code-review、diagnosing-bugs | 读、搜、改、shell。Pi 可选 Wardrobe 或直接投影，另有 Codex、Claude、Kimi 原生编码与 Antigravity 路线。委派需显式授权。 |
| Minimal Coding | 按项目指导完成最小改动，交回实际检查 | 无 | 声明 **code.read、code.edit、shell**，没有独立 code.search。支持与 Daily 类似的原生入口。 |
| Backend | 接口或数据变更，核对正常输入、错误路径与兼容性 | tdd | Codex 项目沙箱；角色要求复现或验证失败条件，启动路线明确记录声明技能未注入。服务、数据库、依赖等另有授权边界。 |
| Frontend | 在关联 worktree 完成界面改动，交回补丁、复验步骤及交互证据 | 无 | Codex worktree 沙箱。该启动路线关闭浏览器和计算机操作集成；真实交互证据来自另行授权的浏览器，缺证时交回待验项。 |
| Project Manager | 澄清需求、形成规格和编号故事，拆出带验收和直接依赖的纵向工单 | grill-with-docs、grilling、domain-modeling、to-spec、to-tickets | Pi 路线，读、搜、改，无 shell。检查覆盖和依赖环是角色要求；允许写哪些 tracker、术语或 ADR 路径依赖任务指令与实际文件权限。 |
| Researcher | 从批准文档作答，返回带来源、定位符、引文的断言及局限 | 无 | 专用路线是独立 Claude 会话。先提取已批证据，返回后程序检查引文确实出现在指定位置。语义是否支持结论仍需判断；外部一手资料须先取得并归档。 |
| Reviewer | 按严重度输出文件、行、证据、影响和未查范围 | 无 | 只读、检索，无编辑、shell 或委派。可走后台 Pi，也可由用户通过独立审查入口选择项目、目标和文件。两条路线能看到的材料与工具有差异。 |

**相同角色在不同入口会获得不同上下文。** 普通主对话提示只教 Home 使用、派遣和取回结果，按需调用 `lounge_tool_interface` 得到 `task-tools` 正文；`home_preset_read` 给的是角色定义，产品没有给主对话注册通用技能正文读取器。后台 Pi 构造独立资源加载器，`getSkills()` 直接返回空数组，实际输入包含角色指令、预期输出、完成条件、项目指导和派遣指令。其基础工具按批准操作组合为 `read`、`edit`、`write`、`bash`，可以再加共享任务工具。例如只读 Reviewer 的常规后台 Pi 工具只有 `read`，没有单独的搜索工具。后台 Codex 要求 shell 范围，使用 App Server 的原生线程、权限配置和角色指令。[主对话提示](../runtime/task-model.ts) · [Pi 工作会话](../runtime/dispatch-pi-worker.ts) · [Pi 工具映射](../runtime/dispatch-pi.ts) · [Codex 工具映射](../runtime/dispatch-codex.ts)

Door 的 Pi 直接启动路线会从已审阅资源组或产品目录解析技能，逐项传入 `--skill`；Wardrobe 路线核对原生修订。即使文件已传入，带手动调用标记的技能仍可能不出现在默认摘要里。以 PM 为例，能在后台按角色指令起草规格，和在原生 Pi 环境使用五份方法文档，是两种不同的交付条件。[Pi 技能选择与启动](../lounge/preset_native.py) · [PM 路线说明](../docs/preset-project-manager.md)

### 安装包里的技能正文要求什么

安装包包含 1 份本地 `task-tools` 和 9 份上游技能正文。开发仓库还保存了其他上游资源。下表按实际随包内容整理，未将开发者自己在 Codex 中安装的同名 skill 算入产品。上游固定版本为 `6f7f7831`。[固定来源](../skills/upstream/matt.lock.json)

| 技能 | 读完正文后能确定的工作方法 |
| --- | --- |
| [implement](../skills/upstream/matt/implement/SKILL.md) | 从规格或票据进入实现，调用 TDD、做类型与测试检查、请求评审。正文结尾要求提交当前分支，实际执行仍取决于任务授权。 |
| [tdd](../skills/upstream/matt/tdd/SKILL.md) | 在公开接口上验证可观察行为，每次用一个失败测试推进最小实现，再重构。 |
| [code-review](../skills/upstream/matt/code-review/SKILL.md) | 固定 diff 基点，按项目标准与原始规格两个方向独立检查。正文要求并行子代理，另需执行路线支持委派。 |
| [diagnosing-bugs](../skills/upstream/matt/diagnosing-bugs/SKILL.md) | 先建立可重复的成败信号，提出并检验假设，再修复和复验；记录中需要处理秘密信息。 |
| [grill-with-docs](../skills/upstream/matt/grill-with-docs/SKILL.md) | 正文本身很短，要求调用 grilling 与 domain-modeling；使用效果取决于后两项能否被调用。 |
| [grilling](../skills/upstream/matt/grilling/SKILL.md) | 按决策依赖分轮提问，一轮列出当前可以回答的问题和建议，等反馈再推进。 |
| [domain-modeling](../skills/upstream/matt/domain-modeling/SKILL.md) | 用边界案例澄清领域术语，把已商定的语言与重要决定写入项目 glossary 与 ADR。 |
| [to-spec](../skills/upstream/matt/to-spec/SKILL.md) | 综合已商定的对话，确认验证入口，整理问题、方案、用户故事和实现决策；正文包含向 tracker 发布规格。 |
| [to-tickets](../skills/upstream/matt/to-tickets/SKILL.md) | 沿可演示的端到端结果拆票，标直接阻塞关系，按本地或远程 tracker 约定输出。 |

因此，PM 能提出工单并不证明存在自动依赖图校验器，Daily 声明了 code-review 也不证明它派了两名评审者。另一个实际差异是上游技能中的提交、发布或委派步骤可能超出本次角色范围。审阅一次具体运行时，应看实际工具和工件。Researcher 专用路线则确有程序级引文校验。[PM 角色契约](../presets/project-manager.json) · [研究证据校验](../lounge/research.py)

## 一件开发任务实际怎样走完

1. **从 Home 起聊。** 即使没有仓库，主对话也能澄清目标、准备登记与知识计划、编排已有任务数据。用户可在 `/projects` 登记或扫描，在 `/approvals` 审阅会话提出的变更。登记提供位置与指导入口；设备授权、角色对应的任务 scope 决定可做哪些操作。`/add-repo` 关联其他仓库，`/env` 查看和关联已批范围。模型从状态工具发现已关联的 scope；服务端另会按给定 ID 复核批准记录，已有关联时再核对其摘要。[Home 与任务流程](task-sessions.md) · [范围复核](../runtime/task-daemon.ts)
2. **选人、选起点、选执行位置。** 主对话以精确 scope、角色、目标提案，默认 harness 为 Pi、ref 为 HEAD；后台适配器有 Pi 和 Codex。一般由用户在 `Ctrl+G`、`/dispatch` 或 CLI 确认。任务级 `/auto-approve` 默认关闭；开启后，有效操作全部属于 read、write、shell 的新提案可以自动获批，显式 `retryOf` 重试仍走单独决定。模型工具未暴露 `executionMode`，其提案默认用独立工作树。用户在派遣面板选择自动位置时，可在单写入者条件下原地执行；同任务同仓有 pending/running 派遣时转为独立工作树。[派遣服务](../runtime/dispatch-service.ts) · [自动批准条件](../runtime/task-daemon.ts) · [面板选择](../runtime/dispatch-panel.ts)
3. **执行期间保持对话可用。** 用户可继续与 Lounge 交谈，流式期间转向、排队或停止；退出终端后由守护进程管理已接收的工作。可切换、分叉、导出对话，手动压缩上下文，选择模型。终端 Cuckoo 提醒可跳转目标会话并返回原草稿。对话时间线保存工具状态，而后续轮次主要从用户与助手文本、可选压缩摘要重建上下文；需要精确事实时应重读状态或回执。[对话模型](../runtime/task-model.ts) · [终端命令](tui.md)
4. **接回结果，按证据继续。** 完成、阻塞、失败或中断会形成可读结果，包含任务、项目、派遣、运行、结果 ID，以及能采集到的 Git 和检查证据。回报会进入任务；普通回报到达本身不会自动开启新一轮主模型推理。用户可以跟进，或让此前挂起的任务工具等特定事件再处理。可继续的运行能沿用原生历史；Pi 和 Codex 支持在旧写入者停笔并核实权限后交接同一工作树。[回报落库](../runtime/dispatch-store.ts) · [任务和提醒](../runtime/task-daemon.ts) · [接手与恢复](task-sessions.md)
5. **组合检查与交付。** 为每个仓库设置集成基点和检查命令后，可将具备合格 Git 证据的结果排入任务集成分支，分别检查来源、组合结果和分支位置。冲突或检查失败留回执，可交回原 Agent 修复并重验。交付时按仓分别授权本地目标分支；一个仓被占用不会迫使其他仓重做。转发工作回报、把代码交给本地分支、远程发布是三项不同动作；上表中的 `lounge_publish_result` 只完成第一项。[集成服务](../runtime/integration-service.ts) · [交付与清理](../runtime/delivery-service.ts)

用户还有 `/review` 独立只读审查、`/terminal` 原生终端和 `/deliver` 交付等入口。Bookshelf 管共享知识，Noticeboard 管项目，Workbench 管技能来源、差异和修订，Toolbox 管按需能力，Wardrobe 管 Preset，Door 负责选好环境后进入具体 Harness。PDF 文本提取、DOCX 正文与表格读取及受限的新文档写入、XLSX 指定范围与可核对求和、归档一手来源登记均有适配。能力需要对应依赖和任务选择；Researcher 专用入口只消费已批证据。普通主对话没有因此获得 PDF 上传分析、联网检索或文档写入工具。[独立审查](../runtime/review-panel.ts) · [文档能力目录](../capabilities) · [管理入口](lounge-cli.md) · [Harness 支持范围](support-matrix.md)

## 对附件自述的核对

| 自述或容易形成的预期 | 当前实现的结论 |
| --- | --- |
| “0 个任务工具，等给仓库才能开始” | 0 是本任务自建修订数。17 个直接工具已经装配。登记、知识维护、规划或编写仅处理任务数据的工具，无须先有仓库。 |
| “登记、派发、工具写入都停在待批准” | 对话修改 Home 有审批，附件这次的派遣默认也要审批；任务工具保存会立即留下修订，调用会立即留下回执。用户可启用新沙箱派遣的自动批准。当前自述中的“每次派遣”也写在系统提示和 task-tools 正文里，与这个运行分支有偏差。 |
| “Preset 挂载了这些 skill” | 七份定义和列出的技能名基本准确。列表读取本身就返回完整定义，因此附件只另行展开两个角色并不能证明其余五个没读到。后台 Pi 不加载这批 SKILL.md；Door 的 Pi 路线有显式投影。 |
| “Minimal 是 read、shell” | 漏了 code.edit。是否真正可编辑要以本次角色、scope 和工具回执为准。 |
| “PM 保证追问质量，Researcher 核查证据，Reviewer 能独立审查” | PM 的提问方式和交付质量主要由模型执行角色指令；Researcher 专用入口另有引用位置及原文匹配；Reviewer 的独立会话和工具限制有实现。三者的保证强度不同。 |
| “F11 → C 查看授权” | 随包技能仍有旧按键。当前工作区用 `/tools` 打开工具中心，用 `2` 或左右键切到能力页，回到调用页以 Enter 或 R 继续符合条件的中断调用。授予与撤销可走 CLI。 |
| 两次猜错 `lounge_preset_read`、`lounge_knowledge_read` | 当前注册名是 `home_preset_read`、`home_knowledge_read`。这次模型看得到准确 schema，现场仍发生了两次错误调用，随后纠正。该样本能定位一次发现问题，不能据此估计发生率。 |

上述对照依据为[角色列表返回内容](../lounge/presets.py)、[工具编写说明](../skills/local/task-tools/SKILL.md)、[工具中心按键](../runtime/task-tool-panel.ts)、[实际角色定义](../presets/minimal-coding.json)及前文各执行入口。

## 本轮验证记录

安装版执行了 version、project list、bookshelf list 和 preset list，并只读核对附件对应的任务计数。行为复验使用与安装包匹配的开发工作树、隔离 Home、临时 Git 仓库和受控模型响应。这里验证的是流程确实接通；MiniMax 在真实业务任务中选择角色、编写工具、拆票和评审的质量，仍只有附件这一段交互可供观察。

| 本轮覆盖 | 通过的既有用例及证据 |
| --- | --- |
| 对话与派遣 | Home 工具收到 CLI 失败诊断，后台 Reviewer 待批及运行期间主对话仍可用，阻塞结果返回，临时只读问答，原地派遣与并发切换工作树。 [Home](../tests/test_home_change_plans.py) · [Reviewer 编排](../tests/test_task_orchestration.py) · [工作区](../tests/test_workspace_experience.py) |
| 自建工具 | 在受控模型的真实工具调用链上保存、执行、修订；目录授权按修订生效；Pi 工作 Agent 只拿到获批修订；中断等待经用户继续后只交付一次。 [修订](../tests/test_task_tools.py) · [能力授权](../tests/test_task_tool_capabilities.py) · [派遣共享](../tests/test_dispatch_task_tools.py) · [等待](../tests/test_task_tool_wait.py) |
| 角色与交付 | PM 的选择与恢复保留技能，Backend 限定权限交集，Researcher 校验离线证据和引文；两个仓库分别授权本地交付目标并单独重试。 [PM](../tests/test_project_manager_preset.py) · [Backend](../tests/test_backend_preset.py) · [Researcher](../tests/test_researcher_preset.py) · [双仓交付](../tests/test_task_delivery.py) |

另选的集成用例检查“来源各自通过，但组合检查失败”时是否保留日志、输入成果和前一次已验证分支。首次运行期间，测试在结果落库前按 run ID 查询，CLI 返回 `Unknown work result`，用例提前退出；单独原样复跑通过。合计 **13 个不同用例均有通过记录，12 个首跑通过、1 个复跑通过**。这次观察说明消费者若要等待回报，先等 `result.recorded` 比假定运行 ID 已可查询更可靠。没有做全量回归或在线模型质量测评。[组合失败用例](../tests/test_task_integration.py) · [结果读取语义](../runtime/orchestration.ts)

## 与使用效果直接相关的三个观察

- **空 Home 的第一步可以更准确地描述。** 给出仓库路径足够准备登记，却还不足以直接派 Reviewer。对话能做到哪一步、下一步由谁操作，在“设备授权 → 角色 scope → 任务关联 → 派遣”这段最容易混淆。
- **角色说明需要带上启动入口才有预测价值。** 同一个 PM，后台 Pi 能执行角色指令，Door 的 Pi 还能获得技能文件。相反，Backend 即使声明 tdd，其专用 Codex 路线也不会注入正文。仅展示角色的技能列表会掩盖这个差异。
- **回执比助手的口头承诺更能描述进度。** Home 的待审摘要、自建工具的已保存修订、派遣的 pending/running、工作回报的 evidence、本地分支的交付回执各有独立含义。此次自述把其中三种说成同一种“待批准”，也沿用了技能正文中过期的快捷键。这两处都有可逐项核对的实现依据。
