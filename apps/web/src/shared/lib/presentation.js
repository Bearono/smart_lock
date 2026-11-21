const actions = {
  DEVICE_RENAMED: '设备名称已更新',
  REMOTE_LOCK: '上锁命令已提交',
  BLOCKED_LOCKED_DEVICE_ATTEMPT: '认证已锁定，本次开门被拦截',
  TOKEN_UNLOCK: '开门命令已提交',
  UNLOCK_TOKEN_ISSUED: '开门授权已签发',
  GUEST_TOKEN_ISSUED: '访客验证通过',
  ADMIN_APPROVE: '管理员批准账户',
  ADMIN_REJECT: '管理员拒绝账户',
  TOTP_BOUND: '身份验证器已绑定',
  GUEST_PASS_CREATED: '访客凭证已创建',
  GUEST_PASS_REVOKED: '访客凭证已撤销',
  SNAPSHOT_CAPTURE: '门前新画面已获取'
}
export function actionLabel(value) {
  if (typeof value === 'string' && value.startsWith('ADMIN_UNLOCK_DEVICE_FOR_'))
    return '管理员已解除设备认证锁定'
  if (typeof value !== 'string') return '未提供'
  for (const [prefix, label] of [
    ['ADMIN_APPROVE_USER_', '批准住户'],
    ['ADMIN_REJECT_USER_', '拒绝住户']
  ]) {
    if (value.startsWith(prefix)) return label + ' · ' + value.slice(prefix.length)
  }
  const [kind, user, door] = value.split(':')
  if (kind === 'GRANT' && door) return '授予通行权 · ' + user + ' · ' + door
  if (kind === 'REVOKE' && door) return '撤销通行权 · ' + user + ' · ' + door
  const changes = {
    PASSWORD_CHANGE: '修改账户密码',
    ACCOUNT_RECOVERY: '恢复账户',
    ENROLLMENT_IMPORTED: '关联既有人脸模板',
    ENROLLMENT_COMPLETED: '完成人脸登记'
  }
  if (user && changes[kind]) return changes[kind] + ' · ' + user
  return actions[value] || value || '未提供'
}
export function alarmLabel(value) {
  return { AUTH_LOCKOUT: '身份验证锁定' }[value] || value || '未提供'
}
export function serverTime(value) {
  if (!value) return '尚未上报'
  if (/(Z|[+-]\d{2}:\d{2})$/.test(value)) {
    const date = new Date(value)
    if (!Number.isNaN(date.getTime()))
      return new Intl.DateTimeFormat('zh-CN', {
        dateStyle: 'medium',
        timeStyle: 'medium',
        timeZoneName: undefined
      }).format(date)
  }
  return (
    String(value)
      .replace('T', ' ')
      .replace(/\.\d+$/, '') + ' · 服务器本地时间'
  )
}
export function lockState(value) {
  return { LOCKED: '已锁', UNLOCKED: '已解锁', UNKNOWN: '未知' }[value] || '未知'
}
export function cameraState(value) {
  return { ONLINE: '在线', OFFLINE: '离线', ERROR: '异常', UNKNOWN: '未知' }[value] || '未知'
}
export function errorMessage(error, fallback = '暂时无法完成，请稍后重试') {
  const status = error?.response?.status
  const message = error?.response?.data?.msg
  if (error?.response?.data?.code === 'FACE_VERIFICATION_FAILED') {
    const reasons = {
      face_not_identified:
        '未识别到可验证的人脸。请检查下方照片，移开镜头遮挡，让一张完整人脸正对镜头。',
      face_user_or_score_mismatch: '人脸与当前账号不匹配。请检查本次照片，确认由账号本人正对镜头。',
      face_presentation_check_failed:
        '活体检测未通过。请本人正对镜头，保持光线均匀，勿使用照片或屏幕。'
    }
    return reasons[error.response.data.reason] || '人脸验证未通过，请检查本次照片后重新验证'
  }
  const known = {
    'Invalid or expired pre_token':
      '本次登录验证已过期，请重新输入账号密码，并在 5 分钟内完成动态验证码验证',
    'Invalid TOTP code': '验证码不正确，请重新开始验证',
    'Invalid or already used TOTP code': '验证码无效或已使用，请等待身份验证器生成下一组验证码',
    'Authentication failed': '本次验证失败，请重新开始',
    'Face verification missing': '尚未取得通过的人脸验证结果',
    'Authentication session expired': '验证会话已过期，请重新开始',
    'Device not bound': '请先在账户与安全中绑定该设备',
    'Device disabled': '该设备已停用，请选择其他设备。',
    'Device authorization revoked or locked': '设备认证权限已撤销或受限',
    'Invalid pass code': '访客凭证无效',
    'Invalid credentials': '账户或密码不正确',
    'Device camera service is unavailable': '摄像头服务尚未配置或已停用',
    'Too many capture requests': '拍摄过于频繁，请稍后再试',
    'Capture result is unknown; refresh stored images before trying again':
      '拍摄结果未确认，请先刷新已有画面，不要重复拍摄',
    'Unable to confirm a new camera image': '未能确认新画面已保存，请检查设备连接后刷新已有画面'
  }
  if (known[message]) return known[message]
  if (status === 403) return '没有执行此操作的权限，或授权已失效'
  if (status === 423) return '认证已锁定，请联系管理员解除限制'
  if (status === 429) return '请求过于频繁，请稍后再试'
  return message || fallback
}
export function guestState(pass) {
  // Naive server timestamps cannot safely be compared with a browser timezone.
  if (!pass.is_active) return { label: '已撤销', tone: 'neutral' }
  if (
    /(Z|[+-]\d{2}:\d{2})$/.test(pass.valid_until) &&
    new Date(pass.valid_until).getTime() <= Date.now()
  )
    return { label: '已过期', tone: 'neutral' }
  if (pass.used_count >= pass.max_uses) return { label: '额度用尽', tone: 'warning' }
  return { label: '已启用', tone: 'success' }
}
