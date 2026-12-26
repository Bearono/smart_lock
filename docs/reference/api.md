# HTTP API 参考

网页和 Android 通过同源 HTTPS 访问后台。住户使用密码管理个人资料和查看通行记录，管理员使用密码和 TOTP 管理住户、门和访客。日常刷脸通行由门口设备发起，独立于个人会话。JSON 请求体须为对象，默认大小上限为 8 MiB。

## 登录与会话

| 方法和路径 | 请求与结果 |
| --- | --- |
| `POST /api/register` | 提交 `username`、`password`，返回 201。新住户状态为 `pending`。用户名和模板名均限 1 至 80 个字符，UTF-8 编码后最多 242 字节，为设备上的模板文件名预留空间。 |
| `POST /api/login/pre` | 提交用户名和密码。已批准住户直接建立会话。管理员获得 `pre_token` 和 `totp_bound`，首次绑定还返回登记二维码。 |
| `POST /api/login/mfa/bind` | 管理员首次绑定时提交 `pre_token` 和六位 `code`，完成登记和登录。 |
| `POST /api/login/mfa/verify` | 已绑定的管理员提交 `pre_token` 和六位 `code` 完成登录。 |
| `GET /api/account/session` | 读取当前 `username` 和 `role`，供页面刷新时恢复身份。 |
| `POST /api/account/password` | 提交 `current_password` 和 `new_password`，管理员另需 `code`。成功后须重新登录。 |
| `POST /api/logout` | 撤销当前会话，清除浏览器 Cookie。 |

浏览器在完成登录的请求中设置 `X-SmartLock-Session: browser`。成功响应包含 `username`、`role` 和 `authenticated`。令牌写入 HttpOnly Cookie `smartlock_access`，生产环境要求 `Secure`、`SameSite=Strict`。使用 Cookie 身份执行写操作时，读取 `smartlock_csrf` Cookie 并将其值放入 `X-CSRF-TOKEN` 头。

非浏览器客户端省略会话头，登录响应将包含 `access_token`。后续请求使用 `Authorization: Bearer <access_token>`，遵循相同的审批和撤销规则。

新密码至少 12 个 Unicode 字符，UTF-8 编码后最多 72 字节，不能全为空白字符。管理员登录挑战有效期为五分钟，最多尝试五次。TOTP 的时间步为 30 秒，允许前后各一步，已消费过的验证码返回 401。错误响应中 `restart_login: true` 表示应重新提交用户名和密码。

## 住户与门权限

| 方法和路径 | 权限与作用 |
| --- | --- |
| `GET /api/resident/overview` | 住户查询每扇门的启用状态 `enabled`、门权限 `granted`、设备认证锁定状态 `locked`、已确认模板 `enrolled` 和登记状态。 |
| `POST /api/resident/enrollments` | 住户提交登记申请。首次可提交 `{}`，已分配或已有登记的门可指定 `device_id`。 |
| `POST /api/resident/enrollments/cancel` | 住户撤回本人的待处理申请，提交 `request_ref`。指定门的申请还须提交 `device_id`。 |
| `GET /api/resident/entries` | 查询与本人账户关联的通行事件。支持 `device_id`、`page`、`per_page`。 |
| `GET /api/admin/users` | 管理员按可选 `status` 查询账户。 |
| `GET /api/admin/users/pending` | 仅列出待审批账户。 |
| `POST /api/admin/users/{id}/approve` | 批准住户账户。管理员须另行授予门权限。 |
| `POST /api/admin/users/{id}/reject` | 驳回住户，撤销登录和旧门权限，关闭待处理登记和待执行命令。重新批准后须逐门重新授权。 |
| `GET /api/admin/users/{id}/devices` | 返回已授予的 `device_ids` 及有无受锁定的历史设备绑定 `has_locked_binding`。 |
| `PUT /api/admin/users/{id}/devices/{device_id}` | 提交布尔值 `granted`。授予要求账号已批准且门已启用。撤权与作废该用户在该门的待执行命令在同一事务完成。 |
| `GET /api/admin/enrollments` | 按可选 `user_id` 查看登记申请、设备及进度。 |
| `POST /api/admin/enrollments/decline` | 管理员退回待处理申请，提交 `user_id`、`request_ref` 和对应的 `device_id`（如有）。 |
| `POST /api/admin/enrollments/start` | 管理员现场核实身份后，提交 `user_id` 和 `device_id`，由门口设备采集并激活模板。 |
| `POST /api/admin/enrollments/import` | 提交同样两个字段，核验设备上已有的模板并关联账户。模板名称与账户不同可显式提供 `template_name`。 |
| `PUT /api/admin/devices/{device_id}/name` | 设置 1 至 60 字符的 `display_name`。 |

