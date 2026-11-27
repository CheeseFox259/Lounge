# Agent Lounge 当前阶段工作文档

日期：2026-11-27

阶段：首版垂直闭环验收完成，准备进入日常可用性硬化与按需扩展设计

用途：作为后续设计、任务拆分和交接的共同基线；不是新的实施规格，不授权提交、推送或扩展实现。

## 1. 当前结论

Agent Lounge 已完成当前规格中的 **15/15 张工单**，Bookshelf、Noticeboard、Workbench、Toolbox、Wardrobe、Door 六个逻辑模块均已打通至少一条真实可用路径。

当前状态应理解为：

- **技术闭环成立**：统一入口、项目发现、资源维护、按需能力、Preset、恢复、跨仓库开发和显式交接均已验收。
- **代表性样本成立**：一个真实技能维护闭环、一个低频 PDF 能力、两个 Preset、一个真实跨仓库任务和一个桌面端任务已经覆盖。
- **尚非全场景完成**：没有覆盖完整 Harness × 前端 × 模型 × Capability 矩阵，也没有一次创建全部职能 Preset 或垂类能力。
- **工程基线尚未收尾**：Agent Lounge 与 Char 的最新改动仍未提交、未推送。
- **下一阶段重点**：不是重建控制面，而是把已验证路径变成稳定、低维护、可恢复的日常使用方式，再按真实需求扩展 Preset 和 Capability。

“15/15 resolved”只表示当前规格的验收范围完成，不表示设计稿中每一种可能组合都已实现或验证。

## 2. 权威来源与阅读顺序

后续设计应按以下顺序读取：

1. 根目录 `AGENTS.md`：跨仓库边界、共享资源入口和 Git 权限。
2. `GLOSSARY.md`：Capability、Customization、Preset、任务会话等领域语言。
3. `.scratch/agent-lounge/spec.md`：本地 tracker 中的权威规格。
4. `docs/design.md`：上述规格的可读镜像，包含 D01–D20 与 T01–T13。
5. `docs/adr/0001-separate-upstream-and-local-skills.md`：上游、本地定制及六种作用范围的既定决策。
6. `.scratch/agent-lounge/issues/`：15 张工单的验收条件与历史记录。
7. 本文：当前实现和证据的状态快照，不覆盖规格、ADR 或原生验收记录。

注意：`docs/design.md` 顶部的 `ready-for-agent` 是规格的分诊状态，不是实现进度；其中 Further Notes 记录了设计时的历史缺口，当前进度以工单和后续证据为准。

## 3. 架构与所有权边界

Agent Lounge 是控制面，Pi、Kimi Code、Claude Code、Codex、Antigravity 是原生执行面。六个模块是逻辑职责，不要求各自形成独立程序。

| 范围 | 权威所有者 | Agent Lounge 的职责 |
| --- | --- | --- |
| 公共知识、项目指针、共享 Preset 定义 | Agent Lounge | 维护唯一来源、按需导航、验证和版本化 |
| 业务代码、项目知识、测试、项目 tracker | 各业务仓库 | 只保存导航和授权引用 |
| Pi 草稿、安装修订、默认和原生会话绑定 | Pi Wardrobe | 生成可移植定义并调用原生生命周期 |
| Pi 受管技能、扩展和模型习惯 | Perfect Pi | 登记精确来源，不接管其同步机制 |
| Char 插件源码与桌宠行为 | Char | 保存跨仓库导航，不复制插件源码 |
| 设备绑定、认证、账号和本机别名 | 原生 Harness 或本机私有存储 | 只保存非秘密需求标识和满足状态 |
| 第三方资源 | 上游或原生包管理器 | 固定来源、比较差异，不建立第二套包管理器 |

不得把后续扩展实现成统一聊天客户端、新的 Agent 运行时、自动模型调度平台或集中式业务仓库。

## 4. 模块现状

### 4.1 Bookshelf：公共知识与项目自治

**首版状态：完成。**

已实现：

- 根 `AGENTS.md` 保持轻量导航，公共知识按需读取。
- 公共知识、项目知识、Harness 知识和本机知识具有明确归属。
- 项目专属 tracker、术语、ADR 和测试命令留在业务仓库。
- Perfect Pi、qq-bot、dataspace 的初始化配置已应用，客厅中的重复 setup 草案已删除。
- Codex 更新公共知识后，Kimi 在真实原生会话中通过两次 `Read` 找到并读取同一权威文件，没有预载完整书架。
- `/retro` 采用“候选 → 用户选择 → 正确归属实施 → 复验”的人在回路流程。

主要入口：

