"""Read-only operational facts. Reports are generated offline, never executed by HTTP."""

from datetime import datetime, timezone
from flask import current_app
from app.operating_metrics import snapshot
from app.models import DeviceSecuritySession, SecureMessageReceipt, DoorCommand
from pathlib import Path
import json
import re


CHECK_NAMES = tuple(
    json.loads(Path(__file__).with_name("verification_checks.json").read_text(encoding="utf-8"))
)


def verification_report():
    path = Path(current_app.config["SECURITY_REPORT_PATH"])
    try:
        if path.stat().st_size > 64 * 1024:
            return None
        report = json.loads(path.read_text(encoding="utf-8"))
        keys = ("created_at", "scope", "git_sha", "source_digest", "environment")
        if (
            not isinstance(report, dict)
            or type(report.get("passed")) is not bool
            or any(not isinstance(report.get(key), str) for key in keys)
        ):
            return None
        checks = report.get("checks")
        if not isinstance(checks, list) or len(checks) > len(CHECK_NAMES):
            return None
        clean = []
        for index, check in enumerate(checks):
            if (
                not isinstance(check, dict)
                or check.get("name") != CHECK_NAMES[index]
                or type(check.get("exit_code")) is not int
            ):
                return None
            clean.append({"name": check["name"], "exit_code": check["exit_code"]})
        state = report.get("state", "passed" if report["passed"] else "failed")
        if state not in ("running", "failed", "passed") or report["passed"] != (state == "passed"):
            return None
        if state == "passed" and len(clean) != len(CHECK_NAMES):
            return None
        if state != "failed" and any(check["exit_code"] != 0 for check in clean):
            return None
        return {
            **{key: report[key] for key in keys},
            "passed": report["passed"],
            "state": state,
            "checks": clean,
        }
    except (OSError, ValueError, TypeError, RecursionError):
        return None


def current_verification(report):
    if report is None:
        return (
            "invalid" if Path(current_app.config["SECURITY_REPORT_PATH"]).is_file() else "missing"
        )
    try:
        built = Path(current_app.config["BUILD_DIGEST_PATH"]).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return "unidentified"
    if not re.fullmatch(r"[0-9a-f]{64}", built):
        return "unidentified"
    if not report["source_digest"] and report["state"] in ("running", "failed"):
        return report["state"]
    if built != report["source_digest"]:
        return "mismatch"
    return report["state"]


def evidence():
    report = verification_report()
    status = current_verification(report)
    if report is not None:
        report["passed"] = status == "passed"
    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "verification": report,
        "verification_status": status,
        "protocol": {
            "handshake": "SPAKE2 + 双向密钥确认",
            "envelope": "AES-256-GCM；v2 对照为 CBC + HMAC",
            "version": "SL-SEC-v3",
            "v2_enabled": bool(current_app.config["ALLOW_PROTOCOL_V2"]),
            "legacy_upload_enabled": bool(current_app.config["ALLOW_LEGACY_SECURE_UPLOAD"]),
            "constant_time_pake": False,
        },
        "controls": [
            {"name": "登录身份", "detail": "住户使用密码登录。管理员登录还需身份验证器动态码。"},
            {
                "name": "设备权限",
                "detail": "管理员按门授权。自主通行还需账号获批、人脸登记有效并通过活体检查。",
            },
            {"name": "消息重放", "detail": "数据库唯一约束保存会话、请求 ID 与 nonce"},
            {"name": "命令生命周期", "detail": "短期有效，执行回执与最近状态分开"},
            {"name": "图片隐私", "detail": "快照随数据库记录加密保存，读取时核对账号与门权限。"},
            {
                "name": "人脸防伪策略",
                "detail": "生产认证要求同帧防伪分数；缺失或低分拒绝，阈值仍需实机评测",
            },
        ],
        "operations": snapshot(),
        "storage": {
            "sessions": DeviceSecuritySession.query.count(),
            "receipts": SecureMessageReceipt.query.count(),
            "commands": DoorCommand.query.count(),
        },
        "limitations": [
            "python-spake2 不承诺常数时间实现，不能宣称生产级认证。",
            "被动人脸防伪模型已接入；真人、屏幕和打印照片攻击效果尚待实测。",
            "页面不能证明树莓派实机性能、锁具反馈或远程 TLS 部署已验收。",
        ],
    }
