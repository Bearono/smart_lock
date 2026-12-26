# 单机运行与恢复手册

适用于工作站上的 SQLite、Web、API 与可选的邮件工作进程。现场通行与紧急处置沿用现场批准的预案。此处的演练全部使用隔离数据。

## 发布前怎样复验

先按[开发指南](development.md)准备环境。仓库根目录执行以下命令。

```sh
python manage.py verify --output releases/verification
python manage.py verify-browser
python manage.py verify-docker --verification releases/verification
python -B -W error manage.py verify-operations --workers 8 --seconds 310 --p95-ms 500 > releases/operations.json
```

- `verify` 包含 4 个线程、6 秒的运维回归。检查 `operations.log` 中的 `passed`、各类请求的耗时和恢复结果。报告与源码在验收前后分别计算摘要。验收失败或日志被修改后，打包器会拒绝发布。CI 的后端作业另跑 15 秒并保留 `operations-review`。
- 最后一条命令是加长复验，跨过设备会话的续期点。先检查进程退出码，再检查 `passed`、`source_digest` 与本次软件验收一致。可选 2 至 12 个线程、3 至 86400 秒。时间越长，临时数据库、备份与恢复副本占用的磁盘越大。长跑前预估可用空间。
- [并发测试](../apps/api/tests/operations_load.py)在同一进程使用独立 Flask 客户端、每线程一台模拟设备和一条报警，共用一个临时 SQLite 文件。设备完成协议握手，后台使用预置的测试管理员会话。每轮提交加密心跳、核对设备状态、轮流签收、解决、重开报警，回读历史和列表，每五轮查询一次运行概况。登录、代理和 TLS 另由容器验收覆盖。
- 计时从调用 WSGI 到收到响应，按毫秒向上取整，用最近秩计算 p50、p95 和 p99。每种请求的 p95 都必须不高于设定上限，默认 1000 毫秒。每个线程至少完成一轮签收、解决和重开。任何非预期响应、状态偏差、恢复错误或源码漂移均导致失败。吞吐量包含客户端准备和校验开销。默认上限用于发现明显回归，现场响应目标应根据实际设备和业务另定。
- [恢复演练](../apps/api/tests/verify_operations.py)包含媒体留存预览、定量删除及复查。停写后复核数据库内容、加密凭据、快照、已退出会话和报警版本。损坏清单必须被拒绝且目标目录保持为空，错误存储密钥必须被拒绝。程序不连接真实门锁、邮箱或现有数据库。

## 值班检查

管理员进入「安全证据」查看「运行概况」。页面前台每 30 秒刷新，切回时重新请求。读取失败时先核对采集状态。各项查询在相邻时间执行，并发写入时计数可能短暂变化。设备连接按服务端最近 120 秒的心跳判断，在线设备也可能存在部件故障。