- `AGENTS.md`
- `docs/retro-ownership.md`
- `docs/agents/`
- `repos/`

当前边界：

- 没有自动会话记忆提取、自动规则追加或自动知识沉淀。
- 公共知识是否有长期价值仍需人或智能体基于证据判断，健康检查不替代内容审查。
- 下一阶段应优化真实使用中的发现成本，而不是预先建立更大的 Wiki。

### 4.2 Noticeboard：项目导航、生命周期和授权

**首版状态：完成。**

已实现：

- 分类项目索引与 `repos/workspaces.txt` 提供项目指针和授权目录清单。
- 当前健康检查报告 **12 个项目指针、14 个授权目录范围**。
- 能识别实际 Git 根、嵌套仓库、容器目录、非 Git 工作区及主克隆与 worktree 的关系。
- 支持 `active`、`maintenance`、`paused`、`archived` 四种显式生命周期状态。
- 移除登记只删除导航和授权引用，不删除本地或远程代码。
- 跨仓库任务只获得所选项目与 worktree 的范围，不能用 Home 根或代码父目录替代授权。
- 五种 Harness 均完成一次真实启动和项目指导发现；Claude Code 与 Codex 的工作区信任已由用户确认。

主要入口：

- `repos/`
- `tools/check-home.py`
- 各 `harnesses/<agent>/` 项目级配置
- `.scratch/agent-lounge/native-entry-verification.md`

当前边界：

- 新项目登记、移除和生命周期变化仍是显式维护操作，不根据会话活动自动推断。
- 原生入口探针中的部分实际模型身份仍为未知，不能由 CLI 启动成功推断。
- 14 项目录范围会随项目登记变化而变化，后续设计不能把这些数量写成固定契约。

### 4.3 Workbench：上游、本地定制、候选与恢复

**首版状态：完成。**

已实现：

- Matt 上游保留固定提交和完整目录哈希；当前锁定提交为 `6f7f7831a625f040a8e06a0e7954826b87ce775a`。
- `implement` 样本证明 Pi 选择 Perfect Pi 的定制，Codex 选择官方上游；两个权威来源保持独立。
- Customization 支持公共、Harness、模型、Harness × 模型、项目、任务六种范围，以及冲突键和权限收紧。
- 三方更新预览区分 `NO_CHANGES`、`PENDING_REVIEW`、`NEEDS_REPAIR`、`INVESTIGATION_FAILED`。
- 候选清单绑定固定来源、逐文件决定、依赖文件、字节摘要和文件模式。
- 只有同一已验证摘要才能安装；安装不自动激活，显式试用不改变启动默认。
- 已验证健康检查、固定计划 Repair、健康修订 Rollback 和引用保护。
- 真实模型试用与真实技能修订安装恢复均已完成。
- Codex 的同名技能问题通过仅客厅生效的薄入口处理，客厅外原生行为不变。

主要入口：

- `skills/resources/README.md`
- `tools/preview-skill.sh`
- `tools/workbench-skill.sh`
- `tools/check-home.sh --inspect-skill …`
- `harnesses/codex/lounge.sh`

当前边界：

- 当前完整维护闭环以 `implement` 和 Pi 为主要样本，不代表所有第三方资源已经接入。
- 外部依赖安装和候选脚本执行没有自动放权，仍需单独授权和后续适配。
- Workbench 管理技能运行环境，不回滚业务代码或外部系统副作用。
- 旧预览缺少固定依赖清单时必须重新生成，不能沿用旧审阅摘要。

### 4.4 Toolbox：默认负载与按需 Capability

**首版状态：完成一条代表性闭环。**

已实现：

- 区分已安装、已注册、可见、激活、已调用和可用性，不把磁盘文件等同于模型可用。
- `agent-lounge/pdf-text` 默认位于技能发现路径之外，不向普通 Coding 会话增加摘要或工具 schema。
- Pi 通过显式新会话注册 `lounge_pdf_text`，结束后返回普通精简会话。
- Kimi 通过原生 `Read` 与 `Bash` 按需读取同一权威提取程序，不伪装成动态工具注册。
- Pi 原生测试覆盖注册、可见、激活、实际调用和恢复；真实模型任务也已完成。
- 已记录默认、启用和恢复后的工具数量、描述字节及可获得的 Token；真实服务商费用未知时不宣称已测量。
- PDF 路径限制在项目内，越界路径和逃逸符号链接会被拒绝。

主要入口：

- `capabilities/pdf-text/README.md`
- `capabilities/pdf-text/extract.mjs`
- `harnesses/pi/pdf-text.ts`

当前边界：

