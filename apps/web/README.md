# 门序 Web 客户端

Vue 3、TypeScript 和 Vite 构建同源工作区。开发代理将 `/api` 转发到 `127.0.0.1:8000`，部署由 Nginx 提供网页与 HTTPS。

| 入口          | 职责                                             |
| ------------- | ------------------------------------------------ |
| `/resident`   | 通行资格、本人记录、现场人脸登记申请和账户资料   |
| `/admin`      | 待处理事项、住户与门的授权、设备、访客凭证和审计 |
| `/admin/demo` | 实时预览、受信设备反馈、最近通行事件和全屏演示   |
| `/guest`      | 限时凭证兑换、原命令结果查询                     |

从 `/` 进入时，有效会话会直接返回对应角色的工作区。住户使用密码登录，管理员还需动态验证码。后台在每次请求时核验角色与数据归属。浏览器使用 HttpOnly 会话 Cookie，访客兑换凭证仅保存在当前页面内存。

## 开发

在本目录使用 Node.js 24 安装锁定依赖并运行开发服务。

```sh
npm ci
npm run serve
```

`src/app` 负责路由和布局，`src/features` 按业务组织页面，`src/shared` 包含传输、资源生命周期、组件和玻璃材质。住户与管理员共用显示组件和登录入口，各自使用独立页面与接口。

## 外观

右上角可快速切换深浅外观。在「账户资料 → 显示效果」可恢复跟随系统，或调节玻璃浓度。选到「纯色」将关闭背景图和折射。手机底栏可以点击，也可以横向拖动选中项，松手后切换页面。

## 状态显示

- 设备页每五秒更新，工作台每三十秒更新。离开前台时暂停，返回后重新取数。「在线」统计心跳有效的设备，「需关注」包含未上报、离线、时间异常和部件故障，两个筛选可以重叠。
- 从设备卡片进入「报警」可查看当前门的异常，支持按处理状态、签收情况和邮件投递状态组合筛选。首屏每 30 秒更新，翻页或查看详情时暂停定时刷新。签收后仍需处理，签收、解决、忽略和重开均保留操作人、时间和可选备注。遇到版本冲突时，页面刷新列表并提示核对。
- 住户的设备授权和人脸登记分别展示。本人记录以服务端返回的用户归属为准。
- 演示页分别读取摄像头最新帧、设备实际锁舌状态和通行事件。断流清除画面并保留最后采集时间，失去反馈时显示未知。切换设备、隐藏或离开页面会停止当前轮询并释放图像。
- 访客每次兑换预留一个通行名额。在同一页面遇到限流或断网时，保留原兑换编号，恢复后可继续本次通行或查询已有命令，不会重复占用名额。

## 验证

```sh
npm test
npm run lint
npm run typecheck
npm run format:check
npm run build
```

推荐按[开发指南](../../docs/development.md)装好 Python、共享协议和 Web 依赖后，从仓库根目录执行以下命令。验收脚本在两个随机回环端口运行临时 API 和生产构建，自动运行下列六组测试并清理临时目录。已有 `dist` 和实际数据库不会被覆盖。Linux CI 按 [Playwright 的安装说明](https://playwright.dev/docs/ci)附加 `--with-deps`。

```sh
npm --prefix apps/web exec -- playwright install chromium webkit
python manage.py verify-browser
```

单独调试时可回到 `apps/web`，先启动前端，再执行对应的隔离浏览器检查。Windows 可设置 `$env:BROWSER_CHANNEL = 'msedge'` 选用本机 Edge。`FRONTEND_URL` 默认为 `http://127.0.0.1:5173`，截图保存在未纳入版本控制的 `test-artifacts/`。

```sh
npx playwright install chromium
npm run test:browser
npm run test:material
npm run test:device-console
npm run test:lock-simulator
```

如需核对 WebKit 的玻璃兼容层，请先运行 `npx playwright install webkit`，再运行 `npm run test:webkit`。该检查仅使用本地背景并拦截账户查询。

工作区测试覆盖两种登录方式、旧链接、登记申请、管理员授权管理、演示掉线恢复及五种屏幕宽度。真实 HTTP 集成使用独立临时数据库，在两个浏览器会话中核对申请、撤回、退回、重新申请及撤权，另检查报警翻页和未命名访客凭证。先从仓库根目录运行 `python apps/api/tests/browser_fixture.py`，再在本目录执行以下命令。

```powershell
$env:ISOLATED_BACKEND_FIXTURE = '1'
npm run test:integration
```

集成测试覆盖管理员首次绑定身份验证器、住户密码登录、跨角色访问控制、权限撤销以及访客凭证签发与撤销。重复执行前重启夹具。详见[接口契约](../../docs/reference/api.md)与[视觉系统](../../docs/design/visual-system.md)。
