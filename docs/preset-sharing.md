# 分享 Preset

分享文件保存稳定的 Preset 身份、定义及其 SHA-256、设备需求声明和所选公共资源。Minimal Coding 和 Reviewer 可以直接导出。需要自定义时，先复制成可编辑的草稿。

```bash
python3 tools/preset_share.py export presets/reviewer.json reviewer.share.json
python3 tools/preset_share.py preview reviewer.share.json --harness pi
python3 tools/preset_share.py import reviewer.share.json received-reviewer \
  --harness pi --reviewed '<preview 返回的 reviewDigest>'
```

`export` 创建本地 JSON 文件。`preview` 展示定义、公共资源的添加项和依赖、声明的精确来源、安装脚本原文和目标 Harness 的兼容状态。`import` 用当前预览校验 `reviewDigest`，然后在用户指定的新目录中写入可编辑的 `profile.json` 和保留来源的 `bundle.json`。回执携带相同的兼容性分类，并将真实目标 Harness 验证明确记录为 `PENDING`，导入不会生成虚构的验证通过记录。更改分享文件、目标 Harness 或已报告的设备绑定状态后，需要重新预览。导入结果保持未激活，公共资源及安装脚本正文留在 JSON 中。执行任何安装脚本需另外授权。

兼容状态分别显示已适配、降级、缺失和待验证的项目。Pi 有内置 Capability 映射，原生运行时、实际权限和已安装修订仍需验证。携带的 Customization 可审阅和保留，当前 Pi 适配会将其原生激活列为缺失。Codex、Kimi、Claude Code 和 Antigravity 可以审阅和保留可移植定义，预览会列出缺失的原生适配。

## 公共资源清单

需要携带公共资源时，把清单中选定的资源 ID 放入定义的 `customizations`，使用 `--catalog catalog.json` 导出。清单旁的 `public/` 目录保存站在接收方视角仍可公开的文件。每项声明资源 ID、类型、依赖、干净的 HTTPS Git 仓库地址、完整提交 ID、仓库相对路径和源文件 SHA-256。

```json
{
  "schemaVersion": 1,
  "resources": [
    {
      "id": "review-guide",
      "kind": "document",
      "origin": {
        "repository": "https://example.org/public/review-guide",
        "revision": "1111111111111111111111111111111111111111",
        "path": "public/review.md"
      },
      "sha256": "2222222222222222222222222222222222222222222222222222222222222222",
      "dependencies": []
    }
  ]
}
```

清单只接受 UTF-8 Markdown 文档和标为 `install-script` 的 UTF-8 `.sh` 文件。导出读取选中的条目和依赖，最多 16 个条目，每个文件最多 64 KiB，整个分享文件最多 1 MiB。导入和导出都会检查资源哈希、未知字段、重复身份、越界路径、含有敏感内容的文本和指向私有资源的文件名。读取跳过符号链接及硬链接。认证、首次接入备份、会话和设备存储在清单之外。源地址和提交 ID 由清单作者声明，SHA-256 校验附带的实际文件内容。收件人需要自行核对来源及可公开性。

## 接收设备上的 Pi 绑定

设备需求声明包含 `id`、`purpose`、`required`。Pi 适配支持 `kind: "command"`，把需求作为原生 Wardrobe 声明写入包。通用需求在预览中标为原生适配缺失或降级，必需的通用需求会阻止生成 Pi 包。导入的定义仍可编辑。

1. 对收到的 `profile.json` 运行 `python3 tools/presets.py review received-reviewer/profile.json`，然后按审阅后的 `digest` 执行 `prepare-pi`。存在可选绑定时，需要 `--allow-degraded` 接受其可能缺失。如果预览列出缺失的 Customization，保留原分享文件；确认可以省略这些项后，可从定义另建草稿并重新审阅。脚本执行仍需另行授权。
2. 在 Pi 中审阅 `/wardrobe import` 返回的安装计划。对安装后的 Preset 使用 `/wardrobe bind <预设选择器> <需求 ID> <本机可执行文件路径>` 绑定。Pi 的 `/wardrobe rename` 在本机保存显示别名，Preset 身份仍来自原始定义。
3. 如需在 Lounge 预览里核对已填写的绑定，给 `preview` 加 `--wardrobe-bindings <Pi Agent 目录>/wardrobe/bindings.json`。文件需为当前用户所有的私有常规文件。输出只显示需求 ID 和状态，路径及别名留在 Wardrobe。
4. 只有原生 Wardrobe 启动才能确认实际绑定。它会在每次启动前检查所需的本机可执行文件，缺失时阻止启动。验证时使用隔离的 HOME、Pi Agent 目录和最低权限测试环境，认证由接收方在原生 Harness 管理。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_preset_share.py' -v
```
