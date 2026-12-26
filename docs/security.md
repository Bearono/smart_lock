# 安全基线

门口设备负责采集和识别，后台决定某个账户能否通过指定的门，执行器记录动作结果。网页与 Android 使用独立的账户会话。

## 身份与浏览器会话

- 新密码使用 Werkzeug scrypt，参数 N=131072、r=8、p=1，16 字符随机盐。现有 bcrypt 记录在正确密码认证的事务中平滑升级。用户密码是单向哈希，不作可逆加密；保留 12 字符与 72 字节边界以兼容现有账户策略。
- scrypt 单次约需 128 MiB 内存。每个 worker 同时只运行一次内存型密码操作，配合默认两个 worker 和 512 MiB 容器预算，避免多线程认证并发耗尽内存；扩容 worker 时必须重新评估内存与限流。
- 住户以密码建立个人会话。管理员验证密码后取得五分钟挑战，完成 TOTP 登记或验证后进入后台。每次请求均校验审批状态、账户版本及当前角色所需的认证强度。
- 浏览器登录时发送 `X-SmartLock-Session: browser`，访问令牌写入 HttpOnly Cookie `smartlock_access`。生产 Cookie 设置 `Secure`、`SameSite=Strict`，路径限定为 `/api`。
- 不在 localStorage、sessionStorage 或 URL 保存登录令牌。前端加载时清除旧版浏览器令牌存储。
- 使用 Cookie 身份执行写操作时，服务端校验 `X-CSRF-TOKEN` 头。网页从 `smartlock_csrf` Cookie 读取其值，刷新后通过只读会话接口恢复身份。
- 退出登录将 JWT jti 写入持久撤销表并清除 Cookie，重启后仍拒绝该令牌。网络失败时界面不得虚报已经退出。显式 API 客户端仍可使用 bearer 登录；不应将其令牌放回网页存储。
- 管理员 TOTP 采用 30 秒步长、前后一步容差，每个时间步只能消费一次。门口通行采用人脸单因素身份验证，辅以活体检测、版本匹配和逐门授权。设备与后台独立完成协议认证。

## 门权限与撤销

住户须同时满足账号已批准、该门已启用、已获该门授权、设备上的人脸模板与后台登记版本一致。已有设备认证锁定时，后台也会拒绝通行。活体检测与身份匹配使用同一新帧。自主通行只提交识别元数据，管理员的现场预览和手动快照有独立的访问控制。

逐门撤权时，后台一并作废该住户在此门的待执行命令，并写入带设备编号的审计记录。驳回账户还会撤销旧会话和全部门权限、关闭待处理登记。再次批准后，管理员须另行授门。撤销与设备动作可能隔着网络发生，现场已经开始的动作仍需用执行回执对账。[设备命令运行契约](reference/device-protocol.md)

访客码由管理员签发，绑定一扇已启用的门、有效期和使用额度。相同访客码和兑换编号的重试复用原额度。管理员撤销访客码时，派生令牌及该码对应的待执行命令同时失效。[HTTP API 参考](reference/api.md)

## 传输和设备协议

- 对外入口使用经客户端验证的 HTTPS。TLS 只启用 1.2/1.3；1.2 限制为 ECDHE 与 AEAD 套件，不接受匿名、静态 RSA 密钥交换或 CBC 套件。测试使用的回环 HTTP 不是公开部署方案。
- 生产设备地址必须 HTTPS，回环软件夹具是明确例外。Pi 生产通信始终要求 HTTPS 并校验 CA；不使用 verify=False 或跳过 SSH 主机密钥验证。
- 生产启动拒绝 v2 和旧式 ECC/CBC 上传开关。历史不带认证的固定 IV 加密示例已删除，旧上传解密器永久拒绝该格式。
- v3 使用 SPAKE2、HKDF-SHA256 和双向密钥确认。设备请求采用 AES-256-GCM，使用按用途派生的密钥和 96 位计数 nonce。设备进程重启后重新握手。后台持久化有效会话和防重放记录。
- AAD 绑定设备、会话、方向、方法、端点、请求 ID 和时间；数据库唯一约束阻止跨 worker 和重启重放。通过鉴别后才消费重放凭据，业务失败也不释放有效信封。
- 后端设备指令使用独立用途 HMAC-SHA256，覆盖原始请求体摘要、路径、方法、时间和 nonce；签名本身不提供保密性，仍须 TLS。同步响应绑定原请求，控制受理与实际执行回执分开。
- Python SPAKE2 库不承诺常数时间实现。项目的握手扩展和信封格式尚未经过独立密码协议审计。

