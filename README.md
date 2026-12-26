# 门序 · SmartLock

[![CI](https://github.com/Bearono/smart_lock/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Bearono/smart_lock/actions/workflows/verify.yml)

门序是一套支持树莓派人脸识别的门禁系统。住户走到门前，设备完成人脸识别和活体检测，后台核对登记状态与通行权限。授权通过后，ARM64 模拟门锁解锁，约五秒后自动复锁。

[部署](deploy/README.md) · [架构](docs/architecture.md) · [开发](docs/development.md) · [API 参考](docs/reference/api.md) · [运行与恢复](docs/operations.md) · [工程对标](docs/design/industrial-readiness.md) · [文档目录](docs/README.md)

## 快速体验

按[开发指南](docs/development.md#环境)准备 Python 3.12 和 Node.js 24，在仓库根目录运行以下命令。演练使用临时数据库和带标识的测试画面，无需 Docker、树莓派或手机。

```sh
python manage.py web-build
python manage.py rehearse
```

1. **登录**　打开终端显示的本机地址，使用临时管理员账号登录。在终端输入 `code` 获取动态验证码。
2. **授权**　在「住户与权限」给 `demo_resident` 授予「演练正门」权限，从「设备」打开「门口实况」。
3. **模拟入镜**　在终端输入 `enter`，观察通行事件和锁舌反馈。同一次入镜只触发一次认证。
4. **验证撤权**　输入 `leave`，等待设备待命。撤权后再输入 `enter`，核对拒绝记录。用 `quit` 清理临时数据。

## 接入设备

| 运行环境 | 职责 | 安装与配置 |
| --- | --- | --- |
| 电脑 | Web 管理后台、API、数据库、HTTPS 入口与模拟锁 | [启动电脑服务](deploy/README.md#电脑服务) |
| 树莓派 | 采集画面、识别住户、检测活体并上报执行结果 | [CSI 相机](deploy/README.md#树莓派-csi-服务) · [USB 设备](deploy/README.md#设备容器) |
| Android 8.0+ | 查看记录、申请人脸登记、管理住户与访客 | [客户端指南](apps/android/README.md) |

**[下载 Android 1.1.0 联调包](https://github.com/Bearono/smart_lock/releases/download/v1.1.0/SmartLock-1.1.0.apk)** · [发布说明与校验文件](https://github.com/Bearono/smart_lock/releases/tag/v1.1.0)

已发布的 1.1.0 联调包保留原显示名，使用随包提供的 CA 证书，默认连接 `https://localhost:8443`。当前源码版本为 1.2.0。使用 USB 转发时，保持手机连接并在电脑执行 `adb reverse tcp:8443 tcp:8443`。其他部署请按客户端指南核对服务地址和证书。

## 日常运行

先按[部署指南](deploy/README.md)完成密钥、证书和账户初始化。以下命令依次用于启动、查看状态和停止电脑服务与模拟锁。

```sh
python manage.py stack up
python manage.py stack status
python manage.py stack stop
```

升级前先[备份数据](deploy/README.md#升级备份与恢复)，再执行 `python manage.py stack up --build`。根目录的 [compose.yaml](compose.yaml) 提供基础服务。HTTPS、USB 设备和模拟锁的配置见 [Compose 组合说明](deploy/compose/README.md)。

## 仓库导航

| 目录 | 内容 |
| --- | --- |
| [apps/](apps/) | [API](apps/api/README.md) · [Web](apps/web/README.md) · [Android](apps/android/README.md) · [门口设备](apps/device/README.md) · [模拟门锁](apps/lock_sim/README.md) |
| [packages/](packages/) | [后台与设备共享的通信协议](packages/smartlock_protocol/README.md) |
| [deploy/](deploy/README.md) | [Compose](deploy/compose/README.md) · [镜像构建](deploy/docker/) · [Nginx](deploy/nginx/) · 现场部署与备份 |
| [tools/](tools/README.md) | 仓库检查、依赖审计、软件验收、源码打包与课程实验 |
| [docs/](docs/README.md) | 架构设计、接口契约、开发指南与验收说明 |

[workspace.toml](workspace.toml) 声明组件入口和依赖文件。[manage.py](manage.py) 提供统一命令，运行 `python manage.py --help` 查看列表。

## 验证

```sh
python manage.py check
python manage.py verify --output releases/verification
# 安装 Web 指南中的 Playwright 浏览器后执行
python manage.py verify-browser
```

软件验收包含隔离的并发、媒体留存和恢复演练。加长测试用 `python manage.py verify-operations --workers 8 --seconds 310`，详见[运行与恢复手册](docs/operations.md)。

安装 Docker 后可运行 `python manage.py verify-docker --verification releases/verification`。该命令使用新建的测试证书和数据卷，核对四个镜像、HTTPS 会话、报警处理和 ARM64 模拟锁。首次构建会编译 dlib。详见[隔离验收与现场核验](docs/design/industrial-readiness.md)。

准备好 Docker 和 Android 工具链后，可用 [`verify-release` 完成整套软件验收](docs/operations.md#完整软件候选包)。在临时源码副本中检查依赖、浏览器、调试 APK、两种容器部署和长时压测，全部通过后输出可离线复核的候选包。

CI 还检查 Compose 配置、浏览器交互、Android 构建、容器部署和两种架构的设备镜像。模拟门锁结果标记为 `SIMULATED`。实机验证范围见[验收说明](docs/acceptance.md)。

[贡献约定](.github/CONTRIBUTING.md) · [安全问题反馈](.github/SECURITY.md) · [版本发布](https://github.com/Bearono/smart_lock/releases)
