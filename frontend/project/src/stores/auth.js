import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { fetchMeV1, loginV1, logoutV1 } from '@/api/auth'
import { extractApiError, isCanceledError, rotateRequestEpoch } from '@/api/client'
import {
  AUTH_KEYS,
  clearAuthCredentialsOnly,
  clearAuthStorage,
  clearUserSessionStorage,
  readSharedAuthStorage,
  saveAuthStorage
} from '@/utils/storage'
import { useCartStore } from './cart'

export const useAuthStore = defineStore('auth', () => {
  const initialShared = readSharedAuthStorage()
  const token = ref(initialShared.token)
  const user = ref(null)
  const storedUsernameHint = ref(initialShared.username)
  // 'unknown' | 'authenticated' | 'unauthenticated' | 'temporarily_unavailable'
  const authStatus = ref(token.value ? 'unknown' : 'unauthenticated')
  const authError = ref('')
  const hydrated = ref(false)
  const hydrating = ref(false)
  // 每次登录、退出、切换账号、跨标签页变更或明确失效都递增，彻底拦截旧会话滞后响应
  const sessionEpoch = ref(0)
  let hydratePromise = null
  let hydratePromiseEpoch = -1

  const role = computed(() =>
    authStatus.value === 'authenticated'
      ? (user.value?.role || '')
      : ''
  )
  const username = computed(() =>
    authStatus.value === 'authenticated'
      ? (user.value?.username || '')
      : ''
  )
  const isAuthenticated = computed(() => authStatus.value === 'authenticated' && Boolean(token.value && user.value))
  const isTemporarilyUnavailable = computed(() => authStatus.value === 'temporarily_unavailable')
  const hasStoredToken = computed(() => Boolean(token.value))
  const isCustomer = computed(() => isAuthenticated.value && role.value === 'customer')
  const isAdmin = computed(() => isAuthenticated.value && role.value === 'admin')
  const isMerchant = computed(() => isAuthenticated.value && role.value === 'merchant')

  function bumpEpoch() {
    const prev = sessionEpoch.value
    sessionEpoch.value = prev + 1
    rotateRequestEpoch(prev)
    return sessionEpoch.value
  }

  function snapshotSession() {
    return {
      epoch: sessionEpoch.value,
      token: token.value,
      username: user.value?.username || '',
      role: user.value?.role || ''
    }
  }

  function isSameSession(snapshot) {
    if (!snapshot) return false
    return (
      snapshot.epoch === sessionEpoch.value &&
      authStatus.value === 'authenticated' &&
      Boolean(token.value) &&
      snapshot.token === token.value &&
      snapshot.username === (user.value?.username || '')
    )
  }

  function isEpochCurrent(epoch, reqToken = null) {
    if (epoch !== sessionEpoch.value) return false
    if (reqToken !== null && reqToken !== token.value) return false
    return true
  }

  function applySession({ accessToken, userInfo }) {
    bumpEpoch()
    hydratePromise = null
    hydratePromiseEpoch = -1
    hydrating.value = false
    token.value = accessToken
    user.value = userInfo
    storedUsernameHint.value = userInfo.username
    authStatus.value = 'authenticated'
    authError.value = ''
    hydrated.value = true
    saveAuthStorage({
      accessToken,
      role: userInfo.role,
      username: userInfo.username
    })
  }

  /**
   * 清理当前标签页内存态并推进会话版本；
   * - clearCredentials: 是否清理共享 localStorage 登录凭据
   * - clearSessionUser: 是否清理指定用户的 sessionStorage（待核实订单与导购会话）
   * - onlyIfTokenMatches: 仅在共享 token 仍等于旧值时才清理共享 localStorage，防止误删其他标签页新建会话
   */
  function resetLocalSession({
    clearStorage = true,
    clearCredentials = clearStorage,
    clearSessionUser = clearStorage,
    onlyIfTokenMatches = null,
    errorMessage = ''
  } = {}) {
    const prevUsername =
      user.value?.username ||
      storedUsernameHint.value ||
      (clearStorage ? (localStorage.getItem(AUTH_KEYS.username) || '') : '')
    bumpEpoch()
    token.value = ''
    user.value = null
    storedUsernameHint.value = ''
    authStatus.value = 'unauthenticated'
    authError.value = errorMessage
    hydrated.value = true
    hydrating.value = false
    hydratePromise = null
    hydratePromiseEpoch = -1

    if (clearCredentials) {
      clearAuthCredentialsOnly({ onlyIfTokenMatches })
    }
    if (clearSessionUser && prevUsername) {
      clearUserSessionStorage(prevUsername)
    }
    useCartStore().reset()
  }

  /**
   * 处理其他标签页引发的认证变化：立即中止当前旧会话请求并隐藏受保护内容，
   * 绝不删除其他标签页刚刚建立的新用户凭据，也不使用强制整页刷新循环。
   */
  function handleSharedAuthMismatch({ reason = 'account_switched' } = {}) {
    const shared = readSharedAuthStorage()
    const prevToken = token.value
    const prevUser = user.value?.username || storedUsernameHint.value || ''

    if (!shared.token) {
      // 其他标签页已退出登录
      if (!prevToken && authStatus.value === 'unauthenticated') return false
      resetLocalSession({
        clearStorage: false,
        clearCredentials: false,
        clearSessionUser: true,
        errorMessage: '其他标签页已退出登录，请重新登录'
      })
      return true
    }

    // 其他标签页切换到了不同账号（或重新建立了新 token）
    const tokenChanged = shared.token !== prevToken
    const userChanged = Boolean(shared.username && prevUser && shared.username !== prevUser)
    if (!tokenChanged && !userChanged) return false

    bumpEpoch()
    user.value = null
    token.value = shared.token
    storedUsernameHint.value = shared.username
    authStatus.value = 'unknown'
    authError.value = reason === 'account_switched' ? '检测到其他标签页已切换账号，正在重新核验身份' : ''
    hydrated.value = false
    hydrating.value = false
    hydratePromise = null
    hydratePromiseEpoch = -1
    if (userChanged && prevUser) {
      clearUserSessionStorage(prevUser)
    }
    useCartStore().reset()
    // 异步重新核验新共享身份；核验完成前 isAuthenticated 保持 false，所有写操作均被阻止
    hydrate({ force: true }).catch(() => {})
    return true
  }

  /**
   * 响应 window storage 事件，仅关注认证键变化。
   */
  function syncFromStorageEvent(event) {
    if (!event) return false
    if (event.key !== null && event.key !== AUTH_KEYS.token && event.key !== AUTH_KEYS.username && event.key !== AUTH_KEYS.role) {
      return false
    }
    return checkSharedAuthConsistency()
  }

  /**
   * 在关键交互、标签页重新可见或写操作前校验内存态身份是否仍与共享 localStorage 一致。
   */
  function checkSharedAuthConsistency() {
    const shared = readSharedAuthStorage()
    if (!shared.token) {
      if (token.value || authStatus.value === 'authenticated' || authStatus.value === 'temporarily_unavailable') {
        handleSharedAuthMismatch({ reason: 'logged_out' })
        return false
      }
      return true
    }
    if (shared.token !== token.value) {
      handleSharedAuthMismatch({ reason: 'account_switched' })
      return false
    }
    if (authStatus.value === 'authenticated' && user.value?.username && shared.username && shared.username !== user.value.username) {
      handleSharedAuthMismatch({ reason: 'account_switched' })
      return false
    }
    return true
  }

  /**
   * 写操作前统一守卫：必须处于已核实 authenticated 状态且与共享凭据一致。
   */
  function ensureWriteAllowed() {
    if (!checkSharedAuthConsistency()) return false
    return isAuthenticated.value
  }

  /**
   * 仅当收到当前会话版本的明确 401 时才退出；旧会话迟到的 401 绝不影响新登录用户。
   */
  function handleUnauthorized(meta = null, message = '登录已过期，请重新登录') {
    if (meta) {
      if (meta.epoch !== sessionEpoch.value) return false
      if (meta.token && meta.token !== token.value) return false
    }
    if (!token.value && authStatus.value === 'unauthenticated') return false
    const currentToken = token.value
    resetLocalSession({
      clearCredentials: true,
      clearSessionUser: true,
      onlyIfTokenMatches: currentToken || null,
      errorMessage: message
    })
    return true
  }

  async function hydrate({ force = false } = {}) {
    const shared = readSharedAuthStorage()
    const storedToken = shared.token
    if (!storedToken) {
      if (authStatus.value !== 'unauthenticated' || token.value) {
        resetLocalSession({
          clearCredentials: false,
          clearSessionUser: true
        })
      } else {
        hydrated.value = true
        hydrating.value = false
      }
      return null
    }
    if (hydrated.value && !force && authStatus.value === 'authenticated' && user.value && token.value === storedToken) {
      return user.value
    }
    if (hydratePromise && !force && hydratePromiseEpoch === sessionEpoch.value && token.value === storedToken) {
      return hydratePromise
    }

    const reqEpoch = sessionEpoch.value
    const prevStoredUser = shared.username
    token.value = storedToken
    storedUsernameHint.value = prevStoredUser
    hydrating.value = true
    authError.value = ''
    hydratePromiseEpoch = reqEpoch

    let currentPromise = null
    currentPromise = fetchMeV1({
      skipEpochAbort: true,
      skipSharedAuthCheck: true,
      headers: { Authorization: `Bearer ${storedToken}` }
    })
      .then(me => {
        if (
          hydratePromise !== currentPromise ||
          reqEpoch !== sessionEpoch.value ||
          storedToken !== (localStorage.getItem(AUTH_KEYS.token) || '')
        ) {
          return null
        }
        // 核实到的身份与本地残留用户名不一致时，立即隔离并清除旧用户数据
        if (prevStoredUser && prevStoredUser !== me.username) {
          clearUserSessionStorage(prevStoredUser)
          useCartStore().reset()
          bumpEpoch()
        }
        user.value = me
        storedUsernameHint.value = me.username
        authStatus.value = 'authenticated'
        authError.value = ''
        hydrated.value = true
        saveAuthStorage({
          accessToken: storedToken,
          role: me.role,
          username: me.username
        })
        if (me.role === 'customer') {
          // 统一由 cartStore 去重拉取（内部按 seq 防乱序），页面监听 summaryVersion 自动同步勾选
          useCartStore().fetchCart().catch(() => {})
        } else {
          useCartStore().reset()
        }
        return me
      })
      .catch(err => {
        if (isCanceledError(err)) return null
        if (
          hydratePromise !== currentPromise ||
          reqEpoch !== sessionEpoch.value ||
          storedToken !== (localStorage.getItem(AUTH_KEYS.token) || '')
        ) {
          return null
        }
        const e = extractApiError(err, '身份校验失败')
        if (e.status === 401 || e.status === 403) {
          // 明确失效：仅在共享 token 仍为当前失效 token 时清理共享凭据
          resetLocalSession({
            clearCredentials: true,
            clearSessionUser: true,
            onlyIfTokenMatches: storedToken,
            errorMessage: '登录已过期或无效，请重新登录'
          })
          return null
        }
        // 临时故障（断网、超时、5xx）：隐藏受保护内容，暂停写操作，保留 token 与未确认订单记录以便恢复后核实
        user.value = null
        authStatus.value = 'temporarily_unavailable'
        authError.value = e.message
        hydrated.value = false
        useCartStore().reset()
        return null
      })
      .finally(() => {
        if (hydratePromise === currentPromise) {
          hydrating.value = false
          hydratePromise = null
          hydratePromiseEpoch = -1
        }
      })

    hydratePromise = currentPromise
    return currentPromise
  }

  async function login({ username: inputUser, password, role: inputRole = null }) {
    const prevToken = token.value || localStorage.getItem(AUTH_KEYS.token) || ''
    const prevUsername =
      user.value?.username ||
      storedUsernameHint.value ||
      localStorage.getItem(AUTH_KEYS.username) ||
      ''
    // 切换账号发起登录前立即清理内存态与共享认证凭据，防止登录失败后刷新意外恢复旧身份；
    // 暂保留旧用户的 sessionStorage 待核实订单记录，待确认是不同账号登录成功后再按账号清理
    resetLocalSession({
      clearStorage: false,
      clearCredentials: true,
      clearSessionUser: false,
      onlyIfTokenMatches: prevToken || null
    })
    const loginEpoch = sessionEpoch.value
    const res = await loginV1({
      username: String(inputUser || '').trim(),
      password,
      role: inputRole || null
    })
    if (loginEpoch !== sessionEpoch.value) {
      return null
    }
    // 切换账号时彻底清理前一用户的本地会话缓存（同账号重登保留其 sessionStorage 中待核实订单以便恢复）
    if (prevUsername && prevUsername !== res.user.username) {
      clearUserSessionStorage(prevUsername)
    } else if (!prevUsername) {
      clearAuthStorage('', { clearCredentials: false, clearSession: false })
    }
    useCartStore().reset()
    applySession({ accessToken: res.access_token, userInfo: res.user })
    if (res.user.role === 'customer') {
      useCartStore().fetchCart().catch(() => {})
    }
    return res.user
  }

  async function logout() {
    const oldToken = token.value || localStorage.getItem(AUTH_KEYS.token) || ''
    // 先立即清空本地状态并仅在 token 匹配时清理共享凭据，避免误删其他标签页新登录会话
    resetLocalSession({
      clearCredentials: true,
      clearSessionUser: true,
      onlyIfTokenMatches: oldToken || null
    })
    if (oldToken) {
      try {
        await logoutV1(oldToken)
      } catch (_) {
        // 即使后端已过期或断网，本地已清理完毕
      }
    }
  }

  return {
    token,
    user,
    storedUsernameHint,
    authStatus,
    authError,
    role,
    username,
    sessionEpoch,
    hydrated,
    hydrating,
    isAuthenticated,
    isTemporarilyUnavailable,
    hasStoredToken,
    isCustomer,
    isAdmin,
    isMerchant,
    snapshotSession,
    isSameSession,
    isEpochCurrent,
    checkSharedAuthConsistency,
    syncFromStorageEvent,
    ensureWriteAllowed,
    handleSharedAuthMismatch,
    handleUnauthorized,
    hydrate,
    login,
    logout,
    resetLocalSession
  }
})
