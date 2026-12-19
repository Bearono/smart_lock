# 树莓派设备服务

树莓派持续在本机采集画面。住户入镜后，设备向后台申请一次挑战，用新帧检查身份和活体，再上报识别结果。后台核对账号、门权限和模板版本后签发开锁指令，设备领取命令并回传执行回执。同一个人持续站在镜头前只触发一次，离开画面约一秒后可以重新通行。

CSI 摄像头使用树莓派原生 Picamera2 服务；USB/V4L2 摄像头可使用设备容器。默认的 `automatic` 模式执行日常通行。现场需要手动拍摄样本时，切换到 `diagnostic` 并重启服务，设备会停用自动识别、登记和门锁执行器。具体操作见[部署手册](../../deploy/README.md)。

## 代码入口

- `app.py`：经过命令认证的设备 HTTP 入口。
- `camera_core.py` 和 `live_camera.py` 管理单一相机及最新帧。模型、模板和推理位于 `cv/code`。
- `automatic_entry.py` 负责入镜检测、挑战和重新待命。`enrollment.py` 负责现场登记。
- `transmit.py`：共享协议的设备适配。
- `command_executor.py` / `remote_actuator.py`：指令幂等执行与模拟锁适配。
- `runtime.py` / `gunicorn.conf.py`：每个 worker 的任务生命周期。
- `tests`：模型、相机与模板边界测试。

设备就绪接口 `/health/ready` 检查模型和模板能否加载；模板目录为空时可登记首位住户。摄像头是否能取帧、执行器是否可用由设备心跳单独上报。演示部署须显式配置 ARM64 模拟锁，执行与回执字段见[设备协议](../../docs/reference/device-protocol.md)。
