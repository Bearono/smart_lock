# 验证与支持范围

## 当前版本验证到了哪一步

当前软件回归覆盖住户与管理员两个工作区、人脸登记、授权与撤权、模拟锁开锁与自动复锁。通行彩排使用测试输入。独立的 ARM64 模拟锁通过 HTTPS 核验命令和执行回执。

- **API 与 Web**。浏览器使用独立会话验证了住户申请与撤回、管理员退回、住户重新申请、管理员撤权、设备检索、报警分页、独立签收、处理历史、重新打开和未命名访客凭证。
- **门口设备**。Linux 镜像已验证就绪检查、登记、自动通行及诊断模式暂停开锁。现场还要检查树莓派 CSI 取帧、实际光照下的识别和设备连接。
- **ARM64 模拟门锁**。有效命令触发解锁，约五秒后复锁。重复命令不会再次开锁，复锁后仍能查回原执行回执。与现场树莓派串联的流程待复核。
- **Android 1.2.0**。本轮重跑 JVM 测试并构建调试包，验证了 APK 签名。此前核验的分发包与 1.1.0 使用同一签名。iQOO 覆盖安装和切回应用的行为待实机复核。

此前的邮件联调已在本机通过 TLS 送达隔离收件箱。外部邮箱投递、实体锁、音频认证和长期运行未纳入本轮验证。当前持久化部署使用 SQLite。

## 用电脑复查

从仓库根目录运行。首次使用先完成[开发环境配置](development.md)。

- **彩排通行**。依次运行 `python manage.py web-build` 和 `python manage.py rehearse`。终端给出临时账号和地址。给演练住户授权后模拟入镜，观察开锁和复锁。住户离开后撤权，再次入镜应留下拒绝记录。[彩排步骤](../README.md)
- **代码与接口回归**。运行 `python manage.py verify`。本轮结果、源码指纹和日志摘要保存在 `releases/verification/verification.json`。
- **单机恢复和混合并发**　运行 `python manage.py verify-operations`，核对心跳、报警变更、回执统计、留存预览与受控删除、已退出会话和备份可读性。见[运行与恢复手册](operations.md)。
- **浏览器界面与真实 API**。运行 `python manage.py verify-browser`，使用临时数据库和独立的生产构建检查两个角色的工作区、访客流程、窄屏、键盘操作、诊断台和模拟锁面板。[Web 测试指南](../apps/web/README.md)
- **容器配置**。运行 `python manage.py check-compose`，使用测试参数解析[服务和设备配置](../deploy/compose/README.md)。该检查无需 Docker 守护进程，实际启动和健康检查由容器任务执行。
- **整套容器复验**　运行 `python manage.py verify-docker --verification releases/verification`。源码变更后需重新生成软件验收记录。参见[工程对标与现场核验](design/industrial-readiness.md)。
- **设备镜像与模拟器**。`device-image` 在 amd64 和 arm64 镜像中运行离线回归。`lock-simulator` 通过 HTTPS 核对签名命令、重复投递、故障反馈和自动复锁。[CI 工作流](../.github/workflows/verify.yml)

公开的 CI 结果按提交查询。[GitHub Actions 历史](https://github.com/Bearono/smart_lock/actions/workflows/verify.yml)

## 实机复核顺序

1. 按[部署指南](../deploy/README.md)启动电脑服务、模拟锁和树莓派，在管理后台确认设备在线。用测试住户完成受监督的人脸登记，并授予目标门的通行权。
2. 管理员打开「门口实况」。住户走入镜头，核对同一次通行的执行记录，以及锁舌先解锁、约五秒后复锁的反馈。让住户离开画面，再撤销该门权限，重新入镜核对拒绝记录与锁舌状态。
3. 按 [Android 安装与升级说明](../apps/android/README.md)在 iQOO 覆盖安装同签名分发包。确认原服务地址仍在，分别验证住户密码登录、管理员切换身份验证器后返回的流程。另记录验证中途被系统回收进程时，重新打开 App 后的登录提示。

记录软件版本、设备型号、测试时间和结果。门口画面与验证码只用于当场核对。

## 历史实机记录

2026-11-16 的旧版手动开门流程曾在树莓派 CSI 和 iQOO 上跑通，覆盖拍照、人脸与活体检查、TOTP、模拟开锁回执和重新上锁。当时三次手机照片展示均被拒绝。该样本量不足以估计不同人员、光照和照片条件下的错误接受率或错误拒绝率。

后续工程整理版本 `e54fd0e` 完成过树莓派更新和 30 项设备回归。[该提交的 CI 记录](https://github.com/Bearono/smart_lock/actions/runs/43739401805)