- 只有 PDF 文本提取完成端到端闭环；DOCX、Excel、学术能力等没有因此自动完成。
- Pi 使用新会话激活，Kimi 使用按需读取；二者不是同一种原生能力。
- 原生会话内热卸载、Desktop 和其他 Harness 支持仍待验证。
- 简单 PDF 有时可由 Harness 自带读取工具处理，专用 Capability 的必要性应由真实任务判断。
- 下一阶段不应为每项能力增加一个常驻“启用工具”。

### 4.5 Wardrobe：Preset、职能、恢复与分享

**首版状态：完成首批两个 Preset。**

已实现：

- `agent-lounge/minimal-coding`：提供有范围的代码修改和验证环境，默认技能摘要为空。
- `agent-lounge/reviewer`：只读审查，要求按严重程度报告文件、行号、证据和影响。
- 支持从空白、已有定义和已有 Preset 创建草稿，审阅后准备 Pi 原生包。
- 保存、显式使用和设置启动默认是独立操作。
- 环境回执区分工具注册、激活、模型上下文可见性和实际调用；不可观测项显示未知。
- 项目 Preset 偏好只提供建议，不自动切换环境；跨仓库偏好冲突会停止并报告。
- 共享 Preset 默认精确恢复；Pi 专属 Preset 可显式使用 Wardrobe 原生跟随模式。
- 已验证启动默认改变后仍恢复原绑定修订，以及无原生恢复接口时生成任务级环境记录。
- 分享流程覆盖导出、预览、审阅摘要、非活动导入、必需绑定阻止启动和可选绑定降级。
- 接收方隔离原生任务及撤销必需绑定后的阻止行为已验证。
- Reviewer 通过独立 Pi 会话提供受限工具和最小代码范围，不宣称原生子智能体隔离。

主要入口：

- `docs/preset-lifecycle.md`
- `docs/preset-recovery.md`
- `docs/preset-sharing.md`
- `presets/minimal-coding.json`
- `presets/reviewer.json`
- `presets/reviewer.md`

当前边界：

- 目前只有 Minimal Coding 和 Reviewer；前端、后端、项目经理等角色尚未实现。
- 其他 Harness 可以审阅和保留可移植定义，但不等于已拥有 Pi 同等的原生激活和恢复能力。
- 跟随模式的参考证据来自 Pi Wardrobe 原生夹具，不是 Lounge CLI 对跟随模式的独立集成测试。
- 某些旧 Wardrobe 提交缺少所需恢复接口；版本兼容必须按实际回执处理。
- 恢复环境不恢复业务代码、模型服务端版本或认证状态。

### 4.6 Door：原生入口、桌面任务与显式交接

**首版状态：完成。**

已实现：

- Pi、Kimi Code、Claude Code、Codex、Antigravity 均能从 Agent Lounge 启动并定位项目。
- Codex 和 Antigravity 使用薄 Shell 封装补足原生参数，不关闭沙箱或扩大全局权限。
- 真实跨仓库任务已在 Char × Agent Lounge 中完成：Char 拥有插件，Agent Lounge 只增加导航。
- Antigravity Desktop 以 Agent Lounge 为受信任工作区，在 Minimal Coding 环境下完成命名任务、双项目上下文读取和显式跨 Harness 交接。
- 原会话保留，核心流程不依赖坐标点击脚本。
- Char 的 Antigravity CLI/Desktop 集成已由用户完成原生验收，包括导入、自检、气泡、应用级点击、Ctrl+B 和热维护。
- Desktop 只承诺应用级激活，不承诺精确定位某个聊天或 pane。

主要入口：

- 根 `README.md`
- `harnesses/`
- `docs/preset-recovery.md` 中的任务级记录
- Char 仓库 `integrations/antigravity/`
- `.scratch/agent-lounge/evidence/ticket-15/user-acceptance.json`

当前边界：

- Desktop 验收结论来自用户明确反馈“全部成功”，没有独立截图或原生日志。
- 没有自动创建、查找或恢复所有桌面会话的统一机制；当前采用原生入口和显式 Handoff。
- Handoff 只传目标、项目与 worktree、决策、环境、证据、待办和下一步，不复制完整聊天历史。
- CLI 与 Desktop 的支持证据始终分开记录。

## 5. 横切能力现状

### 5.1 健康检查与安全

`./tools/check-home.sh` 当前通过，覆盖：

- 项目指针、嵌套 Git 根和授权目录一致性。
- 上游固定版本、目录哈希、技能链接和资源所有权。
- Capability 与内置 Preset 定义。
- Antigravity 插件结构及 Harness 启动入口。

健康检查保持只读，不联网更新、不自动修复、不修改业务仓库。

继续有效的安全边界：

