# smartlock-protocol

API、门口设备和模拟门锁共享的 Python 包。协议编码与签名可脱离 Flask 单独测试。

| 模块                                           | 职责                                   |
| ---------------------------------------------- | -------------------------------------- |
| `v3`                                           | 设备 v3 握手、双向密钥确认、AES-GCM 请求信封 |
| `command_auth`                                 | 设备与模拟执行器命令的认证格式         |
| `v2`                                           | v3 复用的 SPAKE2 基础编码与响应认证，以及教学用的 v2 信封 |
| `course_lab` / `distribution_lab` / `rsa_math` | 独立课程密码实验                       |

从仓库根目录安装。运行环境所需的第三方依赖由调用组件的锁定清单提供。

```sh
python -m pip install --no-deps ./packages/smartlock_protocol
```

## 通信格式

设备客户端以 `v3.Client.begin()` 生成 `/api/security/spake2/start` 请求。握手使用 `SL-SEC-v3`、设备编号、SPAKE2 消息、16 字节随机数、Unix 时间戳和唯一请求编号。客户端先验证服务端回复，再通过 `/api/security/spake2/confirm` 交换并核验确认凭据。

`v3.Envelope.seal()` 构造的 JSON 对象包含 `header` 和 `ciphertext`。头部绑定协议版本、会话、设备、请求编号、时间、nonce、端点、HTTP 方法和方向。密文和认证标签一起使用 Base64 编码。设备挑战、识别结果和命令同步的响应通过 `SecureResponse` 绑定原请求。

`command_auth.sign()` 用于后台发往设备的命令，以及设备发往模拟锁的请求。签名覆盖 HTTP 方法、路径、时间、nonce 和原始请求体的 SHA-256 摘要。接收方验证 `X-Command-Time`、`X-Command-Nonce` 和 `X-Command-Signature`，并记录已使用的 nonce。传输层由 HTTPS 保护。

生产配置拒绝 v2 信封。协议变更应运行设备与后台兼容、篡改、重放及降级拒绝回归。业务端点见 [HTTP API 参考](../../docs/reference/api.md)，执行与重试语义见[设备命令运行契约](../../docs/reference/device-protocol.md)。