撤回和退回只适用于 `requested` 状态。未指定门的申请使用住户概览顶层的 `request_ref`，逐门申请使用对应门记录中的值。管理员从登记列表取值。请原样回传，收到 409 时刷新列表。关闭申请保留已有模板和门权限。

采集期间显示 `capturing`。设备已准备模板、后台尚未确认安装时显示 `activating`。管理员用原来的 `user_id`、`device_id` 和列表中的 `resume_attempt` 再次调用登记启动接口，确认同一轮激活。设备忙或网络中断时可以继续确认。设备明确报告暂存模板过期后，需重新采集。登记完成后仍须单独授权。

管理员可以通过 `GET /api/mfa/status` 查看自己的认证器和历史设备绑定。对于已有设备绑定的账户，`POST /api/mfa/admin/device/unlock` 接收 `target_username`，清零该账户的设备认证失败计数并解除绑定锁定，门权限保持原状。`POST /api/mfa/verify/totp` 用于验证认证器，绑定确认时可携带 `credential_id`。`POST /api/mfa/unbind/totp` 要求新的 `code`，解除绑定后旧会话及派生授权失效。

审批或驳回时可提交 `expected_status`，值为页面读取到的 `pending`、`approved` 或 `rejected`。状态不符时接口返回 409 和 `ACCOUNT_CHANGED`，客户端应刷新后再操作。重复提交相同决定不会再次撤权或修改审批时间。登记列表的 `user_id` 筛选须为单个正整数，格式无效时返回 400。

门权限和认证锁定独立。住户即使已获授权，设备认证被锁定时也无法通过，需联系管理员解锁。

## 门口通行与门锁状态

设备通过 `POST /api/device/entry/challenge` 发起一次入镜事件，挑战有效期为 20 秒。设备取得挑战后的新帧，再通过 `POST /api/device/entry/result` 提交匹配结果。两个接口均要求 v3 信封，响应绑定到原始请求。结果含 `attempt_id` 和 `nonce`。正常匹配还需模板名 `username`、模板版本 `revision`、相似度 `similarity`（至少 0.90）和活体分数 `liveness`（至少 0.80）。

后台核对账号审批、逐门授权、模板版本和设备状态。一次入镜最多产生一条命令。命令有效期为 30 秒。设备在时限内执行后，即使回执迟到，也可以凭原执行时间补报。同一门在五分钟内累计三次身份未知、活体失败、登记失效或权限不足，会生成一条 `ENTRY_DENIALS` 告警。同一时间窗口内按门去重。等待入镜期间的空画面不会逐帧生成事件。

| 方法和路径 | 权限与作用 |
| --- | --- |
| `GET /api/lock/commands/{id}` | 管理员可查指定命令。住户可查本人名下的非访客命令。 |
| `GET /api/lock/status` | 按 `device_id` 查询该门的目标状态、最近反馈及更新时间。住户须有该门权限。 |
| `GET /api/device/status` | 管理员可查所有设备，住户只见获授权设备。省略 `device_id` 返回列表，指定后返回单台设备。未启用的门返回 `enabled: false` 和 `is_online: false`。 |
| `GET /api/admin/entries` | 管理员查询所有通行事件和关联回执。支持 `device_id`、`page`、`per_page`。 |
| `GET /api/lock/history` | 管理员分页查询操作审计，可按 `device_id` 查看该门的授权、撤权和操作记录。 |
| `GET /api/admin/devices/{id}/demo` | 管理员读取设备的识别阶段、观测时间、执行模式和最近锁舌反馈。 |

单条命令的 `status` 记录命令生命周期。被撤销或被新命令替代时，状态保留为 `revoked` 或 `superseded`。当时发生的动作另记为 `receipt_status`、`reported_status` 和 `executed_at`，后台接收时刻为 `acknowledged_at`。无法证实时记录 `unconfirmed`。模拟执行使用 `execution_mode=SIMULATED`。

两个状态接口使用相同的服务器时间规则。`status` 是目标，`reported_status` 是有效心跳的锁舌反馈。`connection` 取 `ONLINE`、`OFFLINE`、`NEVER_SEEN`、`DISABLED` 或 `CLOCK_SKEW`（上报接收时间晚于当前服务器时间）。仅已启用、当前身份有心跳且接收时间距今 0 至 120 秒时 `is_online=true`。其他情况保留 `last_update`，锁舌、相机、执行器和执行模式均为 `UNKNOWN`，电量为 `null`。未上报的电量也为 `null`。只有管理员的设备状态查询包含 `ip_address`，离线时该值为空。

## 预览、快照与告警

以下接口均要求管理员会话。演示预览读取设备内存中的当前帧。手动拍照会单独保存一张加密快照。门口自动通行只保存事件元数据。

