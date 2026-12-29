import { assistantSessionStorageKey, idemMapStorageKey } from './orderGuard'

export const AUTH_KEYS = {
  token: 'token',
  role: 'role',
  username: 'username'
}

// 清理旧版 Java 前端遗留的全局键，避免切换账号串号
const LEGACY_LOCAL_KEYS = [
  'userInfo',
  'userId',
  'userName',
  'userProfile',
  'orders',
  'productReviews',
  'businessUsers',
  'lastTrackingNumber'
]

/**
 * 仅清理共享的认证凭据（token/role/username 及旧全局键）。
 * 当指定 onlyIfTokenMatches 时，仅在当前 localStorage token 仍匹配旧值时删除，
 * 避免旧标签页误删其他标签页刚刚建立的新会话凭据。
 */
export function clearAuthCredentialsOnly({ onlyIfTokenMatches = null } = {}) {
  const currentToken = localStorage.getItem(AUTH_KEYS.token) || ''
  if (onlyIfTokenMatches !== null && currentToken !== onlyIfTokenMatches) {
    return false
  }
  localStorage.removeItem(AUTH_KEYS.token)
  localStorage.removeItem(AUTH_KEYS.role)
  localStorage.removeItem(AUTH_KEYS.username)
  for (const key of LEGACY_LOCAL_KEYS) {
    localStorage.removeItem(key)
  }
  return true
}

/**
 * 仅清理指定用户在当前标签页 sessionStorage 中的导购会话与待核实订单意图。
 */
export function clearUserSessionStorage(username = '') {
  if (!username) return
  try {
    sessionStorage.removeItem(assistantSessionStorageKey(username))
    sessionStorage.removeItem(idemMapStorageKey(username))
  } catch (_) {
    // 忽略 sessionStorage 访问限制
  }
}

export function clearAuthStorage(username = '', { onlyIfTokenMatches = null, clearSession = true } = {}) {
  const resolvedUser = username || localStorage.getItem(AUTH_KEYS.username) || ''
  clearAuthCredentialsOnly({ onlyIfTokenMatches })
  if (clearSession && resolvedUser) {
    clearUserSessionStorage(resolvedUser)
  }
}

export function readSharedAuthStorage() {
  return {
    token: localStorage.getItem(AUTH_KEYS.token) || '',
    role: localStorage.getItem(AUTH_KEYS.role) || '',
    username: localStorage.getItem(AUTH_KEYS.username) || ''
  }
}

export function saveAuthStorage({ accessToken, role, username }) {
  if (accessToken) localStorage.setItem(AUTH_KEYS.token, accessToken)
  if (role) localStorage.setItem(AUTH_KEYS.role, role)
  if (username) localStorage.setItem(AUTH_KEYS.username, username)
}
