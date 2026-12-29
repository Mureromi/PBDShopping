import { apiClient } from './client'

export async function fetchCartV1() {
  const res = await apiClient.get('/v1/cart/items')
  return res.data
}

export async function updateCartQtyV1(cartItemId, quantity) {
  const res = await apiClient.put(`/v1/cart/items/${cartItemId}`, { quantity })
  return res.data
}

export async function deleteCartItemV1(cartItemId) {
  const res = await apiClient.delete(`/v1/cart/items/${cartItemId}`)
  return res.data
}

export async function fetchPendingConfirmationsV1(sessionId = null) {
  const params = sessionId ? { session_id: sessionId } : {}
  const res = await apiClient.get('/v1/cart/confirmations', { params })
  return res.data
}

export async function createCartPreviewV1({ productId, quantity = 1, selectedOptions = null, sessionId = null }) {
  const payload = {
    product_id: Number(productId),
    quantity: Number(quantity)
  }
  if (selectedOptions) payload.selected_options = String(selectedOptions)
  if (sessionId) payload.session_id = String(sessionId)
  const res = await apiClient.post('/v1/cart/confirmations/preview', payload)
  return res.data
}

export async function confirmCartAddV1(confirmationToken, sessionId = null) {
  const payload = { confirmation_token: confirmationToken }
  if (sessionId) payload.session_id = sessionId
  const res = await apiClient.post('/v1/cart/confirm', payload)
  return res.data
}

export async function cancelCartPreviewV1(confirmationToken, sessionId = null) {
  const params = sessionId ? { session_id: sessionId } : {}
  const res = await apiClient.post(
    `/v1/cart/confirmations/${encodeURIComponent(confirmationToken)}/cancel`,
    null,
    { params }
  )
  return res.data
}