工作站可用 `docker compose exec -T backend flask --app run ops-metrics` 读取同源数据。输出为 [Prometheus 文本格式](https://prometheus.io/docs/instrumenting/exposition_formats/)的瞬时值，采用固定名称，不含人员、设备、请求或租约标识。下例供已部署 [node_exporter 文本采集器](https://github.com/prometheus/node_exporter#textfile-collector)的单机环境使用。把 `METRICS_DIR` 设为当前部署专用的目录，限制写入权限，并让采集器可读。以 60 秒为例，由现有调度器在仓库根目录执行。

```sh
set -eu
: "${METRICS_DIR:?Set the node_exporter textfile directory}"
temporary=$(mktemp "$METRICS_DIR/menxu.XXXXXX")
trap 'rm -f "$temporary"' EXIT
docker compose exec -T backend flask --app run ops-metrics > "$temporary"
grep -q '^smartlock_observation_timestamp_seconds ' "$temporary"
chmod 0640 "$temporary"
mv "$temporary" "$METRICS_DIR/menxu.prom"
```

| 核对信号 | 异常时的第一步 |
| --- | --- |
| `absent(smartlock_observation_timestamp_seconds)` 或 `time() - smartlock_observation_timestamp_seconds > 180` | 检查导出任务、时钟和采集器权限。陈旧文件不能说明服务仍正常。多实例采集应按目标分别检查缺失。 |
| `smartlock_devices_offline`、`smartlock_devices_clock_skew`、`smartlock_devices_never_seen` | 在「设备」按需关注筛选，核对网络、时钟、设备启用状态及心跳。复核锁舌反馈。 |
| `smartlock_alarms_unacknowledged` 和 `smartlock_oldest_pending_alarm_age_seconds` | 在「异常提醒」查看待处理和未签收报警。最早等待时长包括已签收的待处理项。 |
| `smartlock_mail_ready` 持续上升，或 `smartlock_mail_abandoned` 大于零 | 核对通知进程、SMTP 连接和租约。等待退避、发送中、租约超时可重试分开计数。最终尝试超时计为失败。`mail_failed` 包含历史保留项，核对增量和投递详情。 |
| `smartlock_commands_overdue` 或 `smartlock_receipt_errors_5m` 大于零 | 核对最近事件、设备连接和执行器反馈。过期未更新只说明数据库仍保留待处理状态。先现场核实，避免重复下发。 |
| `smartlock_max_receipt_delay_5m_seconds` | 过去五分钟从服务端签发到收到回执的最长非负耗时。结合 `smartlock_receipts_5m` 判断是否有样本，包括撤权后的迟到回执。 |

按 [Google SRE 的监控建议](https://sre.google/sre-book/monitoring-distributed-systems/)同时观察请求量、延迟、错误与资源占用。生产镜像的代理及应用访问日志记录响应状态和耗时，代理单位为秒，Gunicorn 为微秒。两层各记一次，统计入口请求时只取代理。另查主机剩余磁盘空间、容器重启次数和内存。错误日志可能含诊断上下文，限制读取并在分享前复核。未安装外部监控时，主动通知、留存和接班确认需另行配置。

## 隐私留存

先按现场规则分别确定快照、通行记录、报警、访客和备份的期限。下面的 30 天只演示查询方式。按 [OWASP 日志指南](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html)限制日志和备份访问。

```sh
docker compose exec -T backend flask --app run audit-retention --older-than-days 30
docker compose exec -T backend flask --app run prune-media --older-than-days 30 --limit 100
```

第一条仅输出分类计数。访客按有效期结束时间计算，文件孤本按修改时间计算，其他记录按发生或创建时间计算。`--fail-on-overdue` 在任一类别超过统一筛查期限时返回非零。另行检查无时间记录 `undated` 和旧目录中的数据库副本 `legacy_copies`。多种保留策略并存时按类别解读。

第二条只预览一批快照。经现场确认后在维护窗口停写，在同一命令追加 `--apply` 才会删除。再次预览并检查旧目录。清理保留报警和识别记录，移除对应的私有图片链接。发现可疑路径或内容冲突时先人工核实。文件系统与数据库分两步提交，中断后应复查孤本。此操作不覆盖 Pi 模板、日志正文、导出、数据库空闲页或备份副本。恢复旧备份时先重新执行留存与撤权核对。

## 恢复与回退

按[部署指南](../deploy/README.md#升级备份与恢复)停止所有写入方并备份同一时点的工作站、设备、模拟器与凭据。只有来源可信、独立保存的摘要核验无误的归档才能进入以下流程。ZIP 内清单仅用于检测损坏。用与备份匹配的镜像和密钥执行下列只读演练。

```sh
docker compose run --rm -T --no-deps -v "$PWD/deploy/backups:/backups:ro" init python /app/backup.py verify /backups/release.zip
```

1. 预留足够的临时空间，容器默认使用内存临时目录。命令解压到临时副本，通过 [SQLite 完整性和外键检查](https://www.sqlite.org/pragma.html#pragma_foreign_key_check)，以只读方式打开当前结构，逐条验证已存储的 MFA 凭据、设备口令和快照。退出时移除副本。空表无法证明密钥匹配，JWT、设备账本、Pi 模板和外部证书要独立核对。
2. 对比备份时登记的数量、恢复点时间、`restore_seconds` 和含读取检查的 `total_seconds`。依照 [AWS 恢复演练建议](https://docs.aws.amazon.com/wellarchitected/latest/reliability-pillar/rel_backing_up_data_periodic_recovery_testing_data.html)，另计从中断到现场服务恢复的全程耗时和实际数据损失。临时副本耗时只覆盖其中一部分。
3. 任一检查失败则保留原卷、旧镜像和备份，不切换流量。旧结构先在匹配版本复验，再将副本迁移到当前版本。迁移失败，用旧镜像、匹配的密钥和迁移前恢复点在新空卷重建。避免旧程序直接打开部分迁移的数据库。
4. 在隔离环境核对备份后的撤权、停用、密钥轮换和待执行命令。确认旧凭证无法使用、已执行命令不会重复、锁具反馈正确，再由现场负责人恢复服务。记录操作人、恢复点、耗时、差异与处置结果，避免把任何凭据写入记录。