- Preset 和 Customization 只能收紧原生权限，不能授予新权限。
- 提交、推送、发布和远程 tracker 写入需要明确授权。
- 分享内容不得包含凭据、设备私有路径、认证、首次接入备份或完整会话。
- `.scratch` 中可能含原生会话和本机测试材料，发布或迁移证据前必须审查，不能整目录公开。

### 5.2 当前有效验证证据

| 范围 | 当前有效结果 | 说明 |
| --- | --- | --- |
| Agent Lounge Python | **44 项通过** | 见 `.scratch/agent-lounge/evidence/acceptance-python.log` |
| Pi 恢复原生测试 | **2 项通过** | 见 `acceptance-recovery-native.log` 与 ticket-12 后续复验 |
| Preset 接收方隔离流程 | **通过** | 覆盖导出、审阅、非活动导入、必需绑定、原生任务和撤销绑定 |
| Char 当前修正实现 | **7 项通过** | 覆盖扁平 Hook、完整转录路径、终止原因、共享维护和 CLI 回归 |
| 真实跨仓库任务 | **通过** | Char × Agent Lounge，独立工作树与正确资源归属 |
| Desktop 原生验收 | **用户报告通过** | ticket-15，无独立截图或原生日志 |
| 健康与格式检查 | **通过** | `check-home.sh` 及两个工作区 `git diff --check` |

历史证据的使用规则：

- 39 项 Python、6 项 Char 测试是较早记录，已被后续 44 项和当前 7 项结果补充或替代。
- ticket-05 的 `summary.json` 保留了任务发生时“Desktop 待验收”等历史状态；当前状态以 Char 的 `VERIFICATION.md` 和 ticket-15 为准。
- 实现未变时可复用既有证据；行为相关代码变化后，只重跑受影响测试并更新对应回执。

### 5.3 Retro 已产生的真实改进

跨仓库插件任务中发现 CLI/Desktop 共享配置在并发维护时可能丢失 Hook 条目。该改进归属 Char 适配器，而不是 Home 或 Harness 全局配置；共同维护锁、并发检查和两种卸载顺序已验证。

这证明当前 Retro 路径可以工作，但不要求每个顺利任务都生成改进或更新客厅。

## 6. 当前工作区与版本状态

| 工作区 | 分支 | 当前基线提交 | 状态 |
| --- | --- | --- | --- |
| `/Users/superhacker/Codefield/Agent_Lounge` | `codex/agent-lounge-integration` | `f87705ab901ab7d84c1e4dd71d1f046c9c0e8099` | 基线之后有大量已修改和未跟踪文件，未提交 |
| `/Users/superhacker/Codefield/worktrees/char-antigravity-desktop` | `feat/antigravity-desktop` | `42554fd55b5e8858dc21fdcf784de052699e83c3` | Desktop 实现、修正、测试和文档未提交 |

两个工作区均未推送。Perfect Pi 的远程标签创建是此前单独授权的外部操作，不代表上述代码已发布。

**后续设计必须把“未提交的可交付成果”与“尚未实现的功能”分开。** 不应重新实现已存在于工作区的模块，也不应在未审阅 diff 的情况下把当前状态当成干净基线。

## 7. 距离稳定日常使用的主要缺口

### P0：成果固化

- 审阅并建立包含最新实现的新 Git 基线；提交和推送需用户明确授权。
- 保持权威规格、可读镜像、工单、模块文档和证据的时间关系清晰。
- 防止后续会话根据旧 summary 或旧测试数量重复开发、错误回退。

### P1：日常路径的持续可用性

- 当前多数流程完成了一次或少量代表性验收，尚缺长期使用中的摩擦数据。
- 需要观察启动、项目发现、Preset 选择、显式启用、恢复和 Handoff 是否仍需要频繁手工解释。
- 只有重复出现且有证据的问题才进入 Retro；不应为了“产品化”新增长驻守护进程或自动同步。

### P1：支持矩阵的显式分层

- 当前是风险驱动样本，不是完整矩阵。
- 后续应为常用 Harness、前端和模型组合记录原生支持、适配支持、新会话替代、独立会话替代、不支持和待验证。
- 优先覆盖用户真实高频组合，不追求一次性跑完整笛卡尔积。

### P2：更多职能 Preset

- 当前只有两个 Preset，尚不能覆盖完整职能工作流。
- 新角色必须来自真实任务，并明确输入、输出、完成标准、工具边界、写入范围和委派条件。
- 需要区分可移植角色意图与各 Harness 原生适配，不能把 Pi 的能力宣称为所有 Harness 的能力。

### P2：更多按需 Capability

