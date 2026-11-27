# 安装 Agent Lounge

在 macOS 使用 Python 3.11 或更新版本。从发行物随附的 SHA-256 摘要验证归档，再从解压的目录调用 `bin/lounge`。以下命令把发行物解压到新的目录。

```sh
shasum -a 256 -c agent-lounge.tar.gz.sha256
mkdir agent-lounge-bundle
tar -xzf agent-lounge.tar.gz -C agent-lounge-bundle
./agent-lounge-bundle/bin/lounge --home "$HOME/agent-lounge" install \
  --from ./agent-lounge-bundle --bin-dir "$HOME/.local/bin" --dry-run
```

核对预检结果后去掉 `--dry-run` 保存 Change Plan。检查文件所有权、依赖、新旧摘要和回退步骤，然后用同一条命令加 `--apply <完整计划摘要>` 应用。运行 `"$HOME/.local/bin/lounge" doctor` 检查结果。要用短命令，请选择已经在 PATH 上的目录，或自行配置 PATH。

接入已有 Home 时把 `--home` 指向原目录。安装只补缺失的通用模板，已有的指导、知识、项目和 Preset 继续由 Home 拥有。可以直接编辑采用后的模板。

开发者可用 `python3 tools/build-product.py --ref COMMIT --version VERSION --output BUNDLE --archive agent-lounge.tar.gz` 从固定提交生成允许列表发行物。构建器输出 Product Manifest 的 SHA-256，归档文件另配同名 `.sha256` 校验文件。发行时应通过可信渠道传递归档校验值。新增 Capability、参考 Preset 或适配资源时，将可再分发的具体路径加入 `tools/build-product.py` 的 `EXPLICIT_FILES`，同时更新第三方声明。

更多命令和结果字段见 [管理 CLI](lounge-cli.md)。第三方来源见 [第三方声明](third-party.md)。

## 选择 Harness

把 `--harness pi`、`--harness codex`、`--harness claude`、`--harness kimi` 或 `--harness antigravity` 加到预检、计划和应用命令中。可重复指定不同 Harness，也可在基础安装后重新审阅计划来增加入口。可用的 CLI 会生成一个 `lounge-<harness>`，在选择的 Home 中调用计划里列出的原生可执行文件。选择 Claude Code 时，新 Home 会获得引用 `AGENTS.md` 的 `CLAUDE.md` 模板，已有文件由用户保留。原生许可、项目信任、认证、模型和会话由各 Harness 管理。

预检只在 PATH 中查找所选 CLI。缺失的 CLI 单独显示为 `missing`，其余安装可继续。安装过程不会启动 Harness、安装依赖、执行归档内的脚本或编辑 shell 启动文件。启动入口后仍由原生 Harness 按其已有设置运行。启动器安装及完整性验证属于本机机械证据，模型、授权、能力激活与 Desktop 支持需另行验证。

## 排查安装

- `lounge status --json` 显示回执、版本、清单摘要、Home、入口和已选适配状态。应用后的文件摘要由操作日志逐项记录，适配器或回执被替换前的内容保存在私有 Local State。
- `lounge doctor` 检查入口和 Product 文件，报告内容漂移或中断操作。查看 `dependency-missing` 项时，先确认对应 CLI 仍安装在回执记录的位置。如果路径改变，使用固定发行物和 `--harness` 生成新计划。
- 若目标路径被修改、存在同名启动器或经过符号链接，安装报告冲突。先核对报告中的目标和所有者，再从安全路径生成新计划。
- 中断后使用安装目录的 `bin/lounge --home HOME repair --operation DIGEST` 查看状态。显示可续作时，在相同命令中加 `--apply DIGEST`。要回退已写且仍匹配的内容，使用 `--rollback --apply DIGEST`。
- 若预检报告归档多了文件或内容、文件模式、摘要有变，重新验证归档，再解压到空目录。
