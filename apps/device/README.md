# 树莓派设备服务

树莓派在住户入镜时发起验证，通过认证协议提交识别结果，领取后端签发的开锁指令并报告执行反馈。

- `app.py`：经过命令认证的设备 HTTP 入口。
- `camera_core.py` 和 `live_camera.py` 管理单一相机及最新帧。模型、模板和推理位于 `cv/code`。
- `automatic_entry.py` 负责入镜检测、挑战和重新待命。`enrollment.py` 负责现场登记。
- `transmit.py`：共享协议的设备适配。
- `command_executor.py` / `remote_actuator.py`：指令幂等执行与模拟锁适配。
- `runtime.py` / `gunicorn.conf.py`：每个 worker 的任务生命周期。
- `tests`：模型、相机与模板边界测试。

CSI 摄像头采用原生 Picamera2 部署，使用系统兼容依赖。容器镜像用于 amd64/arm64 环境，CSI 采集通过原生部署单独验证。未配置执行器时明确返回不可用；模拟执行需要显式配置。

启动、模型准备、模板管理与转发见 [部署手册](../../deploy/README.md)，执行与重放语义见 [设备协议](../../docs/reference/device-protocol.md)。