## 静态数据与密钥

生产库在首次校验后绑定应用和 JWT 两把密钥。生产迁移复核绑定和外键，错误密钥、已登记但丢失的校验记录都会阻止继续使用。依照 [OWASP 密钥管理指南](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html)区分计划轮换和事件恢复，具体命令见[离线换钥与灾难恢复](operations.md#离线换钥与灾难恢复)。校验记录用于发现配置错误，无法防御拥有数据库与密钥写权限的管理员。生产环境按 [SQLAlchemy 参数隐藏选项](https://docs.sqlalchemy.org/en/20/core/engines.html#hiding-parameters)限制异常中出现绑定值，仍须限制日志读取权限。

- MFA 凭据由随机化 Fernet 认证加密后落库，领域代码读取时解密；与设备会话存储使用不同用途派生。生产读取未迁移明文直接失败。
- 私有快照以 AES-256-GCM 加密并与元数据同事务写入数据库，独立用途密钥、随机 96 位 nonce，AAD 绑定文件名及设备。鉴权通过后才解密发送；错密钥、错设备、换文件名和密文篡改均拒绝。
- SECRET_KEY 与 JWT_SECRET_KEY 必须独立、持久、至少 32 字节且由安全随机数产生。长度校验之外，还必须保证密钥生成过程的随机性。密钥文件不进 Git、镜像和公开交付包。
- 当前静态加密密钥从应用主密钥按用途派生，不是 HSM/KMS。应用主密钥与完整数据卷同时泄露时，此加密不能继续保护数据。轮换主密钥须先维护窗口备份，再通过旧密钥解密和新密钥重加密；直接替换会造成不可读，禁止以失败后回退明文处理。
- Pi 人脸模板与源照片仍依赖设备文件权限与主机存储保护，未实现 TPM、可信执行环境或模板专用磁盘加密。源码不分发个人样本；端点管理员仍处于信任边界内。
- 告警与邮件投递记录在同一事务创建。启用邮件时，独立 worker 使用 `SMTP_SSL` 校验证书及主机名，按配置的发件账号登录。状态 `sent` 表示 SMTP 服务器已接受，收件箱实际送达需单独确认。

## 升级与回滚

停写并备份旧数据库和媒体、另存密钥后，在同一密钥下运行 init-db。升级新增 OTP 消费计数与退出撤销表，将历史凭据升级为认证加密，将旧有快照文件校验并导入数据库。提交成功并核对内容后删除对应旧文件，重复运行可恢复中断的清理。无数据库记录的旧快照由 `prune-media` 按保留期预览和清理。备份本身仍可能包含旧明文，应按敏感资料管理。

升级后的密文不能交给旧版代码直接读取。回滚必须同步恢复升级前的数据备份和匹配的旧代码、旧密钥，不能只回滚镜像。MySQL 分支包含字段扩容 SQL，但迁移回归覆盖 SQLite，MySQL 尚未经过集成验证。

## 依据

- [OWASP Password Storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)：现代密码哈希与 scrypt 参数。
- [OWASP Cryptographic Storage](https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html)：认证加密、随机数和密钥生命周期。
- [OWASP HTML5 Security](https://cheatsheetseries.owasp.org/cheatsheets/HTML5_Security_Cheat_Sheet.html)：不在 Web Storage 保存会话标识。
- [OWASP TLS](https://cheatsheetseries.owasp.org/cheatsheets/Transport_Layer_Security_Cheat_Sheet.html)：传输版本、套件与证书验证。
- [RFC 6238 §5.2](https://www.rfc-editor.org/rfc/rfc6238.html#section-5.2)：成功验证后不能再次接受同一 OTP。
- [RFC 9382](https://www.rfc-editor.org/rfc/rfc9382.html)：SPAKE2 算法；不是对本项目自定义协议的认证。
