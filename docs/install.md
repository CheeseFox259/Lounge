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

首次使用见 [快速上手](quickstart.md)。更多命令和结果字段见 [管理 CLI](lounge-cli.md)。运行目标与原生权限边界见 [支持矩阵](support-matrix.md)。第三方来源见 [第三方声明](third-party.md)。

## macOS 任务运行时

包含 `macosRuntime` 的 Product 随包交付 Node、Pi SDK、Codemode 和 Cuckoo。安装完成后，运行 `lounge task connect` 在终端打开已有任务，或运行 `lounge task desktop` 启动桌面 Cuckoo。若守护进程已经以终端模式运行，先执行 `lounge task stop`，再启动桌面。Codex 派遣使用本机的 Codex CLI 和原生认证。

构建完整发行物需要 Xcode 工具链、npm 和包含固定 Char 提交的源码库。从 [Node.js 发布目录](https://nodejs.org/dist/v22.19.0/) 取得 `node-v22.19.0.tar.xz`，校验下列摘要后再解包构建。

```sh
printf '%s\n' '0272acfce50ce9ad060288321b1092719a7f19966f81419835410c59c09daa46  node-v22.19.0.tar.xz' | shasum -a 256 -c
tar -xf node-v22.19.0.tar.xz
(cd node-v22.19.0 && ./configure --shared --without-npm --without-corepack &&
  make -j8 LDFLAGS=-Wl,-headerpad_max_install_names)
python3 tools/build-product.py --ref COMMIT --version VERSION --output BUNDLE \
  --archive agent-lounge.tar.gz --macos --char /path/to/char \
  --node-source ./node-v22.19.0 --node-archive ./node-v22.19.0.tar.xz
```

构建器复核 Node 归档摘要，并逐文件比对解包源码。使用本机从这份源码构建的 `out/Release`，构建器会核对二进制版本、架构和链接。构建器默认使用 ad hoc 签名。持有合适的证书时，可用 `--signing-identity IDENTITY` 签名。Product Manifest 记录架构、签名类型、运行时来源与文件摘要。发行物归档校验值由分发者经可信渠道提供。

## 选择 Harness

把 `--harness pi`、`--harness codex`、`--harness claude`、`--harness kimi` 或 `--harness antigravity` 加到预检、计划和应用命令中。可重复指定不同 Harness，也可在基础安装后重新审阅计划来增加入口。可用的 CLI 会生成一个 `lounge-<harness>`，在选择的 Home 中调用计划里列出的原生可执行文件。选择 Claude Code 时，新 Home 会获得引用 `AGENTS.md` 的 `CLAUDE.md` 模板，已有文件由用户保留。原生许可、项目信任、认证、模型和会话由各 Harness 管理。

预检只在 PATH 中查找所选 CLI。缺失的 CLI 单独显示为 `missing`，其余安装可继续。安装过程不会启动 Harness、安装依赖、执行归档内的脚本或编辑 shell 启动文件。启动入口后仍由原生 Harness 按其已有设置运行。启动器安装及完整性验证属于本机机械证据，模型、授权、能力激活与 Desktop 支持需另行验证。

## 升级与卸载

使用新归档的 `bin/lounge` 预检升级。该入口也能升级尚未提供 `upgrade` 命令的历史安装。

```sh
./agent-lounge-new/bin/lounge upgrade --from ./agent-lounge-new --dry-run
./agent-lounge-new/bin/lounge upgrade --from ./agent-lounge-new
./agent-lounge-new/bin/lounge upgrade --from ./agent-lounge-new --apply PLAN_DIGEST
lounge doctor
```

核对计划中的新旧清单摘要和启动入口。升级预检会对照现有回执、旧清单及文件摘要，发现用户修改时给出冲突路径。应用先验证并写入固定的新 Product，再切换启动器并保存新回执。原 Product 和前次回执保留用于恢复。已选 Harness 的入口继续指向原来的可执行文件。Home 中已有或删除的模板按其当前状态保留。

运行 `lounge uninstall --dry-run` 预检卸载。使用 `lounge uninstall` 生成计划，再执行 `lounge uninstall --apply PLAN_DIGEST`。`preservedEntries` 列出用户修改的入口。卸载清理仍与回执一致的启动器和活动安装回执，保留版本化 Product、Home、Local State 和 Native State。再安装时从固定归档指定原有 `--home` 和所需的 `--harness`。若同名用户入口仍在目标目录，先处理该冲突或选择其他安装目录。要复查已完成的卸载，使用归档内的 `bin/lounge --home HOME`。

## 排查安装

- `lounge status --json` 显示回执、版本、清单摘要、Home、入口和已选适配状态。应用后的文件摘要由操作日志逐项记录，适配器或回执被替换前的内容保存在私有 Local State。
- `lounge doctor` 检查入口和 Product 文件，报告内容漂移或中断操作。查看 `dependency-missing` 项时，先确认对应 CLI 仍安装在回执记录的位置。如果路径改变，使用固定发行物和 `--harness` 生成新计划。
- 若目标路径被修改、存在同名启动器或经过符号链接，安装报告冲突。先核对报告中的目标和所有者，再从安全路径生成新计划。
- 中断后，使用发起操作的归档内 `bin/lounge --home HOME repair --operation DIGEST` 查看状态。升级中断时使用新版本的归档入口，旧版本的已安装入口可能无法读取新写入的日志。显示可续作时，在相同命令中加 `--apply DIGEST`。升级或卸载要回退时，先加 `--rollback` 生成恢复计划，再用 `--rollback --apply RECOVERY_DIGEST` 应用。安装回退使用原操作摘要 `--rollback --apply DIGEST`。诊断会列出已经变化的路径，恢复保留该处的用户内容。
- 若预检报告归档多了文件或内容、文件模式、摘要有变，重新验证归档，再解压到空目录。
