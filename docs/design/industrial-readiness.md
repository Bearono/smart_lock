# 门序的工程对标与验收边界

适用范围为一台工作站、按门登记的树莓派终端和 ARM64 模拟锁。先看门禁控制器如何划分职责，再用设备平台、身份系统和运维工具的公开实现交叉检查。选取能落到代码、测试或现场核验步骤的资料。社区门禁项目提供架构样本，不能据此推断其通过了商业门锁认证。

## 一次通行可以证明什么

| 核验点 | 参考实现与设计取舍 | 本仓库中的证据 |
| --- | --- | --- |
| 门与设备身份 | [Leosac](https://github.com/leosac/access-control) 在嵌入式 Linux 上处理门禁，[Doorbot](https://github.com/makeitlabs/doorbot) 使用集中权限清单，[Prismo](https://github.com/nu31hackerspace/prismo) 展示另一类独立门控器。门序让设备负责现场采样，服务端按门核验授权，锁具单独反馈。 | [通行服务](../../apps/api/app/entry_flow.py)与[自动通行回归](../../apps/api/tests/test_automatic_entry.py)覆盖同次入镜、拒绝和撤权。网络中断时不新签发通行授权。 |
| 临时授权 | [OpenFGA 条件授权](https://openfga.dev/docs/modeling/conditions) 将授权关系与有效期共同纳入判断。访客兑换和实际消费分开核验，检查签发人、目标门、期限和剩余次数。 | [授权回归](../../apps/api/tests/test_auth_flow.py)覆盖并发兑换、响应丢失、过期和跨门拒绝。 |
| 命令与观察 | [AWS Device Shadow](https://docs.aws.amazon.com/iot/latest/developerguide/device-shadow-document.html) 和 [Azure Device Twins](https://learn.microsoft.com/en-us/azure/iot-hub/iot-hub-devguide-device-twins) 区分期望值与设备报告。[ESPHome](https://esphome.io/components/lock/template/) 说明了乐观更新的语义。门序分别保存目标、命令回执和心跳读数。 | [接口契约](../reference/api.md)区分 `status` 与 `reported_status`。[模拟器测试](../../apps/api/tests/test_lock_simulator.py)核验复锁后仍能找回之前的执行结果。 |
| 连接与部件 | [Home Assistant 可用性规则](https://contributors.home-assistant.io/core/quality-scale/entity-unavailable/)区分失联和单项未知，[ThingsBoard 连接状态](https://thingsboard.io/docs/user-guide/connectivity-status/)区分设备活跃和传输会话。 | [设备模型](../../apps/api/app/models.py)按服务端接收时间判定 120 秒窗口。离线、未启用、未来时间和从未上报都不能证明锁舌当前位置。在线设备可能仍有相机或执行器故障。 |
| 故障反馈 | [Home Assistant 锁实体](https://contributors.home-assistant.io/core/entities/lock/)包含卡滞等状态。门序保留执行失败原因，模拟锁反馈与实体硬件确认分开。 | [执行契约](../reference/device-protocol.md)与[重启恢复测试](../../apps/api/tests/test_stack_recovery.py)核验超时、重试和复锁。单次解锁回执无法证明门扇已经打开或有人通过。 |

### 实况中断时

[设备影子时间戳](https://docs.aws.amazon.com/iot/latest/developerguide/device-shadow-document.html)可用来判断读数是否过期。门序在服务端计算每条观测的剩余时间，浏览器使用[单调时钟](https://developer.mozilla.org/en-US/docs/Web/API/Performance_API/High_precision_timing)扣除请求耗时。相机和锁舌各有独立计时器。图片必须先[解码成功](https://developer.mozilla.org/en-US/docs/Web/API/HTMLImageElement/decode)才展示。损坏帧、卡住的请求和重复上报不能让旧画面一直停留。切到后台会清空画面，回到前台再获取。

## 管理员如何复核异常

| 场景 | 设计依据 | 操作与预期 |
| --- | --- | --- |
| 多门巡检 | [WCAG 状态消息](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html)强调辅助技术可以在焦点不移动时感知变化。 | 在「设备」按名称或编号搜索，再选「需关注」。异常以文字给出原因，匹配数使用状态区域。在线和需关注允许重叠，停用设备仅计入全部。切回前台需重新获取状态。见[浏览器验收](../../apps/web/tests/browser/acceptance.cjs)。 |
| 报警处理 | [ThingsBoard 报警模型](https://thingsboard.io/docs/user-guide/alarms/)区分人员确认与异常解除。[Keycloak 管理事件](https://www.keycloak.org/docs/latest/server_admin/index.html)提供按操作追溯的思路。 | 设备卡片进入「报警」，按设备编号、处理状态、签收情况和邮件投递状态筛选。管理员可先签收再现场核查。签收不会从待办中移除报警。重开保留此前记录。「已解决」仅表示人工处置结论，邮件状态和设备读数各自独立。处理记录参考 [Grafana 报警状态历史](https://grafana.com/docs/grafana/latest/alerting/monitor-status/view-alert-state-history/)，按版本倒序保留每轮签收、解决和重开。 |
| 两人同时操作 | 采用版本号识别同一报警从待处理变为已解决后又重开的情况。 | [并发与回滚测试](../../apps/api/tests/test_operations.py)验证只有一次更新成功，旧页面收到 409。记录写入失败时状态回滚。历史按版本倒序翻页。数据库管理员仍能修改数据，记录不具备外部防篡改保证。 |
| 投递与隐私 | [OWASP 日志指南](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)建议留存操作上下文并排除敏感数据。[EMQX 队列设计](https://docs.emqx.com/en/emqx/latest/develop/design/inflight-window-and-message-queue.html)提示应区分等待与在途消息。 | [投递服务](../../apps/api/app/notifications.py)采用数据库队列、限时租约和最多五次尝试。详情展示已使用的尝试次数和计划重试时间。等待发送与发送中的租约分开解释，日志保留报警编号、尝试次数和异常类型。邮件服务可能重复投递。备注可以被管理员读取，禁止填写口令、验证码、人脸数据或个人联系方式。 |

## 在隔离环境复验

先按[开发指南](../development.md)安装开发依赖与共享协议包。使用支持 [Compose 配置覆盖](https://docs.docker.com/reference/compose-file/merge/)的本机 Docker 环境，模拟器需要 ARM64 主机或相应仿真支持。

```sh
python manage.py verify --output releases/verification
python manage.py verify-docker --verification releases/verification
```

[容器验收工具](../../tools/verify_docker.py)按发布清单复制源码，核对每个文件的摘要，构建 API、Web、门口设备和模拟锁。构建完成后才在临时目录生成测试证书与凭据。验收采用[独立项目名](https://docs.docker.com/compose/how-tos/project-name/)和[服务就绪检查](https://docs.docker.com/compose/how-tos/startup-order/)，通过随机回环端口访问，不接入现有数据卷或实体摄像头。

每次验收单独输出到 `releases/docker-review/` 下的随机目录。检查 `tls-stack.json`、`simulator.json` 和最后生成的 `passed.json`，并将源码摘要与软件验收结果核对。省略 `--verification` 时还会确认缺少软件验收记录的部署能准确显示该情况。首次构建需要下载公开依赖并编译 dlib。正常退出时清理本轮测试资源，Docker 可以复用构建缓存。

## 单机运行验收

[运行与恢复手册](../operations.md)给出阈值、命令和失败处理。管理员可在「安全证据」检查连接、报警、投递和命令回执。机器采集复用同一组聚合查询。并发回归、留存和恢复演练纳入软件验收，HTTPS 容器检查另行验证日志脱敏和停写后恢复。保留目标环境的独立验收结果。

## 上线前仍需收集的证据

1. **门与人身安全**　由现场专业人员核对锁具、门磁、紧急疏散和失电行为，记录断网、断电、卡滞和恢复时的真实反馈。当前模拟器只能验证软件命令和回执。
2. **识别准确性**　按现场设备、光照、距离和人群分组记录样本数、错误接受、错误拒绝和延迟分布。独立评估活体检测。现有合成画面与历史少量样本不足以给出误识率。
3. **隐私和保留期限**　参考 [Frigate 录像保留策略](https://docs.frigate.video/configuration/record/)分别制定快照、处理记录、导出文件和备份的留存、访问和删除规则。现阶段没有覆盖所有副本的自动清理机制。
4. **升级和回退**　依据 [Mender 回退流程](https://docs.mender.io/artifact-creation/state-scripts)检查持久化变更与失败恢复。现有[备份与迁移测试](../../apps/api/tests/test_schema_migration.py)覆盖 SQLite，仍需在目标终端进行断电升级和恢复计时。
5. **长期运行**　参考 [Prometheus 指标设计](https://prometheus.io/docs/practices/instrumentation/)已实现固定名称的回执延迟、故障和队列积压指标，避免用人名和请求编号作标签。在目标并发下验证数据库争用、存储增长、告警送达及值班响应。当前尚无长稳或容量承诺。
6. **独立评估**　对照 [NISTIR 8259A](https://csrc.nist.gov/pubs/ir/8259/a/final)复核设备标识、配置、数据保护、接口访问、更新和状态感知。结合[安全基线](../security.md)安排独立审查。此表不构成符合性声明。
