# 工程文档

第一次体验项目，可按仓库首页的[快速体验](../README.md#快速体验)在一台电脑上完成住户通行和撤权演示。接入树莓派摄像头、手机或独立模拟门锁时，先完成电脑服务部署。[仓库首页](../README.md) · [部署与维护](../deploy/README.md)

| 文档                                         | 内容                                   |
| -------------------------------------------- | -------------------------------------- |
| [部署与维护](../deploy/README.md)            | 服务拓扑、初始化、设备接入、升级和回滚 |
| [Compose 配置](../deploy/compose/README.md) | 服务组合、覆盖文件顺序和旧路径迁移 |
| [运行与恢复](operations.md) | 值班监控、留存筛查、混合并发与备份复验 |
| [工程工具](../tools/README.md) | 检查命令、专项验收和打包入口 |
| [Android 客户端](../apps/android/README.md)  | APK 下载、连接方式、证书和构建         |
| [系统架构](architecture.md)                  | 组件边界、领域关系、认证和命令状态     |
| [开发指南](development.md)                   | 环境、编码约定、测试入口和发布流程     |
| [API 参考](reference/api.md)                 | HTTP 契约、认证、字段和错误语义        |
| [设备运行契约](reference/device-protocol.md) | 执行器、幂等、反馈和故障恢复           |
| [安全基线](security.md)                      | 会话、协议、静态数据保护和密钥生命周期 |
| [验证与支持范围](acceptance.md)              | 软件验收、实机记录与现场复验项目       |
| [工程对标](design/industrial-readiness.md) | 参考项目、异常复核、隔离验收和现场证据 |
| [视觉系统](design/visual-system.md)          | 布局、材质、交互和无障碍               |

组件内部入口见各组件 README。版本变更与安装包见 [GitHub Releases](https://github.com/Bearono/smart_lock/releases)，贡献流程见 [CONTRIBUTING](../.github/CONTRIBUTING.md)。
