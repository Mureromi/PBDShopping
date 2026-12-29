import { apiClient } from './client'

export async function previewOrderV1(cartItemIds) {
  const res = await apiClient.post('/v1/orders/preview', { cart_item_ids: cartItemIds })
  return res.data
}

export async function createOrderV1({
  cartItemIds,
  expectedTotalCents = null,
  expectedItems = null,
  idempotencyKey
}) {
  const payload = { cart_item_ids: cartItemIds }
  if (expectedTotalCents !== null && expectedTotalCents !== undefined) {
    payload.expected_total_cents = expectedTotalCents
  }
  if (Array.isArray(expectedItems) && expectedItems.length > 0) {
    payload.expected_items = expectedItems
  }
  const res = await apiClient.post('/v1/orders', payload, {
    headers: { 'Idempotency-Key': idempotencyKey }
  })
  return res.data
}

export async function fetchOrdersV1(limit = 30) {
  const res = await apiClient.get('/v1/orders', { params: { limit } })
  return res.data
}

export async function fetchOrderDetailV1(orderRef) {
  const res = await apiClient.get(`/v1/orders/${encodeURIComponent(orderRef)}`)
  return res.data
}

export async function mockPayOrderV1(
  orderId,
  { simulatedOutcome = 'succeeded', eventId = null, amountCents = null } = {}
) {
  const payload = { simulated_outcome: simulatedOutcome }
  if (eventId) payload.event_id = eventId
  if (amountCents !== null && amountCents !== undefined) payload.amount_cents = amountCents
  const res = await apiClient.post(`/v1/orders/${orderId}/pay/mock`, payload)
  return res.data
}

export async function cancelOrderV1(orderId, reason = '用户主动取消') {
  const res = await apiClient.post(`/v1/orders/${orderId}/cancel`, { reason })
  return res.data
}

export async function fetchReconcileReportV1() {
  const res = await apiClient.get('/v1/trade/reconcile')
  return res.data
}

export async function closeExpiredOrdersV1() {
  const res = await apiClient.post('/v1/trade/reconcile/close-expired')
  return res.data
}
