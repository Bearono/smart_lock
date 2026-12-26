# 工程工具

从仓库根目录执行以下命令。开发依赖见[开发指南](../docs/development.md)，现场启停、证书、模型和备份见[部署指南](../deploy/README.md)。

| 任务 | 命令 | 检查范围 |
| --- | --- | --- |
| 仓库检查 | `python manage.py check` | 目录、应用依赖边界、文档链接和产物隔离 |
| Compose 检查 | `python manage.py check-compose` | 解析 9 种配置组合，核对项目名、卷、构建路径和挂载 |
| Docker 验收 | `python manage.py verify-docker` | 独立构建四个镜像，用随机回环端口和临时数据验证 HTTPS、设备与模拟锁，见[工程对标](../docs/design/industrial-readiness.md) |
| 整体验收 | `python manage.py verify-release --help` | [构建与离线复核](../docs/operations.md#完整软件候选包)，涵盖依赖清单、浏览器、Android、容器与压测 |
| 软件验收 | `python manage.py verify` | 静态检查、协议包、后端测试、运维演练和 Web 构建 |
| 单机运维 | `python manage.py verify-operations` | 临时库混合负载、媒体留存和备份恢复，见[验收细节](../docs/operations.md) |
| 生成源码包 | `python manage.py package releases/smartlock.zip` | 校验验收记录与当前源码，打包后逐项复核文件 |

生成源码包前先执行软件验收。默认验收目录是 `releases/verification`，自定义目录需同时传给 `verify --output` 和 `package --verification`。归档路径必须是尚未使用的文件名。

## 专项检查

- [依赖审计](audit_dependencies.py)向 OSV 查询锁定的 Python 包版本。[协议包校验](verify_protocol_package.py)检查独立 wheel 的内容与可导入性。
- [设备镜像检查](device_smoke.py)在构建的设备容器内运行。[模拟锁验证](verify_lock_sim.py)会驱动模拟锁，限用独立的新测试卷。
- [HTTPS 联调](test_tls_stack.py)使用临时 Compose 项目验证网关和浏览器会话。
- [课程实验](lab/)集中存放离线实验和基准脚本，与设备的运行代码分开。
