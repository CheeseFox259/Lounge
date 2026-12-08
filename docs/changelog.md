# 变更日志

## 1.0.0 候选

- 提供可校验的固定安装包和统一的 `lounge` 管理入口。安装、升级、卸载和中断恢复使用带文件所有权与精确摘要的计划。
- 提供 `lounge` 统一终端工作区（裸 `lounge` 直接进入），支持引导初始化、项目管理、任务对话、斜杠命令（含 `/help`、`/status`、`/compact`、`/fork` 等）、后台派遣、统一精确审批与只读模式。
- 将项目导航、共享知识、设备授权、任务范围和角色分开管理。Door 在已批准的目录中交给原生 Harness 执行，并提供环境回执和显式交接。
- 增加多资源 Workbench，支持三方审阅、兼容组验证、非活动安装、精确修复和回退。
- 提供 Daily Coding、Minimal Coding、Reviewer、Frontend、Backend、Project Manager 和 Researcher 参考定义，以及自定义 Preset 的修订、恢复和非活动分享。
- Door 启动前要求匹配任务的已批准 Preset 环境。使用 `--non-interactive` 时必须传入任务提示，原生子进程直接收到标准输入 EOF。
- 支持任务级取得与释放 PDF、DOCX、XLSX 及自定义 Capability。
- 增加 [快速上手](quickstart.md)、[支持矩阵](support-matrix.md)、[管理 CLI](lounge-cli.md)、[安装与恢复](install.md) 和 [第三方声明](third-party.md)。候选的正式发布结论以相同归档摘要对应的验收记录为准。
