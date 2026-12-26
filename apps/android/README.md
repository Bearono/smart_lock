# Android 客户端

门序 SmartLock 通过受限 WebView 加载与网页相同的住户端和管理后台。住户凭密码查看通行记录、申请人脸登记。管理员使用动态验证码登录后管理住户和设备。日常通行由门前摄像头触发，手机可留在口袋里。

原生层负责 HTTPS 校验、连接设置和错误恢复，只申请网络权限。后端负责认证与授权。

## 下载

GitHub 上可下载 [SmartLock 1.1.0 APK](https://github.com/Bearono/smart_lock/releases/download/v1.1.0/SmartLock-1.1.0.apk) 和[该版本的 SHA-256 校验文件](https://github.com/Bearono/smart_lock/releases/tag/v1.1.0)。当前源码的分发版本为 **1.2.0**（versionCode 3）。获取该版本可使用维护者提供的签名 APK，或按下文构建。

| 属性     | 已发布的 1.1.0 安装包            |
| -------- | -------------------------------- |
| 系统要求 | Android 8.0 / API 26 及以上      |
| 应用 ID  | `org.smartlock.course`           |
| 版本     | `1.1.0`，versionCode `2`         |
| 签名类型 | 调试签名，供本地联调使用         |
| 默认地址 | `https://localhost:8443`         |
| 附加信任 | 项目 CA 公钥证书，仅作用于本应用 |

1.2.0 分发包沿用 1.1.0 的应用 ID 和签名证书，关闭应用调试。开发包的 ID 为 `org.smartlock.course.dev`，可与分发版同时安装。两者分别保存服务地址和登录状态。

## 连接后台

先按[部署手册](../../deploy/README.md)启动电脑上的 HTTPS 服务。手机解锁后开启 USB 调试，用数据线连接电脑并允许调试。下面以已下载的 1.1.0 为例，在 APK 所在目录执行；手边是 1.2.0 签名包时，将安装命令中的文件名换成实际文件名。

```sh
adb devices
adb install -r SmartLock-1.1.0.apk
adb reverse tcp:8443 tcp:8443
```

`adb devices` 中应出现状态为 `device` 的手机；显示 `unauthorized` 时，先解锁并确认调试授权。打开应用，确认服务地址为 `https://localhost:8443`。此地址经 USB 转发到电脑的 HTTPS 服务。拔线、手机重启或 ADB 服务重启后，重新执行 `adb reverse` 即可恢复转发。APK 本身不承载 API、数据库、人脸模型或门锁执行服务。

连接其他部署时，填写手机可访问、与服务证书主机名一致的 HTTPS 地址。参考 Compose 只监听回环地址；无线访问需先配置局域网 HTTPS 入口。使用不同的私有 CA 时，按下节重新构建匹配证书的 APK；公开受信证书使用系统信任链。

## 从源码构建

要求 JDK 17+、Android SDK Platform 36、Build Tools 36.0.0。以下命令从仓库根目录执行，路径参数替换为本机安装位置：

```sh
python apps/android/test_jvm.py --jdk /path/to/jdk
python apps/android/build_sdk.py --jdk /path/to/jdk --sdk /path/to/android-sdk
```

这会在 `apps/android/app/build/outputs/apk/debug/` 生成开发包，首次使用时手动填写 HTTPS 地址。默认使用 Android 系统根证书。要连接上文的本地部署，构建时同时传入 `--ca-cert deploy/tls/ca.crt` 和 `--endpoint https://localhost:8443`。开发包和分发包均支持这两个参数。

为现有用户构建可覆盖升级的分发包，使用受控的原签名密钥，在构建进程环境中提供 `SMARTLOCK_STORE_PASSWORD` 和 `SMARTLOCK_KEY_PASSWORD`。下面的路径与别名由维护者提供。

```sh
python apps/android/build_sdk.py --release --jdk /path/to/jdk --sdk /path/to/android-sdk --keystore /path/to/signing.p12 --key-alias course --ca-cert deploy/tls/ca.crt --endpoint https://localhost:8443
```

分发包位于 `apps/android/app/build/outputs/apk/release/app-release.apk`。构建器按 [版本元数据](version.properties) 确认签名与原分发包相同，校验对齐和签名后写入 APK 与 `build-evidence.json`。每次升级递增 versionCode，先在装有上一版的测试机上执行 `adb install -r` 并验证保留的地址与会话。

普通 CI 构建开发包。分发包可在 main 上手动运行 [签名构建](../../.github/workflows/android-release.yml)。维护者在 GitHub 的 `android-release` 环境配置三个 Secrets（`ANDROID_KEYSTORE_BASE64`、`ANDROID_STORE_PASSWORD`、`ANDROID_KEY_PASSWORD`）及变量 `ANDROID_KEY_ALIAS`。私有部署可再提供 `ANDROID_COURSE_CA_PEM` 和 `ANDROID_ENDPOINT`。运行结果可从该次工作流下载。

## 行为约定

- 切换身份验证器或进入连接设置时，存活的页面会保留正在进行的验证。系统回收进程后，客户端重新核对服务端会话；若上次验证中断，登录页会提示重新输入账号密码。恢复标记只记录所处步骤。
- 更换服务地址或主动清除登录状态会清除本机网页会话；密码和验证码不保存到原生配置。
- 断网、TLS 错误、HTTP 错误、加载超时和网页进程退出均提供恢复入口；重连不重发门锁命令。
- 拒绝明文、混合内容、外部来源跳转、网页摄像头/麦克风授权及文件访问；不提供 JavaScript 原生桥。

实现依据：[WebViewClient](https://developer.android.com/reference/android/webkit/WebViewClient)、[网络安全配置](https://developer.android.com/privacy-and-security/security-config)。
