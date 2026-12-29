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

## 完整软件候选包

先按[开发指南](development.md)安装 Python 依赖、Node.js 24、Chromium 和 WebKit，启动 Docker，按 [Android 构建指南](../apps/android/README.md)准备 JDK、SDK 和两个测试 JAR。要求当前 Docker 能运行 Linux ARM64 镜像。为每次复验选择新的输出目录。

```sh
python manage.py verify-release --output releases/candidate \
  --jdk "$JAVA_HOME" --sdk "$ANDROID_HOME" \
  --junit "$JUNIT_JAR" --hamcrest "$HAMCREST_JAR"
python manage.py verify-release --check releases/candidate/delivery
```

1. 只复制交付清单里的源码到临时目录。先核对构建输入，再执行独立的 npm 安装、npm 审计和 OSV 批量查询。联网审计会发送公开包名和版本。Python 沿用调用者准备的环境，协议包从快照加载。离线复查无需安装 SDK 或访问网络。
2. 同一份源码依次运行软件验收、设备测试、JVM 测试和 Android 调试包构建。浏览器覆盖 Chromium、WebKit 和真实 HTTP 交互。两次 Docker 验收分别模拟未挂载和已挂载验收报告。并行运行 8 路、310 秒的临时 SQLite 压测。每路至少续期一次，每类请求 p95 不超过 500 毫秒。主机负载可能影响数据，在指定验收机器上复测。
3. 全部通过并复核原工作区摘要之后，才发布 `delivery/`。其中有源码 ZIP、调试 APK、[CycloneDX 1.6](https://cyclonedx.org/docs/1.6/json/) 清单、审计结果、容器和运维报告。原始日志、浏览器截图、软件验收目录保留在外层供内部排查。生产镜像只挂载 `verification/public`，如需更换报告目录，配置 `SMART_LOCK_VERIFICATION_DIR` 指向 `verification`。
4. 通过独立可信渠道保管命令末尾的 `evidence.json` SHA-256 和发布人记录。接收方先确认该摘要来源，再用可信版本的 `--check` 复算文件、源码和验收结果。可追加 `--expected-sha256 "$EVIDENCE_SHA256"`，在读取清单内容前比对独立保存的摘要。未提供该参数时只校验包内一致性。摘要不能证明发布人身份。调试 APK 不能替代受控的正式签名和升级验证。

清单覆盖直接声明的固定版本 Python 包、npm 锁文件、基础镜像和 Actions 提交。系统包、未列明的传递依赖、硬件库、JDK、模型和实际运行时文件仍需单独核查。按 [Docker 镜像固定建议](https://docs.docker.com/build/building/best-practices/#pin-base-image-versions)和 [GitHub 工作流安全建议](https://docs.github.com/en/actions/reference/security/secure-use)更新固定摘要时，先复核来源、版本和多架构支持，再重跑两个架构的 CI。固定摘要后仍需主动引入补丁。

## 值班检查

Gunicorn 在只读容器和 Pi 服务中关闭了未使用的[控制套接字](https://gunicorn.org/reference/settings/#control-socket-disable)，进程生命周期由 Compose 或 systemd 管理。容器验收分别检查业务响应和服务日志。启动、重启或关闭时有警告或错误，即使就绪探针通过也要排查。

- 生产版在 API、就绪探针和运维命令中校验两把密钥与数据库的绑定。开发配置无法使用已绑定的生产库，即使两把密钥正确也不能解除恢复隔离。绑定记录和迁移标记缺一时，先从已验证的备份恢复。密钥错误或恢复隔离时应检查配置与审计记录，禁止重新初始化以绕过隔离。每条 SQLite 连接启用外键和安全删除。数据库锁竞争或连接池超时返回 503 和 `Retry-After`。遇到容量耗尽，先确认剩余空间与日志增长，停止非必要写入，禁止手工删除数据库日志。复验启动、外键、业务状态与中断前后的审计记录。写请求遇到不确定结果，先查原请求和执行回执，避免重复下发。
- Web、API 与可选通知进程按 [Docker 重启策略](https://docs.docker.com/engine/containers/start-containers-automatically/)设置异常退出最多重试 5 次。迁移任务不会自动重试。主机重启后按部署流程启动并验证服务。单纯出现 `unhealthy` 不会触发该重启策略，需外部监测和处置。
- 通知进程检查本地 SMTP 配置后再领取任务。每次完成轮询或单条投递尝试后更新容器内心跳，超过 90 秒或时钟异常时探测失败。心跳反映队列进度，投递成功率需另外核对。未配置邮件的部署仍需有人值守站内报警。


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

## 离线换钥与灾难恢复

生产环境首次升级时，先用原有两把密钥离线执行 `init-db`，验证存量凭据和图片后建立绑定。旧库缺少绑定时无法凭空辨别原 JWT 密钥，空库还无法辨别原应用密钥，务必先查验独立保管的部署记录。升级前的旧归档应先在隔离副本中迁移、核对并重新备份。禁止在运行中的库上直接换文件。

| 情形 | 操作模式 | 恢复后的授权 |
| --- | --- | --- |
| 计划停写，有证据确认是最新完整备份，两把旧密钥都可信 | `maintenance` | 保留密码、已启用的 TOTP、设备登记、门权限与投递队列。核对在途邮件是否可能重复。 |
| 使用较早的备份，或无法确认备份后的授权变化 | `recovery` | 旧密码失效，认证器和设备禁用，清空逐门授权，失效人脸登记，停止未完成的邮件投递。服务进入隔离，需逐人核验身份和权限。 |

两种模式均轮换应用和 JWT 密钥，撤销登录、挑战、待执行命令、通行尝试、未用令牌和访客码，并将门端反馈标为未知。旧备份及旧卷不会被更改。已到达执行器的命令无法通过恢复撤回。若有泄露风险，隔离受影响的主机并按应急流程更换关联的设备口令和外围凭据，不能只重新加密旧内容。

以下以灾难恢复为例，在工作站停写、来源可信、归档已通过前述复验后执行。新密钥只生成一次，备份件和密钥分别保存。确保归档目录只允许授权人员访问，容器 UID 10001 对备份目录可写。新钥目录保持 0700 权限，分别只读挂载两个文件，避免 Linux 下容器用户无法进入私有目录。工作空间需能容纳原库、事务日志、归档和复验副本。

```sh
python deploy/init_secrets.py --directory deploy/secrets/next
docker compose run --rm --no-deps -T \
  -v "$PWD/deploy/backups:/backups" \
  -v "$PWD/deploy/secrets/next/app_key:/run/next/app_key:ro" \
  -v "$PWD/deploy/secrets/next/jwt_key:/run/next/jwt_key:ro" \
  init python /app/backup.py rotate /backups/release.zip --mode recovery \
  --next-secrets /run/next --output /backups/recovered.zip
```

仅接受停写后的当前结构单库归档。若有 WAL、日志、遗留媒体或其他文件，先查明来源并在隔离副本中完成正常关闭和迁移，切勿直接删除。换钥完成后，工具用新密钥重新解包、检查外键和完整性、解密全部凭据与图片、核对数量，全部成功才创建目标文件。若目标已存在则停止。

选用新的专用卷名，先检查其未被其他服务使用。下面的环境变量仅对当前终端生效。首次安装仍挂载旧钥，通过一次性的文件路径覆盖读取新钥。安装只允许空卷，并校验归档内最后一条切换记录与所选模式一致。

```sh
export SMART_LOCK_DATA_VOLUME=smart-lock-recovered-001
docker compose run --rm --no-deps -T \
  -v "$PWD/deploy/backups:/backups:ro" \
  -v "$PWD/deploy/secrets/next/app_key:/run/next/app_key:ro" \
  -v "$PWD/deploy/secrets/next/jwt_key:/run/next/jwt_key:ro" \
  -e SECRET_KEY_FILE=/run/next/app_key -e JWT_SECRET_KEY_FILE=/run/next/jwt_key \
  init python /app/backup.py install /backups/recovered.zip --mode recovery
```

安装通过后，把新卷名写入受控的部署环境或根目录本机 `.env`，由凭据管理流程将新钥成对切换到 `deploy/secrets/app_key`、`deploy/secrets/jwt_key`。保持旧卷和旧钥隔离。对照 `docker volume inspect "$SMART_LOCK_DATA_VOLUME"` 核对卷名与部署项目，并确认全部进程都使用同一配置。禁止打印含邮件密码的完整 Compose 配置。重建容器以重新加载挂载。

```sh
docker compose run --rm --no-deps -T -v "$PWD/deploy/backups:/backups:ro" init python /app/backup.py verify /backups/recovered.zip
docker compose run --rm --no-deps init flask --app run recover-account --username ADMIN_NAME --reset-totp
docker compose run --rm --no-deps init flask --app run release-recovery --reviewed
```

第一步切换新密钥后应再用新钥运行归档复验。第二步只对已独立核实、仍获批准的管理员交互设置新口令，也可用 `create-admin` 创建新的管理员。最后一条命令只在完成离线复核后执行。隔离期间 `/health/live` 正常，`/health/ready` 和业务 API 返回 503。解除隔离会记录审计事件，旧账号、逐门授权与设备不会自动恢复。重新登记设备时使用独立新口令，重新确认每位住户当前是否获批，再逐人重置、授权和录入。计划换钥将两处模式都改成 `maintenance`，跳过账号重置及解除隔离。

若切换失败，保持业务隔离，核对新卷、钥匙和归档摘要，重新创建空卷复验。只有未接收任何新写入、授权状态仍可信的计划切换才允许整体回退原卷和原密钥。存在灾难恢复、旧密钥泄露或新写入时，应先核对差异，避免恢复已撤销的权限。
