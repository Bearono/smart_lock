# Compose 组合说明

日常启停使用 `python manage.py stack up`、`status` 和 `stop`。首次安装与升级按[部署指南](../README.md)操作。以下路径和命令均从仓库根目录执行。

## 选择配置

| 场景 | 基础文件 | 按顺序叠加 |
| --- | --- | --- |
| 电脑服务 | [compose.yaml](../../compose.yaml) | [HTTPS](server.tls.yaml) |
| 模拟门锁 | [lock-sim.yaml](lock-sim.yaml) | 无 |
| USB 设备 | [device.yaml](device.yaml) | [HTTPS](device.tls.yaml) → [模拟锁](device.simulator.yaml) |

`stack up` 会启动启用 HTTPS 的电脑服务和独立模拟锁。邮件通知通过 `notifications` 配置档单独启用。USB 设备默认不使用模拟执行器，只有显式叠加模拟器配置才会连接其网络并挂载签名密钥。树莓派 CSI 服务使用[原生部署](../README.md#树莓派-csi-服务)。

## 检查配置

以下命令只解析配置，不启动容器。第一条使用测试参数检查所有组合，另外两条用于检查当前电脑的实际配置。

```sh
python manage.py check-compose
docker compose -f compose.yaml -f deploy/compose/server.tls.yaml config --quiet
docker compose -f deploy/compose/lock-sim.yaml config --quiet
```

## 路径与升级

Compose 以第一个 `-f` 文件所在目录为基准解析相对路径。电脑服务以仓库根目录为基准，独立设备和模拟锁以本目录为基准。所有镜像都从仓库根目录构建，Dockerfile 位于 [deploy/docker](../docker/)，网关配置位于 [deploy/nginx](../nginx/)。

已有部署继续使用原项目名 `smart-lock`、`smart-lock-device` 和 `smart-lock-arm-simulator`。数据卷、证书、设备模板和密钥位置不变。连接模拟器时，请将 `SMART_LOCK_SIMULATOR_SECRET_FILE` 设为宿主机绝对路径。

直接调用 Compose 的脚本需要更新 `-f` 参数。下列文件从仓库根目录移至 `deploy/compose/`。

- `compose.tls.yaml` → [server.tls.yaml](server.tls.yaml)
- `compose.device.yaml` → [device.yaml](device.yaml)
- `compose.device.tls.yaml` → [device.tls.yaml](device.tls.yaml)
- `compose.device.simulator.yaml` → [device.simulator.yaml](device.simulator.yaml)
- `compose.lock-sim.yaml` → [lock-sim.yaml](lock-sim.yaml)
