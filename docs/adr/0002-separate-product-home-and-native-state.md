# 分离 Product、Home、Local State 与 Native State

Status: accepted

Agent Lounge 的开发仓库同时承载产品实现和作者的个人客厅，但可分发产品与运行时所有权不能因此混为一体。v1.0 采用四类边界：Product 由版本化发行物拥有；Home 由用户拥有并跨升级保留；Local State 只服务单台设备的安装、恢复和绑定；Native State 继续由各 Harness 拥有。产品通过允许列表的 Product Manifest 生成发行物，通过 Install Receipt 判断实际安装所有权和用户修改，而不是把整个 Home 当作可覆盖的安装包。

这一决策避免两种相反风险：把个人知识、项目索引、凭据或会话带入发行物，以及把用户正常编辑误判为产品损坏或在升级、卸载时删除。它不强制拆分源码仓库，也不要求各 Harness 采用相同存储布局；具体路径和迁移规则属于 v1.0 技术设计。

## Consequences

- 用户模板一经接收入 Home 即归用户所有，后续产品升级不覆盖同名内容。
- 产品拥有文件是否可更新或移除，必须同时考虑旧清单、安装回执和当前内容摘要。
- Change Plan 和恢复记录属于 Local State；认证、模型和原生会话不能被迁移为产品数据。
- 既有 ADR-0001 的六种 Customization 范围不变，资源所有权与产品安装所有权是互补维度。
