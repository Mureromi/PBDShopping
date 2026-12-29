import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import {
  cancelCartPreviewV1,
  confirmCartAddV1,
  createCartPreviewV1,
  deleteCartItemV1,
  fetchCartV1,
  updateCartQtyV1
} from '@/api/cart'
import { extractApiError, isCanceledError } from '@/api/client'
import { useAuthStore } from './auth'

export const useCartStore = defineStore('cart', () => {
  const summary = ref(null)
  const summaryVersion = ref(0)
  const loading = ref(false)
  const error = ref('')

  // 同一会话内请求序号 + 写操作代数协调状态，确保：
  // 1) 纯读乱序返回时，旧 fetch 不能覆盖新 fetch；
  // 2) 写操作与 fetch 重叠时，旧 fetch 既不能覆盖写结果，也不能抬高 committedSeq 丢弃写响应；
  // 3) 多笔写操作并发重叠，或在写操作期间触发过刷新时，在最后一笔写完成后自动拉取一次权威服务端状态对账。
  let requestSeq = 0
  let committedSeq = 0
  let mutationGeneration = 0
  let pendingMutations = 0
  let hasConcurrentMutations = false
  let needsReconcile = false
  let inFlightFetch = null // { promise, epoch, token, seq, mutGen }

  const items = computed(() => summary.value?.items || [])
  const totalQuantity = computed(() => summary.value?.total_quantity || 0)
  const totalItems = computed(() => summary.value?.total_items || 0)
  const subtotalCents = computed(() => summary.value?.subtotal_cents || 0)
  const subtotal = computed(() => summary.value?.subtotal || '0.00')

  const groupedByMerchant = computed(() => {
    const groups = new Map()
    for (const item of items.value) {
      const key = item.merchant_id ?? 'unknown'
      if (!groups.has(key)) {
        groups.set(key, {
          merchantId: item.merchant_id,
          merchantName: item.merchant_name || (item.merchant_id ? `商家 #${item.merchant_id}` : '未知商家'),
          items: []
        })
      }
      groups.get(key).items.push(item)
    }
    return Array.from(groups.values())
  })

  function syncLoading() {
    loading.value = Boolean(inFlightFetch) || pendingMutations > 0
  }

  function bumpSummary(data) {
    summary.value = data || null
    summaryVersion.value += 1
  }

  function reset() {
    requestSeq += 1
    committedSeq = requestSeq
    mutationGeneration += 1
    pendingMutations = 0
    hasConcurrentMutations = false
    needsReconcile = false
    inFlightFetch = null
    bumpSummary(null)
    loading.value = false
    error.value = ''
  }

  function commitFetchIfFresh(data, seq, mutGenAtStart, snap) {
    const authStore = useAuthStore()
    if (snap && !authStore.isSameSession(snap)) return false
    // 若读期间存在在途写操作，或有写操作在本次读开始后启动，则该快照可能滞后，严禁覆盖当前状态或抬高 committedSeq
    if (pendingMutations > 0 || mutGenAtStart !== mutationGeneration) {
      return false
    }
    if (seq < committedSeq) return false
    committedSeq = seq
    bumpSummary(data)
    return true
  }

  function setSummary(data, snapshot = null) {
    const authStore = useAuthStore()
    if (snapshot && !authStore.isSameSession(snapshot)) {
      return false
    }
    if (pendingMutations > 0) {
      needsReconcile = true
      return false
    }
    const seq = ++requestSeq
    committedSeq = seq
    bumpSummary(data)
    return true
  }

  async function runReconcile(snap) {
    const authStore = useAuthStore()
    if (!authStore.isSameSession(snap) || !authStore.isCustomer) return null
    try {
      return await fetchCart({ preserveError: true, force: true })
    } catch (_) {
      // 写操作本身已结束，若对账拉取失败则保留 error 提示而不篡改原写结果
      return summary.value
    }
  }

  /**
   * 统一包装所有购物车写操作（改量、删除、确认加购）。
   * - 无重叠的单独写操作直接提交服务端返回的购物车快照，避免多余请求；
   * - 若发生写-写并发或写-读重叠，则待全部在途写操作结束后发起一次权威 fetchCart 对账。
   */
  async function runMutation(execFn, extractCart = data => data) {
    const authStore = useAuthStore()
    const snap = authStore.snapshotSession()
    const seq = ++requestSeq
    mutationGeneration += 1
    pendingMutations += 1
    if (pendingMutations > 1) {
      hasConcurrentMutations = true
      needsReconcile = true
    }
    if (inFlightFetch) {
      needsReconcile = true
    }
    syncLoading()

    let failed = false
    let result
    try {
      result = await execFn()
    } catch (err) {
      failed = true
      if (authStore.isSameSession(snap)) {
        needsReconcile = true
      }
      throw err
    } finally {
      const sameSession = authStore.isSameSession(snap)
      if (sameSession) {
        pendingMutations = Math.max(0, pendingMutations - 1)
        const isLastMutation = pendingMutations === 0
        const hadOverlap = hasConcurrentMutations || needsReconcile

        if (!failed && isLastMutation) {
          const cartData = extractCart(result)
          if (cartData && !hasConcurrentMutations) {
            committedSeq = Math.max(committedSeq, seq)
            bumpSummary(cartData)
          }
          const shouldReconcile = hadOverlap || !cartData
          hasConcurrentMutations = false
          needsReconcile = false
          syncLoading()
          if (shouldReconcile) {
            await runReconcile(snap)
          }
        } else if (failed && isLastMutation) {
          // 若是并发失败，统一对账以保证界面回到服务端真实状态；单个失败交由调用方或对账刷新
          const shouldReconcile = hasConcurrentMutations
          hasConcurrentMutations = false
          needsReconcile = false
          syncLoading()
          if (shouldReconcile) {
            await runReconcile(snap)
          }
        } else {
          syncLoading()
        }
      }
    }

    if (!authStore.isSameSession(snap)) return null
    return result
  }

  /**
   * 拉取最新购物车（支持去重复用与强制刷新）。
   * 若存在乱序返回，序号小于 committedSeq 或跨越写操作的旧快照会被直接丢弃。
   */
  async function fetchCart({ preserveError = false, force = false } = {}) {
    const authStore = useAuthStore()
    if (!authStore.isCustomer) {
      reset()
      if (!preserveError) error.value = ''
      return null
    }
    const snap = authStore.snapshotSession()
    if (
      !force &&
      inFlightFetch &&
      inFlightFetch.epoch === snap.epoch &&
      inFlightFetch.token === snap.token
    ) {
      if (pendingMutations > 0) {
        needsReconcile = true
      }
      return inFlightFetch.promise
    }

    const seq = ++requestSeq
    const mutGenAtStart = mutationGeneration
    if (pendingMutations > 0) {
      needsReconcile = true
    }
    if (!preserveError) error.value = ''

    const promise = fetchCartV1()
      .then(data => {
        if (!commitFetchIfFresh(data, seq, mutGenAtStart, snap)) {
          return summary.value
        }
        return data
      })
      .catch(err => {
        if (isCanceledError(err) || !authStore.isSameSession(snap)) return null
        if (pendingMutations === 0 && mutGenAtStart === mutationGeneration && seq >= committedSeq) {
          const e = extractApiError(err, '获取购物车失败')
          error.value = e.message
        }
        throw err
      })
      .finally(() => {
        if (inFlightFetch && inFlightFetch.promise === promise) {
          inFlightFetch = null
        }
        if (authStore.isSameSession(snap)) {
          syncLoading()
        }
      })

    inFlightFetch = { promise, epoch: snap.epoch, token: snap.token, seq, mutGen: mutGenAtStart }
    syncLoading()
    return promise
  }

  async function updateQuantity(cartItemId, quantity) {
    return runMutation(() => updateCartQtyV1(cartItemId, quantity))
  }

  async function removeItem(cartItemId) {
    return runMutation(() => deleteCartItemV1(cartItemId))
  }

  async function createPreview({ productId, quantity = 1, selectedOptions = null, sessionId = null }) {
    return createCartPreviewV1({ productId, quantity, selectedOptions, sessionId })
  }

  async function confirmAdd(confirmationToken, sessionId = null) {
    return runMutation(
      () => confirmCartAddV1(confirmationToken, sessionId),
      res => res?.cart || null
    )
  }

  async function cancelPreview(confirmationToken, sessionId = null) {
    return cancelCartPreviewV1(confirmationToken, sessionId)
  }

  // 兼容旧 ProductDetail.vue 调用签名，杜绝硬编码旧 Java 接口
  async function addItemToCart() {
    throw new Error('独立商品页的确认加购弹窗将在 P2 阶段上线，当前请通过 AI 导购确认加购。')
  }

  return {
    summary,
    summaryVersion,
    items,
    totalQuantity,
    totalItems,
    subtotalCents,
    subtotal,
    groupedByMerchant,
    loading,
    error,
    reset,
    setSummary,
    fetchCart,
    updateQuantity,
    removeItem,
    createPreview,
    confirmAdd,
    cancelPreview,
    addItemToCart
  }
})