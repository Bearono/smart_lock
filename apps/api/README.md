# SmartLock API

Flask 后台负责住户和管理员会话、逐门授权、访客凭证及通行审计。门口设备提交识别结果后，后台核对账户、模板版本和门权限，再签发短期命令并接收执行回执。

- `app/__init__.py`：应用工厂与 HTTP 组件装配。
- `app/extensions.py`：未绑定的数据库和认证扩展，供模型与服务依赖。
- `app/http_hooks.py` 和 `app/session_hooks.py` 负责请求校验、健康检查与会话验证。
- `app/routes/` 包含住户工作区、管理后台和设备的 HTTP 接口。
- `app/access_management.py` 和 `app/authorization.py` 将授权变更、派生凭据撤销和审计纳入同一事务。
- `app/entry_flow.py` 和 `app/door_commands.py` 处理入镜挑战、签发命令以及执行回执对账。
- `app/secure_payload.py` 校验设备信封。`app/media_ingest.py` 和 `app/media_storage.py` 负责图片重编码、加密保存与读取。
- `tests`：隔离数据库、协议、权限与发布回归。

按[开发指南](../../docs/development.md)安装开发依赖及共享协议包后，从仓库根目录运行后台测试。

```sh
python -B -m unittest discover -s apps/api/tests -p 'test_*.py' -v
```

如需单独调试 API，从仓库根目录进入组件目录，初始化开发数据库，再启动仅监听本机的服务。

```sh
cd apps/api
python -m flask --app run init-db
python run.py
```

就绪检查地址为 [http://127.0.0.1:8000/health/ready](http://127.0.0.1:8000/health/ready)。联调和部署使用持久密钥与 HTTPS，按[部署手册](../../deploy/README.md)操作。请求字段、角色权限和执行状态见 [HTTP API 参考](../../docs/reference/api.md)。
