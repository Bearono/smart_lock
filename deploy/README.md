# 部署与维护

参考部署由电脑上的 API、网页、HTTPS 和 ARM64 模拟锁，以及树莓派上的 CSI 摄像头服务组成。首次部署先阅读[开发环境](../docs/development.md)；支持范围见[验证说明](../docs/acceptance.md)。所有命令从仓库根目录执行。

[电脑服务](#电脑服务) · [账户与设备](#账户与设备) · [树莓派 CSI](#树莓派-csi-服务) · [模型与模板](#模型与人脸模板) · [设备容器](#设备容器) · [备份与恢复](#升级备份与恢复)

[Compose 组合说明](compose/README.md)列出了各场景的配置顺序及旧路径迁移说明。镜像构建文件集中在 [docker/](docker/)，网关配置集中在 [nginx/](nginx/)。执行 `python manage.py check-compose` 可在启动前检查部署配置。

## 电脑服务

全新部署先准备应用密钥、本地 HTTPS 证书及模拟器独立密钥，再构建并启动服务。Windows 上先启动 Docker Desktop，x86 电脑需支持运行 ARM64 镜像。

```sh
python deploy/init_secrets.py
python deploy/init_local_tls.py --host lock-sim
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

`smart-lock` 项目运行 `backend` 和 `web`，数据库任务 `init` 完成后以状态码 0 退出。`smart-lock-arm-simulator` 项目运行 `lock-sim`。停止演示会保留两组数据卷，分别存放业务数据和模拟锁状态。需要邮件通知时，在运行 Compose 的环境中设置 `SMTP_SERVER`、`SMTP_PORT`、`SENDER_EMAIL`、`SENDER_PASSWORD` 和 `RECEIVER_EMAIL`。默认端口为 465，使用 TLS 并验证服务器证书。配置更新后运行 `docker compose -f compose.yaml -f deploy/compose/server.tls.yaml --profile notifications up -d backend notifications`，让新配置同时到达写入告警的后台和投递进程。

管理页的“安全证据”显示当前镜像对应的验收状态。运行 `python manage.py verify` 后，Compose 从 `releases/verification/public` 只读挂载公开摘要，并与镜像构建时计算的源码指纹核对。使用自定义输出目录时，将 `SMART_LOCK_VERIFICATION_DIR` 指向该目录后再启动 Compose；交付源码包内已有证据时可设为 `./verification`。验收与镜像需来自同一份源码。

现有本地 CA 签发的服务器证书可在到期前续签。下面的命令在新的受控目录生成公开证书，沿用既有服务器密钥、主机名及 CA。核对 `manifest.json`，在测试环境验证 HTTPS 后，维护窗口内备份并替换 `server.crt`，重新创建 Web 容器，使单文件挂载读取新证书。使用同一 CA 的手机和设备继续信任原证书链。

```sh
python deploy/repair_local_tls.py --ca-cert deploy/tls/ca.crt --ca-key deploy/tls/ca.key --certificate deploy/tls/server.crt --renew-leaf-days 90 --output releases/tls-renewal
```

API 不单独暴露宿主机端口；入口只绑定回环地址。后端以非 root 身份运行，文件系统只读，业务数据保存在 `data` 卷。`/health/live` 检查进程，`/health/ready` 检查数据库结构；设备在线情况以有效心跳为准。

## 账户与设备

首次接入一扇门时，在电脑上登记设备地址，按提示设置该设备的独立口令。对已登记的设备再次执行此命令会轮换口令，并使现有设备会话、访客凭证和待执行授权失效。

```sh
docker compose exec backend flask --app run provision-device --device-id door_01 --service-url https://host.docker.internal:15443
```

住户注册后，管理员在“住户与权限”中批准账户，再授予对应门的权限。运维人员也可以用以下命令授予已批准的 `alice` 对 `door_01` 的权限。仅有门权限的住户仍需完成人脸登记才能刷脸通行。

```sh
docker compose exec backend flask --app run grant-device --username alice --device-id door_01
```

示例地址对应下文的 Docker Desktop 与 Pi SSH 转发部署。设备口令至少 32 字节，应独立随机生成。设备端通过 `SMART_LOCK_DEVICE_PASSWORD_FILE` 读取同一口令。使用其他 HTTPS 入口时，先确认后台容器可达，然后按证书 SAN 中的主机名或 IP 登记地址。

授权撤销使用 `grant-device --revoke`；账户恢复使用 `recover-account`，密码始终交互输入。密钥轮换、撤权和密码变更会作废相关会话与授权，具体规则见[安全基线](../docs/security.md)。

## 树莓派 CSI 服务

在树莓派上以运行服务的普通用户登录，在仓库根目录执行以下命令。把 `SERVICE_USER` 换成该账户名；仅第一条需要 sudo。服务安装路径须为绝对路径，目录名使用英文字母、数字、连字符、下划线或句点。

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

在电脑的仓库运行 `python deploy/issue_device_tls.py --host host.docker.internal` 为下述隧道拓扑签发设备证书。将生成的 `device.crt`、`device.key` 和现有 `ca.crt` 放到 Pi 的 `deploy/tls/`，服务账户持有设备私钥并设置为 `0600`。CA 私钥留在签发主机。已有 CSI 部署优先加载 `pi-native.crt` 和 `pi-native.key`，升级时须成对保留。

先按下节准备模型，创建服务账户可写的模板与设备状态目录，把上表中的文件和目录写成绝对路径，并运行 `chmod 600 deploy/.env`。首次安装和升级使用同一命令，安装器都会重启服务以加载当前版本。

```sh
python3 deploy/pi_native.py install-service
systemctl --user status smart-lock-device
journalctl --user -u smart-lock-device --no-pager -n 50
curl --fail --noproxy '*' --cacert deploy/tls/ca.crt --resolve host.docker.internal:5443:127.0.0.1 https://host.docker.internal:5443/health/ready
```

就绪检查验证设备的软件、模型和模板。空模板目录返回 `status=ok, scope=enrollment`，此时可登记首位住户。随后在管理后台“设备”查看摄像头心跳，在“门口实况”确认有新画面。原生服务仅监听 Pi 的 `127.0.0.1:5443`，电脑按下文建立 SSH 转发后才能访问；单独更换证书或填写 Pi 的局域网 IP 无法建立连接。

首次连接时，在电脑用 `ssh-keygen -t ed25519 -f PATH_TO_PRIVATE_KEY` 创建专用密钥。通过 Raspberry Pi Imager 的 SSH 公钥配置，或通过已可信的本地登录，将对应的 `.pub` 公钥加入 Pi 服务账户的 `~/.ssh/authorized_keys`。该目录设为 `0700`，文件设为 `0600`。若私钥设有口令，请先用本机 SSH agent 加载。

在 Pi 的可信终端运行 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`，记下主机密钥指纹。在电脑首次交互连接时逐字核对指纹，确认后退出。随后开启隧道，脚本会使用同一主机别名严格校验身份：

```sh
ssh -i PATH_TO_PRIVATE_KEY -o IdentitiesOnly=yes -o HostKeyAlias=smartlock.local -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask SERVICE_USER@PI_ADDRESS
python deploy/pi_tunnel.py --host PI_ADDRESS --user SERVICE_USER --identity PATH_TO_PRIVATE_KEY --lock-simulator
```

电脑 `15443 → Pi 5443`，Pi `18443 → 电脑 8443`。Pi 后端地址为 `https://localhost:18443`，Docker Desktop 后端登记设备地址为 `https://host.docker.internal:15443`。证书需包含这些主机名。`--lock-simulator` 还将 Pi 的 19443 转发到电脑的 19443，供设备访问模拟锁。保持转发进程运行；关闭后通信中断，恢复需重新启动。

演示时若需在 Pi 重启后自动重连，可在上述命令后加 `--reconnect`。SSH 失败退出后按 2、4、8、15 秒的间隔重试，之后每 15 秒重试一次；仍严格验证主机密钥。按 Ctrl+C 退出。重试仅在此进程保持运行时有效，不创建计划任务或开机启动项；关闭窗口或电脑重启后需手动重新运行命令。

模拟锁通过独立签名请求和 HTTPS 连接，配置及 Pi 端执行器变量见 [ARM64 模拟门锁](../apps/lock_sim/README.md)。手机安装和 USB 转发见 [Android 指南](../apps/android/README.md)。

### 相机联调模式

要单独检查相机取景和样本识别，在 Pi 的 `deploy/.env` 设置 `SMART_LOCK_ENTRY_MODE=diagnostic`，重启 `smart-lock-device`。USB 部署使用同一变量并重新执行设备的 Compose 启动命令。管理演示页会显示“相机联调”。此模式只保留相机采样、观测和通信，停用自主识别、模板登记和门锁执行器。模拟锁先前启动的复锁计时仍独立运行。

CSI 部署可在电脑另开终端启动拍照台。以下示例沿用前文的 SSH 主机别名；替换设备 ID、已登记模板的住户名、SSH 目标、私钥路径和 Pi 上的仓库绝对路径。原来的隧道窗口保持运行。

```sh
python deploy/device_console.py --device-id door_01 --expected-user alice --ssh-target SERVICE_USER@PI_ADDRESS --ssh-key PATH_TO_PRIVATE_KEY --ssh-host-alias smartlock.local --remote-root /path/to/smart-lock
```

在电脑打开 [相机联调台](http://127.0.0.1:18765)，选择样本类型，自己点击“开始拍摄”；看到本次照片即可离开镜头。联调台把 JPEG 和检测结果保存在本机 `instance/device-console/`。工具启动时核对设备状态，每次采样由设备再次核对模式。测试结束后停止联调台，将变量改为 `automatic` 并重启设备服务。保持镜头前无人约一秒，待“门口实况”显示“等待入镜”后再试通行。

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

将模型、`MINIFASNET-LICENSE` 和 `pad-export.json` 一起交付设备。准备脚本让 Linux 服务账户可读经过校验的公共检测模型，重跑 `--download` 也会修复旧文件权限。复制或解包后请确保模型目录可遍历、ONNX 文件可读。就绪检查同时加载安装包中的两个 dlib 人脸编码模型。Pi 不需要安装 PyTorch。

已有照片需要离线制模时，在 Pi 上使用设备的虚拟环境，并显式指定与服务相同的模型目录。以下示例假定模型和模板使用部署默认目录。核实账户归属后，提供 3–20 张不同的本人图像。

```sh
export SMART_LOCK_MODELS_DIR="$PWD/deploy/device/models"
.venv-pi/bin/python apps/device/manage_templates.py --directory deploy/device/templates enroll --username alice --images capture1.jpg capture2.jpg capture3.jpg
.venv-pi/bin/python apps/device/manage_templates.py --directory deploy/device/templates validate
```

每张图像只能有一张脸。模板须为 128 维有限非零向量，替换需显式 `--replace`。更新后重启设备或调用受签名保护的模板刷新接口，再由管理员核对并导入模板版本。维护工具的 `list` 子命令列出现有模板；`remove --username alice` 删除该住户在设备上的模板。门的通行权限由后台单独撤销。模板目录须允许设备服务账户读写，USB 容器使用 UID 10001。

## 设备容器

`deploy/compose/device.yaml` 提供 USB/V4L2 部署选项；CSI 使用上面的原生服务。镜像在内存充足的目标架构主机构建，避免在 2 GB Pi 上承担 C++ 构建负载。

```sh
docker build -f deploy/docker/device.Dockerfile -t smart-lock-device:local .
docker run --rm --network none --read-only --tmpfs /tmp smart-lock-device:local python /app/device_smoke.py
docker run --rm --network none --read-only --tmpfs /tmp smart-lock-device:local python -B -m unittest discover -s /app/tests -v
```

部署前提供 `deploy/secrets/device_key`、模型和模板，设置 `SMART_LOCK_DEVICE_ID`、`BACKEND_URL`、`DEVICE_TLS_BIND_IP` 及摄像头 `VIDEO_GID`。维护主机执行 `python deploy/issue_device_tls.py --host DEVICE_ADDRESS` 签发独立设备证书，仅传输 `device.crt`、`device.key` 和 `ca.crt`：

```sh
docker compose -f deploy/compose/device.yaml -f deploy/compose/device.tls.yaml up -d --wait
```

USB 设备需要联动模拟门锁时，再合入 `deploy/compose/device.simulator.yaml`。以下示例在同一 Docker 主机运行 USB 设备和 ARM 模拟器。先启动模拟器，再接入其 Compose 网络。设备容器通过 `lock-sim` 访问模拟器，并用项目 CA 校验证书。首次部署的初始化命令已将此名称加入证书；既有部署请核对服务器证书包含该 DNS 名后再使用下列地址。

```sh
export SMART_LOCK_SIMULATOR_URL=https://lock-sim:5444
export SMART_LOCK_SIMULATOR_SECRET_FILE="$PWD/instance/lock-sim/simulator_key"
docker compose -f deploy/compose/device.yaml -f deploy/compose/device.tls.yaml -f deploy/compose/device.simulator.yaml up -d --wait
```

已部署到其他主机时，请指定设备容器可访问、与证书匹配的 HTTPS 地址，并用 `SMART_LOCK_SIMULATOR_NETWORK` 指向本机已有的可路由 Docker 网络。主机上的密钥文件须允许容器 UID 10001 读取，并限制其他账户访问。容器内的 `localhost` 指向设备容器自身。

## 升级、备份与恢复

升级前先按[运行与恢复手册](../docs/operations.md#恢复与回退)复验备份，在临时副本检查数据库外键、加密快照和凭据可读性。

后台备份在归档根目录保留 `manifest.json` 用于校验，遇到同名源文件或空数据库会停止。恢复时边解压边校验文件，全部文件和数据库检查通过后才替换空目录。

每个恢复点记录提交、镜像标识和采集时间。先暂停现场通行和管理操作，在 Pi 执行 `systemctl --user stop smart-lock-device`（USB 部署停止设备 Compose 项目），再在电脑执行 `python manage.py stack stop` 停止后台、通知与模拟器。保持所有写入方停止，直到以下四部分全部备份完毕。

| 部分 | 需要一并保存的数据 |
| --- | --- |
| 后台 | `data` 卷中的数据库和关联媒体，使用下方备份命令生成含校验清单的归档 |
| Pi | `SMART_LOCK_TEMPLATES_DIR` 中的模板，`DEVICE_STATE_DIR` 下的指令去重、执行回执和占用状态，`deploy/.env`、设备口令、设备 TLS 证书与私钥，CA 公钥及模拟器签名密钥 |
| 模拟器 | 完整 `lock_state` 卷和 `instance/lock-sim/simulator_key`，包括已执行命令、自动复锁期限和签名身份 |
| 工作站 | 当前部署使用的应用密钥、JWT 密钥、TLS 身份及信任配置，单独保存在受控或加密存储 |

按部署实际路径备份 Pi，保留文件所有者和权限。Pi 模板、设备账本、模拟器状态与后台授权须来自同一恢复点。为备份件生成文件摘要并随恢复点保存。恢复较早版本时，重新核对备份之后发生过的撤权、设备停用和密钥轮换，再开放入口。

```sh
docker compose run --rm --no-deps -v "$PWD/deploy/backups:/backups" init python /app/backup.py backup /backups/release.zip
docker compose -f deploy/compose/lock-sim.yaml run --rm --no-deps -v "$PWD/deploy/backups:/backups" lock-sim python -m tarfile -c /backups/lock-state.tar /data
```

先创建 `deploy/backups`，在 Linux 上确保容器 UID 10001 可写。归档必须使用新文件名。以下 `restore` 仅用于在隔离目录中原样还原历史数据，保留备份时的全部授权。生产恢复请使用[换钥与空卷安装流程](../docs/operations.md#离线换钥与灾难恢复)，对旧备份选用 `recovery`。

```sh
docker compose run --rm --no-deps -v "$PWD/deploy/backups:/backups" init python /app/backup.py restore /backups/release.zip --data /backups/restore-check
```

恢复时保持 Pi 停止，先验证备份摘要，完成后台隔离安装与复核，将模拟器数据恢复到独立的新空卷。模拟器归档中的 `data/` 对应新卷根目录。核对工作站的当前密钥和证书，再按复核结果恢复 Pi 的必要文件和访问权限。灾难恢复后必须重新登记设备和人脸，禁止沿用未获重新批准的模板。确认 Pi 与模拟器使用同一签名密钥，两端 TLS 证书仍有效。

启动工作站服务；升级时使用 `python manage.py stack up --build`。待后台就绪后，查询模拟锁，核对最后一条记录和当前锁态；停机时若仍有复锁期限，恢复后会按期限复锁。重建 SSH 转发，最后启动版本匹配的 Pi 服务并验证就绪。先核对最近撤权账号无法通行，再用已授权的测试住户完成一次通行，核对后台、设备回执和模拟锁的同一命令。已有命令不能因恢复而再次开锁。角色工作区迁移会终止旧登录和待完成的网页开锁授权，停用此前由住户签发的访客凭证。

验收、依赖安装和源码发布统一使用[开发指南](../docs/development.md)中的命令。硬件测试与软件夹具分开记录，模拟执行不代表实体锁动作。
