/**
 * M5.2 / M5.3 交易幂等与同价换购拦截纯函数。
 * 保持与 M5.3 已验收 storage key（pbd_m52_pending_orders_${username}）和指纹格式完全一致。
 */

export function assistantSessionStorageKey(username) {
  return `pbd_m4_session_${username}`
}

export function idemMapStorageKey(username) {
  return `pbd_m52_pending_orders_${username}`
}

/**
 * 归一化商品规格文本，保留空字符串与 null 的等价语义。
 */
export function normalizeSelectedOptions(value) {
  if (value === undefined || value === null) return ''
  return String(value).trim()
}

/**
 * 构造购物车行复合身份：行号 + 商品 + 商家 + 规格 + 行级唯一令牌。
 */
export function buildCartItemIdentity(item) {
  if (!item) return ''
  return `${Number(item.cart_item_id)}|${Number(item.product_id)}|${item.merchant_id ?? ''}|${normalizeSelectedOptions(item.selected_options)}|${item.item_token ?? ''}`
}

/**
 * 当 /v1/orders/preview 省略 selected_options 字段时，
 * 依据经过校验的购物车核价快照补全规格字段，仅用于前端指纹与新鲜度校验以区分不同规格。
 */
export function resolvePreviewItemsWithOptions(previewItems, snapshotByCartItemId = null) {
  return (previewItems || []).map(item => {
    const snap = snapshotByCartItemId ? snapshotByCartItemId[String(Number(item.cart_item_id))] : null
    const next = { ...item }
    const hasPreviewOpt =
      item.selected_options !== undefined &&
      item.selected_options !== null &&
      String(item.selected_options).trim() !== ''
    if (hasPreviewOpt) {
      next.selected_options = normalizeSelectedOptions(item.selected_options)
    } else {
      const snapOpt = normalizeSelectedOptions(snap?.selected_options)
      if (snapOpt) {
        next.selected_options = snapOpt
      }
    }
    if (!next.item_token && snap?.item_token) {
      next.item_token = String(snap.item_token)
    }
    return next
  })
}

/**
 * 生成提交给后端 POST /api/v1/orders 的 expected_items。
 * P0/P0.4 起后端严格校验 selected_options 与行级 item_token，防止行 ID 复用导致旧结算页误消费新加购行。
 */
export function toExpectedOrderItems(items, { includeSelectedOptions = true, includeItemToken = true } = {}) {
  return (items || [])
    .map(i => {
      const entry = {
        cart_item_id: Number(i.cart_item_id),
        product_id: Number(i.product_id),
        quantity: Number(i.quantity),
        unit_price_cents: Number(i.unit_price_cents)
      }
      if (i.merchant_id !== null && i.merchant_id !== undefined) {
        entry.merchant_id = Number(i.merchant_id)
      }
      if (includeSelectedOptions) {
        const opt = normalizeSelectedOptions(i.selected_options)
        if (opt) {
          entry.selected_options = opt
        }
      }
      if (includeItemToken && i.item_token) {
        entry.item_token = String(i.item_token)
      }
      return entry
    })
    .sort((a, b) => a.cart_item_id - b.cart_item_id)
}

/**
 * 生成前端订单幂等指纹（包含 selected_options 与 item_token，确保行 ID 复用或换规格不复用旧幂等键）。
 */
export function buildIntentFingerprint(items, totalCents) {
  const normalized = toExpectedOrderItems(items, { includeSelectedOptions: true, includeItemToken: true })
    .map(
      i =>
        `${i.cart_item_id}:${i.product_id}:${i.merchant_id ?? ''}:${i.quantity}:${i.unit_price_cents}:${i.selected_options ?? ''}:${i.item_token ?? ''}`
    )
    .join(',')
  return `${normalized}|${Number(totalCents)}`
}

export function makeIdemKey() {
  return `ord_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
}

export function readPendingIntentMap(username) {
  if (!username) return {}
  try {
    const raw = sessionStorage.getItem(idemMapStorageKey(username))
    if (!raw) return {}
    const parsed = JSON.parse(raw)
    return parsed && typeof parsed === 'object' ? parsed : {}
  } catch (_) {
    return {}
  }
}

export function writePendingIntentMap(username, mapObj) {
  if (!username) return
  try {
    if (!mapObj || Object.keys(mapObj).length === 0) {
      sessionStorage.removeItem(idemMapStorageKey(username))
    } else {
      sessionStorage.setItem(idemMapStorageKey(username), JSON.stringify(mapObj))
    }
  } catch (_) {
    // 忽略浏览器隐私模式下的存储异常
  }
}

export function removePendingIntent(username, fingerprint) {
  if (!username || !fingerprint) return
  const mapObj = readPendingIntentMap(username)
  delete mapObj[fingerprint]
  writePendingIntentMap(username, mapObj)
}

export function listUncertainIntents(username) {
  const mapObj = readPendingIntentMap(username)
  return Object.entries(mapObj)
    .filter(([, v]) => v && v.uncertain && v.idemKey)
    .map(([fingerprint, v]) => ({ fingerprint, ...v }))
    .sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0))
}
