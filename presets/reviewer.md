# Reviewer 独立审查

用户明确要求独立审查，或当前工作流明确授权时，主智能体可启动一个独立 Pi CLI 会话。下面的命令显式选择 [Reviewer Preset](reviewer.json)。它采用 `independent-session-fallback` 模式。Pi Wardrobe 仍管理 Preset 的原生修订、默认值和恢复。

在 Agent Lounge 检出中运行以下命令，将路径、起始提交、模型和审查目标替换为本次任务的实际值。`--authorized` 记录主智能体已经获得的授权。

```bash
python3 tools/reviewer.py --authorized \
  --repo /path/to/project-worktree --base HEAD \
  --file src/config.py --file tests/test_config.py \
  --guidance AGENTS.md \
  --goal 'Review the configuration change for regressions and missing coverage.' \
  --model openai/gpt-5.4-mini
```

- `--base` 解析为固定的 Git 提交。`--file` 选择参与比较的工作树文件，可重复。`--guidance` 选择必要的项目指导，也可重复。路径相对于指定工作树，接受最多 32 个文件，合计最多 256 KiB 的 UTF-8 源内容。链接、Git 元数据和目录不会进入范围。本路径使用 Unix 文件接口，已在 macOS 的 Pi CLI 验证。
- Pi 从临时目录启动，收到限定文件清单、变更和审查目标。启动禁用配置发现、MCP 和已有会话。Pi 核对模型和已激活工具后，才向所选模型交付审查输入。当前 Preset 未指定固定模型，所以调用者需传入完整的 `provider/model`。Pi 至少需要达到 Preset 中的版本要求。认证仅转入所选提供商的 API key 变量及已知别名，不读取 Pi 用户配置中的登录凭据。OpenAI 兼容代理可同时传入 `OPENAI_BASE_URL`。
- 代理还需要非秘密的端点、请求头或模型声明时，用 `--provider-config /path/to/models.json` 显式提供 Pi `models.json` 内容。文件必须包含所选 provider；它只会写入本次临时隔离目录。凭据仍通过环境变量或该文件中的环境插值提供，不要把真实秘密写进分享文件或命令行。
- `read`、`grep`、`find`、`ls` 仅能访问临时目录中的范围副本。写入、Shell 和委派工具未激活。需要后续修复时，由主智能体另行获取授权，并为并行写入分配独立 worktree。
- JSON 输出包含按优先级排序的问题、起始提交、选中模型、实际工具以及各次工具调用结果。问题保留代码文件、版本侧、行号、原文证据和影响。启动器核对证据是否出现在对应行。主智能体汇总时保留 `checksNotRun` 和 `uncertainties`。

## 验证

```bash
LOUNGE_TEST_PI=1 python3 -m unittest discover -s tests -p 'test_reviewer.py' -v
```

离线受控模型通过 Pi 原生工具读取和搜索 `tools/check-home.py` 的临时工作树副本，对人为加入的配置校验回归给出 P2 和对应行证据。验证同时覆盖越界读取、未选文件、写入请求、缺少显式授权、链接路径和模糊模型匹配。独立会话是本次验证的范围。真实提供商的审查质量、原生子智能体隔离和 Wardrobe 修订恢复由各自的路径验证。
