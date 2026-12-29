import { apiClient } from './client'

export async function searchProductsV1(query, { limit = 30, mode = 'auto', filters = null } = {}) {
  const payload = { query, limit, mode }
  if (filters && Object.keys(filters).length > 0) {
    payload.filters = filters
  }
  const res = await apiClient.post('/v1/search', payload)
  return res.data
}

export async function searchProductsLegacyServer(keyword) {
  const res = await apiClient.get('/merchant/product/search', { params: { keyword } })
  return res.data
}

export async function fetchSearchStatusV1() {
  const res = await apiClient.get('/v1/search/status')
  return res.data
}

export async function rebuildSearchIndexV1() {
  const res = await apiClient.post('/v1/search/index/rebuild')
  return res.data
}
