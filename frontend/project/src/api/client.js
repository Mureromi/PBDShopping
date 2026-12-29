import axios from 'axios'

export const API_BASE_URL = process.env.VUE_APP_API_BASE_URL || '/api'
export const IMAGE_BASE_URL = process.env.VUE_APP_IMAGE_BASE_URL || ''
export const LOCAL_DEMO_MODE = process.env.VUE_APP_LOCAL_DEMO_MODE === 'true'

let unauthorizedHandler = null
let authMetaProvider = null
let sessionMismatchHandler = null
const inflightControllers = new Map() // AbortController -> epoch

export function setUnauthorizedHandler(handler) {
  unauthorizedHandler = typeof handler === 'function' ? handler : null
}

export function setAuthMetaProvider(provider) {
  authMetaProvider = typeof provider === 'function' ? provider : null
}

export function setSessionMismatchHandler(handler) {
  sessionMismatchHandler = typeof handler === 'function' ? handler : null
}

export function rotateRequestEpoch(previousEpoch) {
  for (const [controller, epoch] of inflightControllers.entries()) {
    if (previousEpoch === undefined || epoch === previousEpoch) {
      inflightControllers.delete(controller)
      try {
        controller.abort()
      } catch (_) {
        // 忽略重复取消异常
      }
    }
  }
}

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  timeout: 15000,
  withCredentials: false,
  headers: {
    Accept: 'application/json',
    'Content-Type': 'application/json'
  }
})

apiClient.interceptors.request.use(config => {
  const hasProvider = typeof authMetaProvider === 'function'
  const meta = hasProvider
    ? authMetaProvider()
    : {
        epoch: 0,
        token: localStorage.getItem('token') || '',
        username: localStorage.getItem('username') || ''
      }

  const requestUrl = String(config.url || '')
  const isAuthLifecycleEndpoint =
    requestUrl.includes('/v1/auth/login') ||
    requestUrl.includes('/v1/auth/logout') ||
    requestUrl.includes('/v1/auth/me')

  // 严格禁止静默回退读取共享 localStorage，防止其他标签页切换账号后发错身份
  const activeToken = config.skipAuthHeader
    ? ''
    : (hasProvider ? (meta.token || '') : (localStorage.getItem('token') || ''))

  // 发单/加购/查询等常规已鉴权请求前校验共享认证是否已被其他标签页变更
  if (
    hasProvider &&
    !config.skipAuthHeader &&
    !config.skipSharedAuthCheck &&
    !isAuthLifecycleEndpoint &&
    !config.headers?.Authorization &&
    activeToken
  ) {
    const sharedToken = localStorage.getItem('token') || ''
    if (sharedToken !== activeToken) {
      if (sessionMismatchHandler) {
        sessionMismatchHandler({ reason: sharedToken ? 'account_switched' : 'logged_out' })
      }
      const mismatchErr = new Error('检测到其他标签页的登录状态已变化，当前请求已中止，请重新核实身份')
      mismatchErr.code = 'AUTH_STORAGE_CHANGED'
      mismatchErr.name = 'CanceledError'
      return Promise.reject(mismatchErr)
    }
  }

  config.__authMeta = {
    epoch: meta.epoch,
    token: config.headers?.Authorization ? String(config.headers.Authorization).replace(/^Bearer\s+/i, '') : activeToken,
    username: meta.username || ''
  }

  if (!config.skipAuthHeader && !config.headers?.Authorization && activeToken) {
    config.headers.Authorization = `Bearer ${activeToken}`
  }

  // 仅为携带身份的常规请求挂接可取消控制器（不破坏调用方自带 signal 与 logout 请求）
  if (!config.skipEpochAbort && !config.signal && config.__authMeta.token) {
    const controller = new AbortController()
    config.signal = controller.signal
    config.__epochController = controller
    inflightControllers.set(controller, config.__authMeta.epoch)
  }

  return config
})

apiClient.interceptors.response.use(
  response => {
    const controller = response?.config?.__epochController
    if (controller) inflightControllers.delete(controller)
    return response
  },
  error => {
    const controller = error?.config?.__epochController
    if (controller) inflightControllers.delete(controller)

    const isCanceled = axios.isCancel(error) || error?.code === 'ERR_CANCELED' || error?.name === 'CanceledError'
    if (isCanceled) {
      return Promise.reject(error)
    }

    const status = error?.response?.status
    const requestUrl = String(error?.config?.url || '')
    const skipAuthRedirect =
      Boolean(error?.config?.skipAuthRedirect) ||
      requestUrl.includes('/v1/auth/login') ||
      requestUrl.includes('/v1/auth/logout')

    if (status === 401 && !skipAuthRedirect && unauthorizedHandler) {
      unauthorizedHandler(error, error?.config?.__authMeta || null)
    }
    return Promise.reject(error)
  }
)

export function isCanceledError(error) {
  return Boolean(
    axios.isCancel(error) ||
      error?.code === 'ERR_CANCELED' ||
      error?.code === 'AUTH_STORAGE_CHANGED' ||
      error?.name === 'CanceledError' ||
      error?.name === 'AbortError'
  )
}

export function extractApiError(error, fallbackMessage = '请求失败，请稍后重试') {
  if (isCanceledError(error)) {
    return {
      status: 0,
      code: error?.code === 'AUTH_STORAGE_CHANGED' ? 'AUTH_STORAGE_CHANGED' : 'CANCELED',
      message: error?.code === 'AUTH_STORAGE_CHANGED' ? error.message : '请求已取消',
      isUnavailable: false,
      isCanceled: true,
      traceId: ''
    }
  }
  const status = error?.response?.status || 0
  if (error?.response?.data && typeof error.response.data === 'object') {
    const { code, message, detail, trace_id: traceId } = error.response.data
    const resolvedRaw = message || (typeof detail === 'string' ? detail : '')
    const isUnavailable = status >= 500
    const resolvedMsg = isUnavailable
      ? `服务不可用：${resolvedRaw || '后端服务暂时不可用，请确认服务已启动后重试'}`
      : (resolvedRaw || fallbackMessage)
    return {
      status,
      code: code || `HTTP_${status}`,
      message: resolvedMsg,
      isUnavailable,
      isCanceled: false,
      traceId: traceId || error.response.headers?.['x-trace-id'] || ''
    }
  }
  const isUnavailable = !error?.response || status >= 500 || error?.code === 'ECONNABORTED'
  return {
    status,
    code: error?.code === 'ECONNABORTED' ? 'REQUEST_TIMEOUT' : (isUnavailable ? 'SERVICE_UNAVAILABLE' : 'NETWORK_ERROR'),
    message: isUnavailable
      ? '服务不可用：无法连接后端接口或请求超时，请稍后重试'
      : (error?.message || fallbackMessage),
    isUnavailable,
    isCanceled: false,
    traceId: ''
  }
}
