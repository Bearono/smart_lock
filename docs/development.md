# 开发与工程约定

本项目采用单仓库、五个可部署组件和一个共享协议库。组件路径、入口和依赖文件由根目录 `workspace.toml` 声明；`manage.py` 统一调用组件现有工具。

## 环境

- 开发与验收：Python 3.12；统一安装根目录 `requirements-dev.txt`，包含 API 锁定依赖、静态检查及离线 wheel 检查工具。运行镜像仍只安装各组件运行依赖。
- 前端：Node.js 24，使用 `npm ci`。
- Android：JDK 17+、SDK Platform 36、Build Tools 36.0.0；命令行构建无需 Android Studio。
- 原生 Pi：使用系统兼容的 Python、Picamera2/OpenCV 和 `requirements.pi.txt`，不要用通用 pip 包替换系统相机库。
- 容器：Docker Compose v2；ARM64 模拟器需要对应架构或显式配置的仿真支持。

从仓库根目录创建并激活虚拟环境后：

```sh
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps ./packages/smartlock_protocol
npm --prefix apps/web ci
python manage.py check
```

API 的快照和登录二维码已改用 OpenCV，无需安装 Pillow。快照在解码前使用 `imagesize` 检查尺寸，最多接受 400 万像素的 JPEG 或 PNG。升级时按上面的命令更新开发环境，独立 API 环境重新安装 `apps/api/requirements.txt`，容器部署需重建镜像。原生 Pi 继续使用系统相机栈。

本次升级新增共享 HTTP 工具，API 和设备环境都需重新安装本仓库的 `smartlock-protocol` 3.0.1。已有数据库增加门锁轮询、通行记录和告警列表索引。Compose 启动时会执行 `init-db`。单独部署时先停止写入并备份，再从 `apps/api` 执行 `python -m flask --app run init-db`。设备账本和模拟器在启动时自动补齐索引。

## 模块与变更

模块职责和依赖方向见[系统架构](architecture.md)。前端边界由 ESLint 检查，Python/Android 和目录边界由仓库检查维护。软件验收会将 Python 测试警告和 ESLint 警告视为失败。

接口或数据模型变更应同步更新契约、调用方和回归测试。数据库迁移通过维护命令执行，升级步骤与回滚要求写入版本说明。

## 验证分层

| 层           | 命令或入口                                                   | 证明范围                                                   |
| ------------ | ------------------------------------------------------------ | ---------------------------------------------------------- |
| 仓库约束     | `python manage.py check`                                     | 组件、依赖边界、链接和产物隔离                             |
| 容器配置     | `python manage.py check-compose` | 解析 9 种组合，检查挂载、网络、数据卷和镜像构建路径，无需启动容器 |
| 隔离容器验收 | `python manage.py verify-docker` | 四个镜像、设备离线测试、临时 HTTPS 服务和 ARM64 模拟锁，见[隔离验收](design/industrial-readiness.md) |
| 通用软件验收 | `python manage.py verify`                                    | 仓库约束、Python 静态检查与格式、协议 wheel、API 回归、运维演练、Web 单测与构建检查 |
| 单机运维 | `python manage.py verify-operations` | [并发、留存与恢复检查](operations.md)，默认使用临时 SQLite 运行 6 秒负载 |
| 浏览器       | `python manage.py verify-browser`      | 临时生产构建、Chromium、WebKit、控制台、模拟锁与真实 HTTP 集成                             |
| Android      | `python manage.py android-test --jdk <JDK>`、`android-build` | 主应用 JVM 回归与 APK 构建，均启用 `-Xlint:all -Werror`                                 |
| 设备镜像     | CI 的 amd64/arm64 检查                                       | 架构、导入、模型边界与设备测试                             |
| 实机         | [验证说明](acceptance.md)                                    | 真相机、真人、手机与模拟锁执行                             |

软件夹具、容器和实机结果分别记录，CI 结论对应具体提交。行为变更应有能够发现回归的用例；算法阈值调整需要独立评估和记录。

独立调试界面由 Web 工具链运行浏览器回归：`npm --prefix apps/web run test:device-console` 检查相机控制台，`npm --prefix apps/web run test:lock-simulator` 检查模拟锁面板。两者仅使用隔离夹具，不操作在线设备。

## 文件与配置

- 文件编码 UTF-8；通用文本 LF，Windows cmd/bat 使用 CRLF。Python/Java 使用四空格，Web 与配置使用两空格；Python 统一使用 Ruff，前端统一使用 Prettier。
- 当前文档使用稳定的小写文件名；不保留阶段计划和重复报告，历史通过 Git 追溯。
- 正文网址使用显式 Markdown 链接，配置值使用行内代码；文档变更需核对 GitHub 渲染后的标题、表格、代码块和链接，格式化与链接路径检查不能替代排版检查。
- 数据库、私钥、模板、采集照片、SDK、虚拟环境和构建产物放入被忽略目录。
- `outputs` 用于本机调试证据，`releases` 用于已验证产物，`instance` 用于本机运行状态。
- 配置通过环境变量和显式文件路径注入，不把个人路径、账号或密钥提交到示例。
- 根目录只保留一个默认入口 [compose.yaml](../compose.yaml)。可选配置按[组合说明](../deploy/compose/README.md)放入 `deploy/compose/`。镜像和网关分别放入 `deploy/docker/`、`deploy/nginx/`。
- 现场部署命令放入 `deploy/`，仓库检查、验收和打包脚本放入 [tools/](../tools/README.md)。日常操作优先使用 `manage.py`，新增发布文件要同步更新 [打包清单](../tools/package_release.py)。
- 移除失效入口和未使用实现；保留共享协议所需的教学基线与回归。

## 发布

1. 在选定提交上完成检查并确认 CI 通过，核对版本号和安装签名。
2. 按 [Android 构建指南](../apps/android/README.md)生成分发 APK，保留 `build-evidence.json`。核对应用 ID、递增的版本号、与已发布包一致的签名证书，以及 APK 的 SHA-256。
3. 创建版本标签和 GitHub Release，上传分发 APK、校验文件及脱敏构建信息。常规 CI 生成独立应用 ID 的开发包。手动[分发构建工作流](../.github/workflows/android-release.yml)生成签名附件，发布者仍需将附件上传到对应 Release。
4. 版本说明列出变更、Android 要求、服务地址与证书配置、验证结果和升级条件。不得上传签名私钥、设备口令、个人照片或数据库。
5. 发布后用未登录会话下载附件并核对 SHA-256，更新首页下载链接。

如需包含软件检查证据的独立源码包：

```sh
python manage.py verify --output releases/verification
python manage.py package releases/smartlock-source.zip --verification releases/verification
```

验收开始、失败和通过时都会更新 `public/security-report.json`。每轮的完整结果和原始日志保存在输出目录的 `runs/<运行编号>/` 下。同一输出目录一次只允许一个验收进程。

打包时使用对应的验收目录和全新的 ZIP 文件名。源码指纹包含仓库文档，验收后修改文档也要重新运行 `verify`。打包器复核源码和日志摘要，回读 ZIP 后写出配套的 `.sha256` 文件。ZIP 的 `verification/` 目录提供结构化报告和日志摘要，原始日志留在本机。GitHub 自动生成的标签源码归档只包含该标签的仓库文件。

贡献流程见 [CONTRIBUTING](../.github/CONTRIBUTING.md)。文档按用户操作、开发维护与接口参考组织，信息由对应责任文档维护，历史过程保留在 Git 和 Release 记录中。
