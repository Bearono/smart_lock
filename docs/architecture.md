# 系统架构

SmartLock 采用模块化单体后端、独立设备服务和共享协议库。参考拓扑将 API、Web 与模拟执行器运行在电脑上，将相机与识别运行在树莓派上；Android 与 Web 使用同一业务接口。

## 组件边界

| 组件            | 内部职责与依赖                                                                 |
| --------------- | ------------------------------------------------------------------------------ |
| API             | 工厂装配扩展与路由；路由调用业务服务；模型与业务依赖未绑定扩展，不反向依赖路由 |
| Web             | `app` 装配路由和跨页会话；`features` 处理业务；`shared` 不依赖业务页面         |
| Android         | 原生连接设置、来源校验和页面生命周期；认证、权限与门控由后端执行               |
| Device          | 串行相机/推理资源、协议会话、命令去重和执行器适配                              |
| Lock simulator  | 独立 HTTP 认证、状态事务与执行记录；无用户授权签发能力                         |
| Shared protocol | 双端通信格式和密码算法；不依赖应用框架或应用内部模块                           |

组件入口由 `workspace.toml` 声明。跨组件接口通过共享协议和 HTTP 契约演进，应用不得引用另一应用的内部实现或测试夹具。

## 系统与信任边界

```mermaid
flowchart TD
  B[网页 / Android WebView] -->|HTTPS + HttpOnly Cookie/CSRF| T[TLS / Nginx]
  T --> F[Flask：鉴权与业务]
  F --> D[(SQLite：授权、会话、命令、加密快照)]
  P[Pi：独立设备口令] -->|HTTPS + v3 AEAD| T
  F -->|签名请求：登记、预览等| P
  P --> C[摄像头与串行推理]
  P -->|独立签名命令 / HTTPS| A[ARM64 模拟执行服务]
  A --> S[(锁状态 / 历史执行回执)]
  O[维护人员] -->|离线生成脱敏报告| E[报告文件]
  E --> F
```

后台根据服务端会话和数据库记录核验用户角色与门权限，根据握手凭据和认证信封识别设备。多个 API worker 共享数据库中的重放与命令记录。设备服务的远程请求使用 HMAC 验证身份、路径、时间和内容，通过受信 HTTPS 保护传输。

演示预览仅转发内存里的最新帧。需要保存的快照经过加密，与所属设备和元数据在同一笔数据库事务中提交，后续按用户权限读取。

## 关键关系

```mermaid
erDiagram
  User ||--o{ DeviceGrant : grants
  User ||--o{ FaceEnrollment : enrolls
  Device ||--o{ EntryAttempt : challenges
  EntryAttempt |o--o| DoorCommand : authorizes
  User ||--o{ MFACredential : authenticates
  User ||--o{ GuestPass : invites
  Device ||--o{ DoorCommand : receives
  Device ||--o{ MediaAsset : uploads
  Device ||--o{ DeviceSecuritySession : negotiates
  DeviceSecuritySession ||--o{ SecureMessageReceipt : deduplicates
  GuestPass ||--o{ DoorCommand : authorizes
```

图表达业务关系；设备 ID 与历史审计关联存在允许空值的兼容字段，不意味着旧记录自动具有外键完整性。

## 认证与开门时序

```mermaid
sequenceDiagram
  participant P as Pi
  participant S as 后端
  participant A as 模拟锁
  P->>S: 检测到入镜，发起设备挑战
  S-->>P: 绑定入镜事件的随机数及有效期
  P->>S: 新帧识别结果、活体分数和模板版本
  S->>S: 核实住户、门、登记与权限，原子创建指令
  P->>S: 查询待执行命令
  S-->>P: 绑定原请求的认证响应
  P->>A: 按原命令编号执行，读取反馈
  P->>S: 执行回执与观测状态
  A->>A: 按持久化期限将锁舌复位
```

## 命令、回执与当前锁态

这三项数据分别回答“是否还能执行”“这次执行发生了什么”和“锁现在怎样”。例如，住户刷脸五秒后，通行记录仍可显示开锁成功，而门锁面板已经显示复锁。

| 数据 | 记录与更新规则 |
| --- | --- |
| 命令状态 `status` | 新命令为 `pending`。后台可将待执行命令标为过期、撤销或被新命令替代。设备只能在权限与有效期内领取命令。 |
| 执行回执 `receipt_status` | 记录 `executed`、`failed` 或 `unconfirmed`。执行时刻与回传时刻分别保存。有证据表明在有效期内执行的命令可以在重连后补报；已撤销或被替代的命令保留原授权状态。 |
| 当前锁态 | 由设备或执行器最近一次观测提供。自动复锁会产生新的锁态与记录，原开锁回执仍可按命令编号查询。网页等候超时只表示本次查询未确认。 |

## 设计约束

- 后端以 SQLite 事务、条件更新和唯一约束处理授权消费、重放与指令状态；业务层统一提交事务，worker 启动不执行数据库迁移。
- 设备使用一个 Gunicorn worker，命令轮询与心跳独立运行，采集与模型操作串行化。每个设备维护独立持久状态，避免重启后重复执行。
- 共享协议通过同一 Python 包分发。生产仅使用 v3，客户端重启重新协商会话；v2 和实验算法保留为独立回归基线。
- 维护工具生成验收摘要，后端将摘要中的源码指纹与镜像内的构建指纹比对。管理员可以在「安全证据」查看当前版本的验收状态。
- 当前拓扑将后端与设备分开部署，未验证低内存树莓派上的全服务共机运行。

会话、私有媒体、密钥生命周期和密码协议限制见[安全基线](security.md)。执行重试与反馈语义见[设备运行契约](reference/device-protocol.md)，环境与检查命令见[开发指南](development.md)。
