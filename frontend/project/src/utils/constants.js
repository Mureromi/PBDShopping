export const APP_NAME = '拼宝东'
export const APP_FULL_NAME = '拼宝东商城'

// 严格跟随构建环境变量控制演示隔离边界
export const IS_LOCAL_DEMO_MODE = process.env.VUE_APP_LOCAL_DEMO_MODE === 'true'

export const ROLE_META = {
  customer: { label: '买家', home: '/products' },
  merchant: { label: '商家', home: '/products' },
  admin: { label: '管理员', home: '/admin' }
}

export const ORDER_STATUS_META = {
  PENDING: { label: '待支付', type: 'warning' },
  PAID: { label: '已支付', type: 'success' },
  CANCELLED: { label: '已取消', type: 'info' },
  CLOSED_TIMEOUT: { label: '超时关闭', type: 'info' }
}

export function getOrderStatusMeta(status) {
  return ORDER_STATUS_META[status] || { label: status || '未知状态', type: 'info' }
}

export function isSafeInternalRedirect(path) {
  if (!path || typeof path !== 'string') return false
  if (!path.startsWith('/') || path.startsWith('//')) return false
  if (path.includes('\\') || /[\r\n]/.test(path)) return false
  return true
}
