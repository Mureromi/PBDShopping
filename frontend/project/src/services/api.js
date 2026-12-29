/**
 * 兼容层：将原有 src/services/api.js 导出转发至统一 src/api/*。
 * 注意：演示账号查询已移至 @demo-accounts 构建别名，默认生产包不包含该实现。
 */
export {
  API_BASE_URL,
  IMAGE_BASE_URL,
  LOCAL_DEMO_MODE,
  apiClient,
  extractApiError,
  rotateRequestEpoch,
  setAuthMetaProvider,
  setUnauthorizedHandler
} from '@/api/client'
export { formatImageUrl } from '@/utils/media'
export { fetchCategoriesV1, fetchCategoryProductsV1, fetchProductDetailV1 } from '@/api/catalog'
export { searchProductsV1, searchProductsLegacyServer, fetchSearchStatusV1, rebuildSearchIndexV1 } from '@/api/search'
export { loginV1, logoutV1, fetchMeV1 } from '@/api/auth'
export {
  fetchCartV1,
  updateCartQtyV1,
  deleteCartItemV1,
  fetchPendingConfirmationsV1,
  createCartPreviewV1,
  confirmCartAddV1,
  cancelCartPreviewV1
} from '@/api/cart'
export {
  fetchAssistantSessionsV1,
  fetchAssistantSessionDetailV1,
  deleteAssistantSessionV1,
  streamAssistantSSE
} from '@/api/assistant'
export {
  previewOrderV1,
  createOrderV1,
  fetchOrdersV1,
  fetchOrderDetailV1,
  mockPayOrderV1,
  cancelOrderV1,
  fetchReconcileReportV1,
  closeExpiredOrdersV1
} from '@/api/trade'