- 当前只有 PDF 样本，尚未证明文档、学术或其他垂类能力的通用接入成本。
- 每项新增能力都必须验证默认不可见、显式取得、真实任务、恢复、权限和负载。
- 应优先复用现有读取工具、显式路径、新会话或 Preset，不建立常驻工具膨胀。

## 8. 下一阶段建议的设计包

以下是设计入口，不是已批准工单。

### A. 基线固化与状态治理

目标：让当前已验收成果成为可审阅、可恢复、可交接的工程基线。

设计内容：

- 提交范围和证据审查方式。
- 规格状态与实现状态的展示方式。
- 历史证据的 supersede 规则。
- 新设备从 Git 检出重建的实演练。

完成判定：新会话能准确识别当前实现，不重做旧工单；最新代码有明确版本基线；重建不依赖未说明的本机状态。

### B. 核心日常流程硬化

目标：优化“从客厅进入 → 找项目 → 选环境 → 做任务 → 验证 → 交接或结束”的现有路径。

设计内容：

- 收集真实使用中的重复手工步骤。
- 保持原生入口和最小适配，不引入统一 UI。
- 普通启动不执行上游检查、全历史扫描或完整审计。
- 顺利任务结束不产生额外维护。

完成判定：高频组合可以重复完成真实任务，失败时有明确诊断和恢复入口，没有静默环境切换或权限扩大。

### C. 常用组合支持矩阵

目标：把“能用”精确化为“哪些组合以何种方式可用”。

设计内容：

- 选择真实高频 Harness、前端和模型组合。
- 按 D16 的支持状态记录能力与替代路径。
- 将 CLI、Desktop、原生、适配和未知证据分开。

完成判定：用户能在开始任务前知道实际支持方式；替代路径通过不会被写成原生通过。

### D. 一个新职能 Preset 的垂直扩展

目标：复用 Wardrobe，而不是新建角色运行时。

设计内容：

- 从真实任务选择一个角色。
- 定义角色契约、最小能力、模型偏好、设备需求和验收任务。
- 验证草稿、审阅、非活动安装、显式使用、默认独立、恢复和分享。

完成判定：该角色在目标任务中产生可验收结果，未继承不必要的历史、工具或权限。

### E. 一个新低频 Capability 的垂直扩展

目标：验证 Toolbox 的接入成本，而不是增加默认负载。

设计内容：

- 选择实际反复出现的低频需求。
- 确定权威资源、设备依赖和各 Harness 的真实启用策略。
- 验证默认隐藏、显式使用、恢复和负载对照。

完成判定：普通 Coding 环境不增加对应摘要或 schema；需要时可以完成真实任务；结束后无意外权限、进程、钩子或扩展残留。

## 9. 后续设计前需要作出的选择

1. **高频组合**：下一阶段优先保证哪些 Harness、Desktop/CLI 和模型组合？
2. **日常摩擦**：真实使用中最常重复的手工步骤是什么，是否值得适配？
3. **下一职能**：前端、后端、项目经理或其他角色中，哪一个已有真实任务需求？
4. **下一能力**：哪个低频任务已重复到值得形成 Capability？
5. **证据标准**：哪些路径接受用户报告，哪些必须补原生日志、截图或自动化证据？
6. **版本边界**：当前 Agent Lounge 与 Char 改动如何分组提交，是否以及何时推送？
7. **支持承诺**：哪些组合是正式支持，哪些只提供新会话或独立会话替代？

这些问题应通过实际使用记录和下一轮设计解决，不需要在当前文档中预先虚构答案。

## 10. 推荐的下一步

先单独处理 **P0 基线固化**，再以 **B：核心日常流程硬化** 作为下一份实施规格的主线。C 提供支持边界，D 和 E 各选一个真实需求做垂直扩展，不同时铺满所有角色和能力。

下一份规格应继续采用最高验收 Seam：真实原生任务会话。静态检查、隔离测试和 CLI 结果不能替代对应的桌面、模型或真实任务证据。

## 11. 常用复验入口

```bash
cd /Users/superhacker/Codefield/Agent_Lounge
./tools/check-home.sh
python3 -B -m unittest discover -s tests
```

按需运行原生恢复测试：

```bash
WARDROBE_TEST_ROOT=/path/to/pi-wardrobe node --test tests/test_preset_recovery.mjs
```

检查工作区状态：

```bash
git -C /Users/superhacker/Codefield/Agent_Lounge status --short
git -C /Users/superhacker/Codefield/worktrees/char-antigravity-desktop status --short
```

实现未变时不要为了形式重复完整验收；发生行为变化时，按受影响模块和证据等级复验。
