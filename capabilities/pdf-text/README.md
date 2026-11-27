# 按需能力 · PDF 文本提取

| 登记项 | 说明 |
| --- | --- |
| 身份与用途 | `agent-lounge/pdf-text`，提取本地 PDF 现有的文本层 |
| 所有者与权威资源 | Agent Lounge 当前 Git 检出中的 [提取程序](extract.mjs)。Poppler 由设备维护者独立管理 |
| Pi 适配 | [Pi 原生扩展](../../harnesses/pi/pdf-text.ts) 在显式启动的新会话中注册 `lounge_pdf_text` |
| Kimi 适配 | [按需读取](#在-kimi-code-中使用)，使用原生 `Read` 和 `Bash` 调用同一提取程序 |
| 设备依赖 | 可执行交接的独立命令需要 Node.js ≥22.19 与 PATH 上的 `pdftotext`。Antigravity CLI 原生读取使用现有 `read_file` |
| 访问范围 | 当前项目目录内的相对 `.pdf` 路径，解析后的文件仍须位于该目录内。继承现有进程权限，结果写到工具输出或 stdout |
| 受管取得 | `lounge capability show pdf-text` 查看定义，按 [管理流程](../../docs/lounge-cli.md#按需-capability) 准备、取得和释放 |

## 五种 CLI 路径

下表汇总开发期间的直接原生验证。另从固定开发归档安装，用 Toolbox 管理取得和释放，并在五个 CLI 中核对了合成 PDF 的唯一标记。归档验证使用 Pi 和 Kimi Code 的固定离线模型，以及 Codex、Claude Code 和 Antigravity 的真实模型会话。

| Harness | 受管交接 | 已观察的直接原生验证 | 负载与恢复 |
| --- | --- | --- | --- |
| Pi 1.6.0 | 新会话加载单个显式 PDF 扩展 | `magpie/codex/gpt-6.2-sol` 实际调用 `lounge_pdf_text` | 首轮 Token 为 6036、6074、6036。退出专用进程后，新普通会话回到对照工具投影 |
| Codex 0.172.0 | 通过既有 Shell 按需调用提取器 | 模型 `unknown`。独立只读会话完成提取并返回合成 PDF 的文本 | 新增工具、会话恢复和进程残留的对照为 `unknown` |
| Claude Code 2.1.332 | 通过既有 Bash 按需调用提取器 | `minimax-cn/MiniMax-M3.1-Flash[1m]` 的工具结果和最终答复均有合成 PDF 的预期文本 | 模型输入及恢复负载的对照为 `unknown` |
| Kimi Code 2.7.2 | 通过既有 `Read` 和 `Bash` 按需使用同一提取器 | 模型 `unknown`。真实 CLI 使用两种工具完成提取 | 原生回环夹具的默认与恢复工具定义相同。实际模型 Token 为 `unknown` |
| Antigravity CLI 1.5.18 | 从项目目录使用原生 `read_file` | `agy --sandbox --mode plan` 使用 `read_file` 返回合成 PDF 的唯一标记，项目文件保持原样。模型 `unknown` | 原生权限和负载的完整对照为 `unknown` |

Codex、Claude Code 和 Kimi Code 在 `projectPath` 运行取得结果中的完整 `argv`。命令已绑定一个 PDF，返回的文本位于 `facts.document.text`。Pi 从同一工作目录运行取得结果中的 `argv` 启动专用会话，再让 `lounge_pdf_text` 使用批准的相对路径。两条可执行路线都会检查文件内容、任务权限和取得回执。Antigravity 按交接中的相对路径使用原生 `read_file`，其文件权限由原生环境控制。完成原生操作后按任务身份释放交接。

开发验证记录位于 `.scratch/agent-lounge-v1/evidence/V1-06/`，包含 `native-extractor-preflight/` 与 `checkpoint-install-native.json`。Pi 和 Kimi Code 的既有证据及复验方式见下文。

## 在 Pi 中使用

普通 Coding 会话按原方式启动。需要 PDF 文本时，在项目目录中另开一个 Pi 进程，使用当前 Agent Lounge 检出的绝对路径。

```sh
command -v pdftotext
pi --no-extensions --no-mcp --tools read,lounge_pdf_text \
  --extension "$HOME/Codefield/Agent_Lounge/harnesses/pi/pdf-text.ts"
```

此命令启动专用原生 Pi 会话。`--no-extensions` 跳过自动加载的扩展，其中包括 Wardrobe 启动默认的切换入口，并保留命令行显式选择的 PDF 扩展。在 Pi 中请求使用 `lounge_pdf_text` 提取例如 `reports/sample.pdf` 的文本。若 Pi 提示审阅扩展，先核对指向的检出和源码。使用工具允许模型接收所选文档的提取结果，请按项目要求选择适合发给当前模型的文档。

该工具只接受普通文件，会拒绝绝对路径、越界路径和指向项目外的符号链接。路径检查限定该工具的输入，Pi 自身的文件工具和操作系统权限继续由现有环境管理。提取进程直接运行 Poppler，10 秒超时，输出上限 256 KiB。纯扫描件需要先准备文本层。

工作完成后退出此 Pi 进程。返回已有 Coding 会话，或在同一项目中按原方式运行 `pi`。需要延续任务时，按 [现有交接流程](../../docs/lounge-cli.md#desktop-与-handoff) 传递必要的结论与文件指针。专用会话的历史、工具输出和已消耗的 Token 均保留。

扩展仅从本次命令行加载，目录和工具正文均在常规技能发现位置之外。代码只注册一个工具，调用时启动一个短时 Poppler 子进程。此命令使用显式指定的工具集，不加载 Wardrobe 扩展，因此不应用 Wardrobe Preset 或其启动默认。普通 Pi 启动仍按原方式使用 Wardrobe 配置。

## 复用同一提取程序

终端或其他 Harness 可在同一个项目目录中按需调用权威资源。Pi 工具本身也调用该程序。各 Harness 对这条命令的授权和能力可见性由其自己的适配验证。

```sh
node "$HOME/Codefield/Agent_Lounge/capabilities/pdf-text/extract.mjs" reports/sample.pdf
```

## 原生验证记录

使用 Pi 1.6.0 和 Poppler 26.06.0。在独立临时项目生成一个真实 PDF，用相同的离线固定模型响应、任务和空历史启动三次原生 Pi。默认与恢复会话均未加载 PDF 扩展。测试检查原生工具注册表、活动列表、给模型的首轮上下文、工具开始和结束事件及会话日志。同一工具调用 ID 对应的成功事件和日志包含 PDF 提取结果。恢复会话的首轮工具与指导等同于默认会话，之前的工具输出仍留在专用会话日志中。夹具确认 Poppler 子进程结束，临时 Pi 设置和项目文件保持原样。另一次请求验证指向项目外的符号链接在启动 Poppler 前被拒绝。

| 状态 | 默认 / 恢复 | 显式新会话 |
| --- | --- | --- |
| 可用性 | 在有依赖的设备上可另开会话使用 | 实测 Pi CLI 和 Poppler 可协同 |
| 已安装 | 本地检出含提取程序和扩展，设备提供 Pi 与 Poppler | 同左 |
| 已注册 | 磁盘目录有登记，Pi 工具注册表没有 `lounge_pdf_text` | 原生工具注册表出现该工具 |
| 可见 | 首轮上下文无能力正文、描述或 schema | 首轮工具集合包含该工具描述和 schema |
| 激活 | 活动工具列表没有该工具 | 活动工具列表包含该工具 |
| 已调用 | 无该工具的执行事件 | 原生开始、结束事件和会话日志可核对 |

一次本地采样如下。大小是模型适配入口的 UTF-8 字节。工具投影对 `name`、`description`、`parameters` 做紧凑 JSON 序列化。耗时包含进程启动、任务和退出。

| 本地统计 | 默认 | 启用 | 退出后新会话 |
| --- | ---: | ---: | ---: |
| 可见技能数（夹具关闭技能发现） | 0 | 0 | 0 |
| 可见工具数 | 2 | 3 | 2 |
| 工具描述字节 | 551 | 612 | 551 |
| 工具投影字节 | 1168 | 1418 | 1168 |
| 系统指导字节 | 1988 | 1988 | 1988 |
| 提取程序启动的 Poppler 子进程 | 0 | 1 | 0 |
| 进程总耗时（毫秒，单次） | 297 | 393 | 159 |

夹具保留的 Pi 内置工具是 `read` 和 `bash`，两项单列为对照基线。其他内置模式、真实用户设置、外部请求序列化、真实 Token 与费用均未测量。夹具按工具是否可见发送固定响应，因此这些结果只证明原生注册、可见性、执行和关闭的受控路径。单次整段耗时仅供复验对照，独立的启用与切换延迟未测量。

2026-11-27 的真实模型验收使用 `magpie/codex/gpt-6.2-sol`、相同 PDF、任务和空历史。显式会话实际调用 `lounge_pdf_text` 并得到正确句子；默认和恢复会话没有该工具，模型使用原生 `read` 完成了同一简单 PDF 的读取，因此这项能力并非读取所有 PDF 的必要条件。三次首轮输入分别为 6036、6074、6036 Token，工具 Schema 投影为 718、968、718 字节，默认与恢复的系统指导和工具定义完全一致。Token 来自 Pi 原生用量事件；费用字段的 `totalFromProvider` 为 `false`，只能视为本地估算。证据见 `.scratch/agent-lounge/evidence/ticket-09/real-model-metrics.json` 及对应原生会话。

```sh
LOUNGE_TEST_PI=1 python3 -B -m unittest discover -s tests -p test_pi_pdf_capability.py -v
```

## 在 Kimi Code 中使用

按原方式启动 `kimi`。需要这项能力时，明确告诉 Kimi 要读取的能力说明、文件所在的项目根目录和项目内相对路径。例如：

> 请用 `Read` 打开 `capabilities/pdf-text/README.md`，按其中的共享命令，用 `Bash` 在 `当前项目目录` 中提取 `reports/sample.pdf` 的文本。

把示例中的路径换成当前检出和目标项目。`Bash` 的工作目录应为 PDF 所属项目的根目录，执行上面的共享命令。按 Kimi 的权限提示审阅文件读取和命令执行请求。需要新增目录时，可在获准后用 `kimi --add-dir /path/to/directory` 启动备用会话，仅授予本次需要的目录。请按项目要求选择适合发给当前模型的文档。[Kimi 内置工具](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/tools.html) · [Kimi 命令参考](https://www.kimi.com/code/docs/en/kimi-code-cli/reference/kimi-command.html)

| 支持状态 | Kimi Code CLI |
| --- | --- |
| 原生支持 | `Read` 按显式路径读取说明，`Bash` 用项目根目录作为工作目录运行提取程序。二者属于默认内置工具基线 |
| 适配支持 | `agent-lounge/pdf-text` 在客厅磁盘目录登记。说明位于技能发现目录之外，默认会话没有其摘要或工具 schema，用户显式引用后只将读到的说明和提取结果加入当前上下文 |
| 新会话替代 | 若要恢复精简上下文，退出后直接运行 `kimi` 开新会话。原会话保留说明、输出和使用记录 |
| 不支持 | 此适配通过现有工具按需读取，不提供 PDF 专用工具注册、运行时开关或在当前会话内清除此项历史的能力 |
| 待验证 | 桌面与真实 Token；Kimi 的其他动态工具机制不属于此适配 |

日常路径只运行前台命令。适配没有安装插件、注册钩子或更改全局设置的步骤。

### Kimi 原生验证记录

在 Agent Lounge 检出中用 Kimi Code CLI 2.7.2 启动三个独立的无历史会话，工作目录和目标 PDF 相同。临时目标目录只含合成 PDF，三次均为其提供同一个会话级目录范围。明确引用的会话由原生 `Read` 和 `Bash` 完成任务，Kimi 的 JSON 事件和模型端收到的工具结果可核对。干净会话的系统指导和工具定义与默认会话相同。三次会话各自保存历史，显式会话结束后 Poppler 进程已退出，PDF 字节和目录内容未改变。

使用本地回环固定响应模型，无账户或外部模型调用。复验命令从 Agent Lounge 根目录运行，必要时可用 `LOUNGE_KIMI_BIN` 选用已安装的 Kimi 版本。

一次集成工作区采样中，三个会话的系统指导均含 17 个技能摘要，模型请求的工具清单均有 26 项，工具定义紧凑 JSON 为 78,613 字节。默认与干净会话的首个回环请求体各为 124,926 字节。显式会话的三个请求分别为 125,129、134,328、134,788 字节，包含用户请求、工具调用和新增结果。这些是回环请求体字节，未测量真实服务商 Token 或费用。数字随本机加载的配置变化。

2026-11-27 的真实 Kimi 2.7.2 会话通过原生 `Read` 读取本说明，再在只授权的合成 PDF 目录用 `Bash` 调用同一提取程序，返回 `Lounge real PDF 93c8.`。会话结束后无 Poppler 或提取进程，客厅外 `kimi doctor` 仍通过。原生 stream-json 未提供模型身份或 Token，二者保持未知。证据见 `.scratch/agent-lounge/evidence/ticket-10-real-kimi.jsonl`。

```sh
LOUNGE_TEST_KIMI=1 python3 -B -m unittest discover -s tests -p test_kimi_pdf_capability.py -v
```
