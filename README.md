# 安居 · SmartLock

[![CI](https://github.com/Bearono/smart_lock/actions/workflows/verify.yml/badge.svg?branch=main)](https://github.com/Bearono/smart_lock/actions/workflows/verify.yml)

住户走到门前，树莓派自动识别人脸并检查活体。后台核对住户的人脸登记和该门的通行权限，通过后由独立的 ARM64 模拟门锁开锁，约五秒后复锁。整个通行过程无需打开网页或手机 App。

**[下载 Android 1.1.0 APK](https://github.com/Bearono/smart_lock/releases/download/v1.1.0/SmartLock-1.1.0.apk)** · [1.1.0 发布说明与校验文件](https://github.com/Bearono/smart_lock/releases/tag/v1.1.0) · [部署指南](deploy/README.md) · [文档目录](docs/README.md)

## 功能

- **门口通行**。同一次入镜只发起一次认证。住户离开画面后，设备重新待命。
- **住户端**。住户凭密码登录，查看自己的通行资格与记录，申请登记或更新人脸。
- **管理后台**。管理员凭密码和动态验证码登录，审批住户、办理人脸登记、授予或撤销通行权并管理访客凭证。
- **演示面板**。管理员在同一屏查看最新门前画面、通行事件和锁舌反馈。预览帧只在内存中流转。

## 电脑彩排

按[开发指南](docs/development.md)安装依赖，在仓库根目录执行以下命令。彩排使用临时数据库、软件设备和带标识的测试画面，无需手机、树莓派或 Docker。

```sh
python manage.py web-build
python manage.py rehearse
```

1. 打开终端给出的本机地址，用终端显示的临时管理员账号登录。在彩排终端输入 `code`，将验证码填入浏览器。
2. 在「住户与权限」给 `demo_resident` 授予「演练正门」权限，再从「设备」打开「门口实况」。
3. 在终端输入 `enter` 模拟住户入镜。页面会显示本次通行结果，锁舌解锁并在约五秒后复位。
4. 输入 `leave`，等设备重新待命。撤销该住户的门权限，再输入 `enter`，核对拒绝记录和锁舌状态。输入 `quit` 结束并清理临时数据。

## 安装客户端

APK 支持 Android 8.0 及以上。上方下载的是 1.1.0 联调包，默认连接 `https://localhost:8443`，并附带该部署的 CA 公钥证书。当前源码的分发版本为 1.2.0。安装、从源码构建和更换部署证书见 [Android 指南](apps/android/README.md)。

**APK 需要连接已部署的后台服务。** 参考部署采用以下分工：

| 运行环境     | 服务                                          |
| ------------ | --------------------------------------------- |
| 电脑         | API、Web、HTTPS 入口、数据库和 ARM64 模拟门锁 |
| 树莓派       | CSI 采集、人脸与活体检测、设备心跳和命令执行  |
| Android 手机 | 客户端，通过 USB 端口转发访问电脑服务         |

USB 模式需要保持手机连接，并在电脑执行 `adb reverse tcp:8443 tcp:8443`。局域网或远程访问需要部署可达的 HTTPS 入口，并使用与该部署证书匹配的客户端。参考部署仅监听电脑回环地址。

## 启动电脑上的演示服务

准备 Python 3.12 和支持 `--wait` 的 Docker Compose。Windows 使用 Docker Desktop 的 Linux 容器，x86 电脑需要支持运行 ARM64 镜像。按[开发指南](docs/development.md)安装 Python 依赖。全新部署在仓库根目录执行以下命令：

```sh
python deploy/init_secrets.py
python deploy/init_local_tls.py --host lock-sim
python deploy/simulated_lock.py init
python manage.py stack up --build
docker compose exec backend flask --app run create-admin --username operator
```

浏览器访问 [https://localhost:8443](https://localhost:8443)。管理员密码由命令行交互设置，首次登录登记身份验证器。电脑上常驻三个容器：API、提供网页与 HTTPS 的 Web 服务、独立的 ARM64 模拟门锁。数据库初始化任务完成后退出。

已有部署平时运行 `python manage.py stack up`，查看状态用 `python manage.py stack status`，结束演示用 `python manage.py stack stop`。升级前先备份，再用 `python manage.py stack up --build`。完整演示还需按[部署指南](deploy/README.md)配置设备身份、树莓派、模型、模板和 SSH 转发。[模拟门锁面板](apps/lock_sim/README.md)可单独打开。

## 仓库结构

| 路径                                                                 | 职责                                        |
| -------------------------------------------------------------------- | ------------------------------------------- |
| [apps/api](apps/api/README.md)                                       | Flask API、认证、授权、私有媒体、指令与审计 |
| [apps/web](apps/web/README.md)                                       | Vue 界面、业务状态与响应式交互              |
| [apps/android](apps/android/README.md)                               | Android 客户端、HTTPS 来源策略和 APK 构建   |
| [apps/device](apps/device/README.md)                                 | 树莓派相机、识别、心跳与执行器适配          |
| [apps/lock_sim](apps/lock_sim/README.md)                             | ARM64 模拟执行服务                          |
| [packages/smartlock_protocol](packages/smartlock_protocol/README.md) | 双端共享协议与密码实现                      |
| [deploy](deploy/README.md)                                           | 镜像、配置、维护、备份和发布工具            |
| [docs](docs/README.md)                                               | 架构、开发、接口、安全与验证说明            |

`workspace.toml` 声明组件与依赖入口，`manage.py` 提供统一检查和构建命令。

## 验证与维护

```sh
python manage.py check
python manage.py verify --output releases/verification
```

CI 覆盖仓库约束、API、Web、Android、容器和 amd64/arm64 设备镜像。真实设备验证与自动化检查的范围见[验证说明](docs/acceptance.md)。当前执行端为模拟门锁，所有执行结果保留 `SIMULATED` 标识。

APK 与校验文件通过 GitHub Releases 分发；源码、依赖锁定和工程文档由 Git 管理。运行密钥、数据库、个人照片和人脸模板不进入源码或安装包。

[贡献约定](CONTRIBUTING.md) · [安全问题反馈](SECURITY.md)
