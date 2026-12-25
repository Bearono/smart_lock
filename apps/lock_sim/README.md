# ARM64 门锁模拟服务

独立服务模拟锁舌状态，使用独立密钥验证命令，持久记录命令 ID、到期时间及观测状态。支持正常、卡住和反馈丢失三种状态。所有结果明确标为 `SIMULATED`，不拥有签发开门授权的能力。

电脑上的模拟锁由 `python manage.py stack up` 与 API、Web 一起启动，使用独立的 Compose 项目和 `lock_state` 数据卷。全新部署按[部署指南](../../deploy/README.md)准备证书及独立密钥，用 `python manage.py stack up --build` 构建镜像。服务启动后，从仓库根目录查询模拟锁状态：

```sh
python deploy/simulated_lock.py status
```

默认绑定本机 HTTPS 19443。镜像指定 linux/arm64，x86 主机需要 ARM 仿真支持。参考部署使用 `pi_tunnel.py --lock-simulator` 将 Pi 的本机 19443 转发至电脑。在 Pi 的 `deploy/.env` 中设置：

```ini
SMART_LOCK_ACTUATOR=remote-simulator
SMART_LOCK_ALLOW_SIMULATED_ACTUATOR=true
SMART_LOCK_SIMULATOR_URL=https://localhost:19443
SMART_LOCK_SIMULATOR_SECRET_FILE=/path/to/simulator_key
```

将电脑上的 `instance/lock-sim/simulator_key` 安全复制到 Pi，并将示例路径改为设备服务账户可读的实际绝对路径。设备通过 `SMART_LOCK_CA_BUNDLE` 指向的项目 CA 校验服务证书。修改配置后重启 Pi 的 `smart-lock-device` 用户服务。

## 可视化面板

服务启动后，在电脑执行：

```sh
python deploy/simulated_lock.py panel
```

该命令先检查模拟锁连接，再在默认浏览器打开面板并交付只读凭据。直接输入面板地址只能加载页面，读取锁态需要此凭据。关闭标签页后可重新运行命令。首次使用需按[部署指南](../../deploy/README.md)核对并信任项目 CA。

录制时并排显示门锁面板与管理后台的「门口实况」。已登记且有该门权限的住户进入树莓派摄像头画面后，设备自动发起验证。可以从两侧对照本次通行事件、模拟锁舌解锁和约五秒后的复锁。面板约每秒更新观测状态、执行结果和最近八条命令。住户也可在网页或 Android 客户端查看自己的通行记录。

「锁舌状态」显示当前观测，「执行记录」保留每条命令执行时的反馈。开锁后即使已经自动复锁，当次开锁记录仍显示其原始结果。锁舌动画表示模拟锁状态。门扇位置没有传感器反馈。反馈丢失、执行失败和连接中断分别显示。

## 实现与验证

`service.py` 负责认证与 HTTP，`state.py` 负责持久事务，`viewer.py` 派生独立只读凭据，`static/` 提供无外部依赖的面板。浏览器凭据不授予控制接口权限，状态接口不允许跨域读取。

模拟锁在同一笔 SQLite 事务中保存执行结果和五秒后的复锁期限。服务重启后恢复未完成的复锁任务。设备丢失响应时，按原命令编号读取执行回执；补取回执不会驱动锁舌。缺少可核对执行时间的旧记录按未确认处理。

如果卡住导致自动复锁失败，解除卡住后会在五秒后重试复锁。此时即使仍处于反馈丢失模式，锁舌也能动作，面板的观测状态保持未知。切换故障模式或重启服务都不会推迟已有的复锁期限。

CI 使用独立新卷验证签名、过期、幂等、故障、面板授权和重启保存；浏览器测试覆盖面板布局及状态变化。不要对已有演示卷运行要求空状态的 [模拟锁验证脚本](../../tools/verify_lock_sim.py)。

详细配置与语义见 [设备协议](../../docs/reference/device-protocol.md)。