| 方法和路径 | 请求与结果 |
| --- | --- |
| `GET /api/admin/devices/{id}/preview` | 返回 JPEG。`X-Frame-Sequence` 是帧序号，`X-Captured-At` 为 Unix 时间戳（秒）。设备不可达或帧过期返回 503。 |
| `POST /api/video/capture` | 提交 `device_id`，确认本次新照片后返回快照信息。504 表示拍摄结果未知，可先查询已存快照。 |
| `GET /api/video/latest` | 按 `device_id` 查询最近的快照，返回 `snapshot`、`received_at`、`captured_at`。后者目前为 `null`。 |
| `GET /api/media/{filename}` | 在鉴权后解密并返回 JPEG，使用 Cookie 或 Bearer 令牌。 |
| `POST /api/snapshot/clear` | 在 `snapshot` 或 `snapshot_url` 中提交接口返回的私有快照路径。 |
| `GET /api/face/logs` | 查询识别记录。可按 `device_id`、`passed` 筛选，支持 `page` 和 `per_page`。 |
| `POST /api/trigger_alarm` | 管理员创建待处理告警并按配置安排邮件通知。可提交 `type`（1 至 50 个字符）和 `message`（最多 200 个字符）。 |
| `GET /api/alarms` | 按 `status`、`acknowledged`（`true` 或 `false`）、`device_id` 和 `email_status` 组合筛选，非法条件返回 400。每条告警包含从 0 开始的 `revision`。`page` 从 1 开始，`limit` 默认 10、上限 100。响应体为数组，响应头 `X-Total-Count` 给出符合条件的总条数。 |
| `PATCH /api/alarms/{id}` | 签收时提交 `{"action":"acknowledge","expected_revision":0}`，将 0 换成当前版本号。仅允许签收尚未签收的待处理告警。变更状态时单独提交 `status`（`pending`、`resolved` 或 `ignored`）。两种操作均可附 `note`（最多 200 个可打印字符）。 |
| `GET /api/alarms/{id}/history` | 按版本倒序返回 `items`（每次最多 10 条），含事件类型 `event`（签收为 `acknowledge`，状态变更为 `status`）、变更前后状态、版本、操作人、时间和备注。下一次传 `before=next_before`，游标为 `null` 时结束。 |
| `GET /api/admin/security/evidence` | 读取运行配置、计数和离线验收摘要。`operations` 仅返回[运行指标](../operations.md#值班检查)中的汇总数值，字段名省略 `smartlock_` 前缀。`verification_status` 为 `passed` 时，报告通过且源码指纹与当前镜像一致。 |

`preview` 与 `demo` 响应头中的 `X-Observation-TTL-Ms` 表示服务器检查时剩余的有效毫秒数。自设备采集起，画面有效期为 5 秒，锁舌反馈为 10 秒。浏览器扣减请求和解码耗时，同一画面或锁舌读数最多展示 3 秒。重复的帧序号和读数时间不会延长展示期限。

签收记录在 `acknowledged_by` 和 `acknowledged_at`。签收后仍计入待处理数，其他管理员也能处理。解决或忽略后保留签收信息。重新设为待处理时清空本轮签收与处理字段，原记录保留在历史中。升级前的处理记录仍为状态变更，不推断签收人。

客户端应一并提交 `expected_status` 和 `expected_revision`。版本冲突、重复签收或尝试签收已结束的告警返回 409 和 `ALARM_CHANGED`。旧客户端变更状态时可省略版本，但仅核对状态无法识别签收与重开。重复设置相同状态不追加记录。

告警处理与邮件投递相互独立。`email_attempts` 为已占用的尝试次数，`email_max_attempts` 为尝试上限，无投递记录时二者均为空。仅在等待重试时提供 `email_retry_at`（UTC）。可按 `pending`、`sending`、`failed`、`sent`、`disabled` 或 `untracked`（无投递记录）筛选邮件，筛选先于分页。`email_status` 为 `disabled` 表示入队时未配置邮件，`sent` 表示 SMTP 服务器接受了邮件。收件箱送达需要单独确认。

## 访客通行

| 方法和路径 | 请求与结果 |
| --- | --- |
| `POST /api/mfa/guest/create` | 管理员提交 `device_id`，可选 `guest_name`（最多 80 字符，留空按未命名处理）、`valid_hours`（1 至 168，默认 24）、`max_uses`（1 至 100，默认 1）。完整 `pass_code` 仅在创建时返回。 |
| `GET /api/mfa/guest/list` | 管理员查看凭证元数据及额度。 |
| `POST /api/mfa/guest/revoke/{id}` | 管理员撤销凭证、派生令牌和相关待执行命令。 |
| `POST /api/mfa/guest/verify` | 访客提交 `pass_code` 和本次 `exchange_id`，预留一次额度并获得 `device_id`、`unlock_token` 和可选的既有 `command_id`。 |
| `POST /api/lock/unlock-token/verify` | 提交 `device_id` 和 `unlock_token`。受理时创建一条门锁命令并返回 `command_id`。 |
| `POST /api/lock/command-status` | 使用同一组 `device_id` 和 `unlock_token` 查询原命令回执。 |

访客页为一次操作生成 16 个随机字节，编码为 32 个小写十六进制字符作为 `exchange_id`。遇到 429 按 `Retry-After` 等待。当前页面重试时使用原兑换编号，在访客码仍有效的前提下取回预留额度对应的令牌或已受理的命令。已过期且未消费的短期令牌可在同一次兑换中续领。刷新或关闭页面会丢失内存中的兑换编号，换用新编号将申请另一次额度。省略该字段的旧客户端没有这项重试保证。

访客命令最多有效 30 秒，且在访客授权到期时立即失效。提交结果不明确时，继续本次通行会优先用原令牌查询回执。令牌过期后仍可查询已受理的命令。查询结果包含命令编号 `id` 和设备编号 `device_id`。查询失败时保留原凭据，只有 404 响应明确给出 `NO_ACCEPTED_COMMAND` 或旧版等价消息时才继续原兑换流程。普通 404、回执缺失或设备编号不符时暂停提交。后台已通过 `UNLOCK_TOKEN_USED` 或旧版消息确认凭据用过后，本次操作只查询原回执。

## 设备通信与健康检查

设备请求 `POST /api/security/spake2/start` 并通过 `POST /api/security/spake2/confirm` 完成双向密钥确认，再使用 v3 信封发送以下请求。信封将设备身份、会话、端点、方法、时间与唯一请求编号绑定。字段编码由[共享协议库](../../packages/smartlock_protocol/README.md)维护。

| 方法和路径 | 业务内容 |
| --- | --- |
| `POST /api/device/heartbeat` | 设备上报电量、摄像头状态、锁状态、执行器能力和执行模式。缺少摄像头或锁读数时相应状态为 `UNKNOWN`。执行器异常或不可用时不得上报确定的锁状态。 |
| `POST /api/lock/sync` | 接收当前待执行命令。设备须核验响应与原请求的绑定。 |
| `POST /api/lock/ack` | 提交 `command_id`、`status`、`reported_status`、`execution_mode`，以及与结果对应的 `executed_at` 和 `failure_reason`。 |
| `POST /api/secure/upload` | 提交 Base64 编码的 `image`，后台校验图像、重新编码并加密保存。 |
| `GET /api/security/session/{session_id}` | 查询设备通信会话状态。有效会话返回设备编号和到期时间，失效会话返回 404。 |

后台对一条门锁回执作出处理决定后，响应会带回原 `command_id`、布尔值 `receipt_accepted` 和说明 `msg`。首次记录或重复提交相同回执时返回 200 和 `true`。回执内容无效、找不到该设备的命令或回执冲突时，分别返回 400、404 或 409 和 `false`。`receipt_accepted` 只表示后台是否收录回执，执行结果仍以 `receipt_status` 为准。

后台的 `GET /health/live` 表示进程已运行，`GET /health/ready` 检查数据库结构。设备服务另有就绪检查，覆盖设备模型和模板。门口采集、执行与断线对账见[设备运行契约](device-protocol.md)。证书、备份与维护命令见[部署手册](../../deploy/README.md)。

## 兼容接口

| 方法和路径 | 当前行为 |
| --- | --- |
| `GET /` | 直连 API 服务时返回服务名和运行状态。通过 Web 入口访问根路径会加载客户端。 |
| `POST /api/login` | 与 `POST /api/login/pre` 共用登录流程。 |
| `POST /api/mfa/bind/totp` | 已登录的管理员申请待确认的认证器凭证。已有有效绑定时拒绝重复申请。首次登录使用登录挑战中的二维码。 |
| `GET /video_feed` | API 返回 410。管理员使用已授权的预览或快照接口。 |
| `POST /api/upload_frame` | API 返回 401。设备通过 `POST /api/secure/upload` 上传加密快照。 |

## 失败与重试

| HTTP 状态 | 客户端处理 |
| --- | --- |
| 400、401、403 | 分别检查请求参数、会话或凭证、角色或逐门授权。登录挑战应同时读取 `restart_login`。 |
| 409 | 读取 `msg` 区分状态冲突。登记进行中时查询登记状态。访客操作若已受理，可用原令牌查询命令。 |
| 429 | 按响应中的 `Retry-After` 等待，同一次访客操作沿用原兑换编号。 |
| 502、503、504 | 分别检查设备回复、设备与服务就绪状态、请求超时。拍照超时后先查询最近快照，开门请求超时后先查原命令。 |
