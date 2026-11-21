# 部署与维护

参考部署由电脑上的 API、网页、HTTPS 和 ARM64 模拟锁，以及树莓派上的 CSI 摄像头服务组成。首次部署先阅读[开发环境](../docs/development.md)；支持范围见[验证说明](../docs/acceptance.md)。所有命令从仓库根目录执行。

## 电脑服务

全新部署先准备应用密钥、本地 HTTPS 证书及模拟器独立密钥，再构建并启动服务。Windows 上先启动 Docker Desktop，x86 电脑需支持运行 ARM64 镜像。

```sh
python deploy/init_secrets.py
python deploy/init_local_tls.py
python deploy/simulated_lock.py init
python manage.py stack up --build
docker compose exec backend flask --app run create-admin --username operator
```

管理员密码交互输入，首次登录需要绑定身份验证器。浏览器访问 [https://localhost:8443](https://localhost:8443)。同一 Web 容器在 8080 提供本机 HTTP 预览。HTTPS 就绪检查使用项目 CA 验证证书，默认校验主机名 `localhost`。单独部署 Web 并使用自定义域名证书时，将 `SMART_LOCK_TLS_HOST` 设为证书中的域名。核对本地 CA `deploy/tls/ca.crt` 后，由使用者决定是否信任。

已有部署沿用原有密钥和证书。升级前按下文备份，然后运行 `python manage.py stack up --build`。从独立 TLS 容器的旧版升级时，启动命令先停止同一 Compose 项目的旧 `tls` 容器，释放 8443 端口，待 Web 服务就绪后再移除旧代理容器。如果旧部署从未启用模拟器，先运行一次 `python deploy/simulated_lock.py init`。

Docker Desktop 启动后，可用以下命令管理电脑上的两组服务。日常启动会复用已初始化的数据库；首次部署和显式升级会执行迁移。

```sh
python manage.py stack up
python manage.py stack status
python manage.py stack stop
```

`smart-lock` 项目运行 `backend` 和 `web`，数据库任务 `init` 完成后以状态码 0 退出。`smart-lock-arm-simulator` 项目运行 `lock-sim`。停止演示会保留两组数据卷，分别存放业务数据和模拟锁状态。邮件投递为可选服务，需要时配置 SMTP，并在电脑服务启动后运行 `docker compose --profile notifications up -d --no-deps notifications`。

API 不单独暴露宿主机端口；入口只绑定回环地址。后端以非 root 身份运行，文件系统只读，业务数据保存在 `data` 卷。`/health/live` 检查进程，`/health/ready` 检查数据库结构；设备在线情况以有效心跳为准。

## 账户与设备

注册账户需要管理员审批，并单独授予设备权限：

```sh
docker compose exec backend flask --app run provision-device --device-id door_01 --service-url https://host.docker.internal:15443
docker compose exec backend flask --app run grant-device --username alice --device-id door_01
```

示例地址对应下文的 Docker Desktop 与 Pi SSH 转发部署；直接连接设备时填写后端可达且与设备证书匹配的 HTTPS 地址。设备口令至少 32 字节，应独立随机生成。设备端通过 `SMART_LOCK_DEVICE_PASSWORD_FILE` 读取同一口令。服务地址和证书 SAN 必须一致；设备只接受带签名的后端指令。设备权限、用户认证绑定与设备协议凭据分别管理。

授权撤销使用 `grant-device --revoke`；账户恢复使用 `recover-account`，密码始终交互输入。密钥轮换、撤权和密码变更会作废相关会话与授权，具体规则见[安全基线](../docs/security.md)。

## 树莓派 CSI 服务

原生服务使用系统 Picamera2、OpenCV 和 NumPy，不将通用 pip 包安装进系统 Python：

```sh
sudo python3 deploy/pi_dependencies.py --linger-user SERVICE_USER
python3 deploy/pi_native.py prepare
python3 deploy/pi_native.py check-runtime
```

准备 `deploy/.env`，限制为服务账户可读，并显式配置：

| 配置                              | 内容                      |
| --------------------------------- | ------------------------- |
| `SMART_LOCK_ENV`                  | `production`              |
| `SMART_LOCK_DEVICE_ID`            | 已登记设备 ID             |
| `BACKEND_URL`                     | 验证证书的 HTTPS 后端地址 |
| `SMART_LOCK_CA_BUNDLE`            | CA 公钥文件               |
| `SMART_LOCK_DEVICE_PASSWORD_FILE` | 独立设备口令文件          |
| `DEVICE_STATE_DIR`                | 可写的命令去重目录        |
| `SMART_LOCK_MODELS_DIR`           | 已校验模型目录            |
| `SMART_LOCK_TEMPLATES_DIR`        | 已登记人脸模板目录        |
| `SMART_LOCK_CAMERA_BACKEND`       | `picamera2`               |

为服务提供 `deploy/tls/pi-native.crt`、`pi-native.key` 和 CA 公钥，证书 SAN 必须覆盖后端实际访问的地址。设备不保存 CA 私钥。现有证书升级可用 `repair_local_tls.py` 检查并生成独立修复副本；该工具不会直接覆盖在线证书。

```sh
python3 deploy/pi_native.py install-service
systemctl --user status smart-lock-device
journalctl --user -u smart-lock-device --no-pager -n 50
```

原生服务监听 `127.0.0.1:5443`，单 worker、双线程，串行使用相机和模型；退出时释放相机。参考拓扑中，电脑与 Pi 通过 SSH 转发连接：

```sh
python deploy/pi_tunnel.py --host PI_ADDRESS --user SERVICE_USER --identity PATH_TO_PRIVATE_KEY --lock-simulator
```

电脑 `15443 → Pi 5443`，Pi `18443 → 电脑 8443`。Pi 后端地址为 `https://localhost:18443`，Docker Desktop 后端登记设备地址为 `https://host.docker.internal:15443`。证书需包含这些主机名。`--lock-simulator` 还将 Pi 的 19443 转发到电脑的 19443，供设备访问模拟锁。保持转发进程运行；关闭后通信中断，恢复需重新启动。

演示时若需在 Pi 重启后自动重连，可在上述命令后加 `--reconnect`。SSH 失败退出后按 2、4、8、15 秒的间隔重试，之后每 15 秒重试一次；仍严格验证主机密钥。按 Ctrl+C 退出。重试仅在此进程保持运行时有效，不创建计划任务或开机启动项；关闭窗口或电脑重启后需手动重新运行命令。

模拟锁通过独立签名请求和 HTTPS 连接，配置及 Pi 端执行器变量见 [ARM64 模拟门锁](../apps/lock_sim/README.md)。手机安装和 USB 转发见 [Android 指南](../apps/android/README.md)。

## 模型与人脸模板

日常登记由住户在个人资料中申请。管理员核实身份后，在管理后台选择住户和门，开始现场采集。旧版升级时先核对设备上的模板归属，再由管理员确认导入。系统分别保存模板版本与该门的通行权，撤权后保留历史通行记录。

检测模型使用固定来源与摘要校验；运行服务不自动下载模型：

```sh
python deploy/prepare_face_models.py --download
python deploy/prepare_face_models.py
```

生产人脸验证还要求 MiniFASNetV2 ONNX。在工作站独立导出环境安装 PyTorch CPU 2.9.0、onnx 1.19.1、NumPy 2.2.4、opencv-python-headless 4.11.0.86，执行：

```sh
python deploy/export_pad.py --cache releases/pad-upstream --output deploy/device/models
```

将模型、`MINIFASNET-LICENSE` 和 `pad-export.json` 一起交付设备。来源、摘要及导出过程由脚本校验；模型缺失或被修改时就绪检查失败。Pi 不需要安装 PyTorch。

核实账户身份与授权后，在具备视觉依赖的维护环境中处理 3–20 张不同的本人图像：

```sh
python apps/device/manage_templates.py --directory deploy/device/templates enroll --username alice --images capture1.jpg capture2.jpg capture3.jpg
python apps/device/manage_templates.py --directory deploy/device/templates validate
python apps/device/manage_templates.py --directory deploy/device/templates list
python apps/device/manage_templates.py --directory deploy/device/templates remove --username alice
```

每张图像只能有一张脸。模板须为 128 维有限非零向量，替换需显式 `--replace`。更新后重启设备或调用受签名保护的模板刷新接口。门的通行授权在后台单独撤销。模型校验通过且模板为空时，设备进入首次登记就绪状态。模板目录需允许设备服务账户读写；USB 容器使用 UID 10001。

## 设备容器

`compose.device.yaml` 提供 USB/V4L2 部署选项；CSI 使用上面的原生服务。镜像在内存充足的目标架构主机构建，避免在 2 GB Pi 上承担 C++ 构建负载。

```sh
docker build -f deploy/device.Dockerfile -t smart-lock-device:local .
docker run --rm --network none --read-only --tmpfs /tmp smart-lock-device:local python /app/device_smoke.py
docker run --rm --network none --read-only --tmpfs /tmp smart-lock-device:local python -B -m unittest discover -s /app/tests -v
```

部署前提供 `deploy/secrets/device_key`、模型和模板，设置 `SMART_LOCK_DEVICE_ID`、`BACKEND_URL`、`DEVICE_TLS_BIND_IP` 及摄像头 `VIDEO_GID`。维护主机执行 `issue_device_tls.py --host DEVICE_ADDRESS` 签发独立设备证书，仅传输 `device.crt`、`device.key` 和 `ca.crt`：

```sh
docker compose -f compose.device.yaml -f compose.device.tls.yaml up -d --wait
```

## 升级、备份与恢复

升级前记录提交和镜像，停止所有写入服务。`stack stop` 也会停止已启用的通知服务。下列命令备份后台的 `data` 卷。如需恢复完整演示，还要一并保存应用密钥、证书、模拟器的 `lock_state` 卷及 `instance/lock-sim/simulator_key`。备份工具校验 SQLite 和文件摘要，备份应置于受控或加密存储。

```sh
python manage.py stack stop
docker compose run --rm --no-deps -v "$PWD/deploy/backups:/backups" init python /app/backup.py backup /backups/release.zip
```

先创建 `deploy/backups`，在 Linux 上确保容器 UID 10001 可写。归档必须使用新文件名。恢复只允许写入新的空目录或空卷，先独立验证再切换：

```sh
docker compose run --rm --no-deps -v "$PWD/deploy/backups:/backups" init python /app/backup.py restore /backups/release.zip --data /backups/restore-check
```

升级使用 `python manage.py stack up --build` 重新构建镜像，数据库初始化任务成功后启动业务服务。角色工作区迁移会终止旧登录和待完成的网页开锁授权，停用此前由住户签发的访客凭证。部署匹配版本的 Pi 服务后，核对模板并使用独立住户账号测试。回滚时恢复同一备份时间点的 API、Pi 服务、模拟器、各自数据和密钥。

验收、依赖安装和源码发布统一使用[开发指南](../docs/development.md)中的命令。硬件测试与软件夹具分开记录，模拟执行不代表实体锁动作。
